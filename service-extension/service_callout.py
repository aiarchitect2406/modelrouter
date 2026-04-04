"""ISV AI Gateway — gRPC Service Extension callout.

This is the core entry point. It extends CalloutServer from the
google/service-extensions-samples SDK and handles:

  on_request_headers:
    1. Validate IAP JWT (x-goog-iap-jwt-assertion)
    2. Lookup caller identity in Firestore registry
    3. Inject tenant context headers

  on_request_body:
    4. Model permission check
    5. Rate limit check (RPM + TPM)
    6. [Optional] Model Armor prompt sanitization
    7. Intent classification via Gemini 2.5 Flash Lite
    8. LLM call via GenAI SDK (Gemini / Claude / Llama / Mistral)
    9. [Optional] Model Armor response sanitization
   10. Chargeback log with custom labels
   11. ImmediateResponse(200) — OpenAI ChatCompletion JSON

The ALB Service Extension intercepts both REQUEST_HEADERS and REQUEST_BODY
phases. All real responses are returned via ImmediateResponse — the health
backend exists only as a required ALB config artifact.
"""

import json
import logging
import os
import sys

# Ensure protodef (generated from buf) is importable
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "protodef"))

from grpc import StatusCode

# Service extension SDK imports (google/service-extensions-samples)
from extproc.service.callout_server import CalloutServer
from extproc.service.callout_tools import (
    add_header_mutation,
    deny_callout,
)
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
    """Extract a header value from the ext_proc HeaderMap (case-insensitive)."""
    name_lower = name.lower()
    for header in headers_obj.headers.headers:
        if header.key.lower() == name_lower:
            return header.value
    return None


def _immediate_response(status_code: int, message: str, content_type: str = "text/plain"):
    """Build an ImmediateResponse proto to short-circuit the ALB request."""
    from envoy.service.ext_proc.v3.external_processor_pb2 import (
        ImmediateResponse,
        HeaderMutation,
        HeaderValueOption,
    )
    from envoy.type.v3.http_status_pb2 import HttpStatus
    from google.protobuf.wrappers_pb2 import UInt32Value

    resp = ImmediateResponse()
    resp.status.CopyFrom(HttpStatus(code=status_code))
    resp.body = message.encode() if isinstance(message, str) else message
    header = resp.headers.set_headers.add()
    header.header.key = "content-type"
    header.header.value = content_type
    return ext_proc_pb2.ProcessingResponse(immediate_response=resp)


def _json_immediate_response(status_code: int, body_bytes: bytes):
    """Build a 200 ImmediateResponse with JSON body."""
    resp = _immediate_response(status_code, body_bytes, "application/json")
    # Override content-type already set
    return resp


class ISVGatewayCallout(CalloutServer):
    """Main callout server implementing the ISV AI Gateway logic."""

    # Singletons — instantiated once at module load, shared across requests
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
            cls._armor = ModelArmorGuard.from_env()  # None if disabled
            logger.info("ISV Gateway singletons initialised (project=%s, region=%s)",
                        PROJECT, REGION)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.__class__._init_singletons()
        self._identity_data = None  # per-request state

    # ------------------------------------------------------------------
    # Phase 1: Request Headers
    # ------------------------------------------------------------------

    def on_request_headers(self, headers, context):
        """Validate IAP JWT and look up the caller's identity in Firestore."""
        iap_jwt = _get_header(headers, "x-goog-iap-jwt-assertion")
        if not iap_jwt:
            logger.warning("Request missing x-goog-iap-jwt-assertion")
            return _immediate_response(401,
                '{"error":"Missing IAP assertion — ensure IAP is enabled on the ALB"}',
                "application/json")

        identity = verify_iap_jwt(iap_jwt)
        if not identity:
            return _immediate_response(403,
                '{"error":"Invalid or expired IAP JWT"}',
                "application/json")

        identity_data = self._registry.lookup(identity)
        if not identity_data:
            return _immediate_response(403,
                f'{{"error":"Identity {identity} not provisioned in gateway registry"}}',
                "application/json")
        if not identity_data.get("enabled", True):
            return _immediate_response(403,
                f'{{"error":"Identity {identity} is disabled"}}',
                "application/json")

        # Stash for body phase (per-request; not thread-safe as class-level attr,
        # but gRPC unary calls are processed sequentially per connection)
        self._identity_data = identity_data

        # Inject tenant context headers so downstream services can use them
        return add_header_mutation(
            add=[
                ("x-isv-tenant-id", identity_data["tenant_id"]),
                ("x-isv-identity", identity),
            ]
        )

    # ------------------------------------------------------------------
    # Phase 2: Request Body
    # ------------------------------------------------------------------

    def on_request_body(self, body, context):
        """Main routing logic: rate limit → Model Armor → classify → LLM → respond."""
        idd = self._identity_data
        if not idd:
            return _immediate_response(500,
                '{"error":"Internal error: missing identity context"}',
                "application/json")

        try:
            payload = json.loads(body.body)
        except (json.JSONDecodeError, ValueError) as exc:
            return _immediate_response(400,
                f'{{"error":"Invalid JSON body: {exc}"}}',
                "application/json")

        messages = payload.get("messages", [])
        if not messages:
            return _immediate_response(400,
                '{"error":"Request body must contain a non-empty messages array"}',
                "application/json")

        # Model permission check
        requested_model = payload.get("model")
        allowed_models = idd.get("allowed_models", [])
        if requested_model and allowed_models and requested_model not in allowed_models:
            return _immediate_response(403,
                f'{{"error":"Model {requested_model} is not in your allowed models list"}}',
                "application/json")

        # Rate limit check
        rpm_limit = idd.get("rate_limit_rpm", int(os.environ.get("RATE_LIMIT_DEFAULT_RPM", 100)))
        tpm_limit = idd.get("rate_limit_tpm", 0)
        if not self._limiter.check(idd["tenant_id"], rpm_limit, tpm_limit):
            return _immediate_response(429,
                '{"error":"Rate limit exceeded. Retry after 60 seconds."}',
                "application/json")

        # Extract prompt for classification and Model Armor
        prompt = messages[-1].get("content", "") if messages else ""

        # Model Armor: sanitize user prompt (optional)
        if self._armor:
            safe, reason = self._armor.check_prompt(prompt)
            if not safe:
                logger.info("Prompt blocked by Model Armor for tenant %s", idd["tenant_id"])
                return _immediate_response(403,
                    f'{{"error":"Prompt blocked by content policy"}}',
                    "application/json")

        # Intent classification and model selection
        max_tokens = payload.get("max_tokens", 2048)
        if requested_model:
            intent, model_id = "EXPLICIT", requested_model
        else:
            target_models = allowed_models if allowed_models else list(
                self._classifier._catalog.keys()
            )
            intent, model_id = self._classifier.classify(prompt, target_models)

        # LLM call
        try:
            response = self._llm.call(model_id, messages, max_tokens)
        except Exception as exc:
            logger.error("LLM call failed for model %s: %s", model_id, exc)
            return _immediate_response(502,
                f'{{"error":"LLM backend error: {exc}"}}',
                "application/json")

        # Model Armor: sanitize LLM response (optional)
        response_text = response.text
        if self._armor:
            safe, reason = self._armor.check_response(response_text)
            if not safe:
                logger.info("Response blocked by Model Armor for tenant %s", idd["tenant_id"])
                response_text = "[Response blocked by content policy]"

        # Chargeback logging (async-style: never block on failure)
        self._chargeback.log(
            tenant_id=idd["tenant_id"],
            identity=idd.get("identity", "unknown"),
            model=model_id,
            intent=intent,
            usage=response.usage_metadata,
            custom_labels=idd.get("custom_labels", {}),
        )

        # Return OpenAI-format JSON as ImmediateResponse — bypasses ALB backend
        body_bytes = self._llm.to_openai_format(response, model_id,
                                                  override_text=response_text)
        return _json_immediate_response(200, body_bytes)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    logger.info("Starting ISV Gateway Service Extension on port %d", port)
    ISVGatewayCallout.run(port=port)
