"""AI Gateway — gRPC Service Extension callout.

HOW THIS IS CALLED
──────────────────
Upstream AI apps and agentic workflows call the internal Application Load
Balancer's HTTPS endpoint using the OpenAI ChatCompletion format:

    POST https://<INTERNAL_ALB_IP>/v1/chat/completions
    x-goog-iap-jwt-assertion: <IAP token>
    Content-Type: application/json

    {"messages": [{"role": "user", "content": "Write a Python quicksort"}]}

The ALB intercepts every request and makes a gRPC callout to this service
using the Envoy External Processor (ext_proc) protocol. This service processes
headers/body and returns an ImmediateResponse — the ALB forwards that response
directly back to the caller. Callers never interact with this gRPC service.

REQUEST PIPELINE
────────────────
  on_request_headers:
    1. Verify IAP JWT (x-goog-iap-jwt-assertion)
       Works for human callers AND machine-to-machine service accounts —
       IAP always provides an email claim in the JWT regardless of caller type.
    2. Lookup caller identity in Firestore registry
       Auto-provision with defaults if IDENTITY_AUTO_PROVISION=true
    3. Inject tenant context headers (x-ai-gateway-tenant-id, x-ai-gateway-identity)

  on_request_body:
    4. Model permission check
    5. Rate limit check (RPM + TPM per tenant)
    6. [Optional] Model Armor: sanitize prompt
    7. Intent classification via Gemini 2.5 Flash Lite → model selection
    8. LLM call via GenAI SDK (Gemini / Claude / Llama / Mistral on Vertex AI)
    9. [Optional] Model Armor: sanitize response
   10. Chargeback log to Cloud Logging with custom billing labels
   11. ImmediateResponse(200) — OpenAI ChatCompletion JSON
"""

import json
import logging
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "protodef"))

from grpc import StatusCode

from extproc.service.callout_server import CalloutServer
from extproc.service.callout_tools import add_header_mutation
from envoy.service.ext_proc.v3 import external_processor_pb2 as ext_proc_pb2

from identity_registry import IdentityRegistry, verify_iap_jwt
from rate_limiter import RateLimiter
from classifier import Classifier
from llm_client import LLMClient
from model_armor_guard import ModelArmorGuard
from chargeback import ChargebackLogger

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

PROJECT = os.environ.get("VERTEX_PROJECT", "")
REGION = os.environ.get("VERTEX_REGION", "us-central1")


def _get_header(headers_obj, name: str) -> str | None:
    name_lower = name.lower()
    for header in headers_obj.headers.headers:
        if header.key.lower() == name_lower:
            return header.value
    return None


def _immediate_response(status_code: int, message: str,
                         content_type: str = "application/json"):
    from envoy.service.ext_proc.v3.external_processor_pb2 import ImmediateResponse
    from envoy.type.v3.http_status_pb2 import HttpStatus

    resp = ImmediateResponse()
    resp.status.CopyFrom(HttpStatus(code=status_code))
    body = message if isinstance(message, bytes) else message.encode()
    resp.body = body
    h = resp.headers.set_headers.add()
    h.header.key = "content-type"
    h.header.value = content_type
    return ext_proc_pb2.ProcessingResponse(immediate_response=resp)


class AIGatewayCallout(CalloutServer):
    """Main callout server implementing the AI Gateway logic.

    Singletons are initialised once at class level and shared across all
    gRPC requests handled by this Cloud Run instance.
    """

    _registry: IdentityRegistry = None
    _limiter: RateLimiter = None
    _classifier: Classifier = None
    _llm: LLMClient = None
    _chargeback: ChargebackLogger = None
    _armor: ModelArmorGuard = None

    @classmethod
    def _init_singletons(cls):
        if cls._registry is None:
            cls._registry = IdentityRegistry()
            cls._limiter = RateLimiter.from_env()
            cls._classifier = Classifier.from_config()
            cls._llm = LLMClient(PROJECT, REGION)
            cls._chargeback = ChargebackLogger()
            cls._armor = ModelArmorGuard.from_env()
            logger.info(
                "AI Gateway singletons initialised (project=%s, region=%s, "
                "auto_provision=%s, model_armor=%s)",
                PROJECT, REGION,
                os.environ.get("IDENTITY_AUTO_PROVISION", "false"),
                os.environ.get("ENABLE_MODEL_ARMOR", "false"),
            )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.__class__._init_singletons()
        self._identity_data = None

    # ------------------------------------------------------------------
    # Phase 1: Request Headers — verify IAP JWT, lookup identity
    # ------------------------------------------------------------------

    def on_request_headers(self, headers, context):
        """Verify IAP JWT and look up caller identity in the registry.

        IAP injects x-goog-iap-jwt-assertion after authenticating the caller.
        The email claim identifies both human users and service accounts:
          - Human: alice@company.com
          - Service account (M2M): my-ai-app@project.iam.gserviceaccount.com
        Both are looked up the same way in the Firestore identity registry.
        """
        iap_jwt = _get_header(headers, "x-goog-iap-jwt-assertion")
        if not iap_jwt:
            logger.warning("Request missing x-goog-iap-jwt-assertion")
            return _immediate_response(
                401,
                '{"error":"Unauthenticated — IAP is required. '
                'Configure your application to obtain and send an IAP token."}',
            )

        identity = verify_iap_jwt(iap_jwt)
        if not identity:
            return _immediate_response(
                403,
                '{"error":"Invalid or expired IAP token"}',
            )

        identity_data = self._registry.lookup(identity)
        if not identity_data:
            return _immediate_response(
                403,
                f'{{"error":"Caller {identity!r} is not registered in the gateway. '
                f'Ask your platform team to provision access, or enable auto-provisioning."}}',
            )
        if not identity_data.get("enabled", True):
            return _immediate_response(
                403,
                f'{{"error":"Access for {identity!r} is currently disabled"}}',
            )

        self._identity_data = identity_data

        # Downstream services can read these headers to identify the caller
        return add_header_mutation(
            add=[
                ("x-ai-gateway-tenant-id", identity_data["tenant_id"]),
                ("x-ai-gateway-identity", identity),
            ]
        )

    # ------------------------------------------------------------------
    # Phase 2: Request Body — rate limit, classify, call LLM, respond
    # ------------------------------------------------------------------

    def on_request_body(self, body, context):
        idd = self._identity_data
        if not idd:
            return _immediate_response(500, '{"error":"Internal error: missing identity context"}')

        try:
            payload = json.loads(body.body)
        except (json.JSONDecodeError, ValueError) as exc:
            return _immediate_response(400, f'{{"error":"Invalid JSON body: {exc}"}}')

        messages = payload.get("messages", [])
        if not messages:
            return _immediate_response(
                400, '{"error":"Request body must contain a non-empty \'messages\' array"}'
            )

        # Model permission check
        requested_model = payload.get("model")
        allowed_models = idd.get("allowed_models", [])
        if requested_model and allowed_models and requested_model not in allowed_models:
            return _immediate_response(
                403,
                f'{{"error":"Model \'{requested_model}\' is not in your allowed models list: '
                f'{allowed_models}"}}',
            )

        # Rate limit check (RPM + TPM per tenant)
        rpm_limit = idd.get(
            "rate_limit_rpm", int(os.environ.get("DEFAULT_RPM", "20"))
        )
        tpm_limit = idd.get("rate_limit_tpm", 0)
        if not self._limiter.check(idd["tenant_id"], rpm_limit, tpm_limit):
            return _immediate_response(
                429,
                '{"error":"Rate limit exceeded. Retry after 60 seconds.",'
                '"retry_after":60}',
            )

        prompt = messages[-1].get("content", "") if messages else ""

        # Model Armor: sanitize user prompt (optional)
        if self._armor:
            safe, reason = self._armor.check_prompt(prompt)
            if not safe:
                logger.info("Prompt blocked by Model Armor for tenant=%s", idd["tenant_id"])
                return _immediate_response(
                    403, '{"error":"Prompt blocked by content policy"}'
                )

        # Intent classification → model selection
        max_tokens = payload.get("max_tokens", 2048)
        if requested_model:
            intent, model_id = "EXPLICIT", requested_model
        else:
            target_models = (
                allowed_models if allowed_models
                else list(self._classifier._catalog.keys())
            )
            intent, model_id = self._classifier.classify(prompt, target_models)

        # LLM call via GenAI SDK
        try:
            response = self._llm.call(model_id, messages, max_tokens)
        except Exception as exc:
            logger.error("LLM call failed for model=%s: %s", model_id, exc)
            return _immediate_response(502, f'{{"error":"LLM backend error: {exc}"}}')

        # Model Armor: sanitize response (optional)
        response_text = response.text
        if self._armor:
            safe, _ = self._armor.check_response(response_text)
            if not safe:
                logger.info("Response blocked by Model Armor for tenant=%s", idd["tenant_id"])
                response_text = "[Response blocked by content policy]"

        # Chargeback log — custom_labels from identity registry map to GCP billing dimensions
        self._chargeback.log(
            tenant_id=idd["tenant_id"],
            identity=idd.get("identity", "unknown"),
            model=model_id,
            intent=intent,
            usage=response.usage_metadata,
            custom_labels=idd.get("custom_labels", {}),
        )

        # Return OpenAI-format JSON as ImmediateResponse — bypasses ALB backend
        body_bytes = self._llm.to_openai_format(
            response, model_id, override_text=response_text
        )
        return _immediate_response(200, body_bytes, content_type="application/json")


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    logger.info("Starting AI Gateway Service Extension on port %d", port)
    AIGatewayCallout.run(port=port)
