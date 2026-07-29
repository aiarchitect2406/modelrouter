"""AI Gateway HTTP server — the single entrypoint behind the ALB (or run directly).

Accepts three wire formats (OpenAI, Anthropic, Vertex AI) and processes them
through the full gateway pipeline: identity lookup, rate limiting, intent
classification, LLM call with 429 fallback chain, and chargeback logging.

Auth (checked in order): OIDC Bearer token (Authorization header, audience =
BEARER_AUDIENCE), IAP JWT (x-goog-iap-jwt-assertion), or a plain email in
x-test-identity when SKIP_IAP_VERIFICATION=true (dev/e2e only).

Usage:
    python3 server.py                # port 8080 (or $PORT)

Endpoints:
    GET  /health                     → 200 {"status":"ok"}
    POST /v1/chat/completions        → OpenAI ChatCompletion format
    POST /v1/messages                → Anthropic Messages API format
    POST /v1/projects/...generateContent → Vertex AI format
"""

import json
import logging
import re
import os
import sys
import threading

from http.server import BaseHTTPRequestHandler, HTTPServer

from identity_registry import IdentityRegistry, verify_iap_jwt, verify_bearer_token
from rate_limiter import RateLimiter
from classifier import Classifier
from llm_client import (LLMClient, parse_anthropic_request, parse_vertex_request,
                        is_quota_error, is_pt_quota_error, DEFAULT_MAX_TOKENS)
from model_armor_guard import ModelArmorGuard
from chargeback import ChargebackLogger
from semantic_cache import SemanticCache
_VERTEX_MODEL_RE = re.compile(r"/(?:projects/[^/]+/locations/[^/]+/)?models/([^/:]+):generateContent")

def _detect_format(path: str) -> tuple[str, str | None]:
    """Detect request format from URL path.

    Returns (format, path_model) where format is one of:
      "openai"     — POST /v1/chat/completions
      "anthropic"  — POST /v1/messages
      "vertex"     — POST /v1/projects/.../models/{model}:generateContent or /v1/models/{model}:generateContent

    path_model is set for "vertex" format (model name from URL).
    """
    if path == "/v1/messages" or path.startswith("/v1/messages?"):
        return "anthropic", None
    m = _VERTEX_MODEL_RE.search(path)
    if m:
        return "vertex", m.group(1)
    return "openai", None

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

PROJECT = os.environ.get("VERTEX_PROJECT") or os.environ.get("GOOGLE_CLOUD_PROJECT") or os.environ.get("GCP_PROJECT", "")
REGION = os.environ.get("VERTEX_REGION", "us-central1")

# ---------------------------------------------------------------------------
# Singletons (module-level, shared across all request handlers)
# ---------------------------------------------------------------------------

_registry: IdentityRegistry = None
_limiter: RateLimiter = None
_classifier: Classifier = None
_llm: LLMClient = None
_chargeback: ChargebackLogger = None
_armor: ModelArmorGuard = None
_cache: SemanticCache = None
_lock = threading.Lock()


def _init_singletons():
    global _registry, _limiter, _classifier, _llm, _chargeback, _armor, _cache
    with _lock:
        if _registry is None:
            _registry = IdentityRegistry()
            _limiter = RateLimiter.from_env()
            _classifier = Classifier.from_config()
            _llm = LLMClient(PROJECT, REGION)
            _chargeback = ChargebackLogger()
            _armor = ModelArmorGuard.from_env()
            _cache = SemanticCache(PROJECT, REGION) \
                if os.environ.get("ENABLE_SEMANTIC_CACHE", "true").lower() == "true" \
                else None
            logger.info("HTTP gateway singletons initialised (project=%s, region=%s)", PROJECT, REGION)


def _json_error(status: int, message: str) -> tuple[int, bytes]:
    return status, json.dumps({"error": message}).encode()


# ---------------------------------------------------------------------------
# Request handler
# ---------------------------------------------------------------------------

class GatewayHandler(BaseHTTPRequestHandler):
    """Handle each HTTP request through the full gateway pipeline."""

    def log_message(self, fmt, *args):  # suppress default access log
        pass

    def _call_with_fallback(self, model_id: str, messages: list, max_tokens: int,
                            idd: dict, prompt_text: str):
        """Call a model and walk the fallback chain on quota (429) errors.

        Fallback chain resolution (in priority order):
          1. idd["fallback_models"]  — ISV-configured ordered fallback list
          2. remaining allowed_models — any other permitted model, in order

        Behaviour by error type:
          - Quota / 429 (pay-as-you-go OR PT exhausted): try next in chain
          - PT-specific 429: logged distinctly, skip immediately (retry won't help)
          - Any other error (auth, bad request, model error): fail fast, no fallback

        Returns (response, response_text) on success, or (None, None) after
        sending an error response if all models are exhausted.
        """
        allowed_models = idd.get("allowed_models", [])
        # Ordered fallback chain: dedicated list first, then remaining allowed models
        dedicated_fallbacks = idd.get("fallback_models", [])
        additional_fallbacks = [m for m in allowed_models if m != model_id and m not in dedicated_fallbacks]
        fallback_chain = [model_id] + dedicated_fallbacks + additional_fallbacks

        last_exc = None
        for attempt, try_model in enumerate(fallback_chain):
            try:
                response = _llm.call(try_model, messages, max_tokens)
                response_text = _llm.get_response_text(response)
                if attempt > 0:
                    logger.info("Fallback succeeded on model=%s after %d attempt(s)", try_model, attempt)
                if _cache and prompt_text and response_text:
                    _cache.store(prompt_text, response_text)

                if isinstance(response, dict):
                    response["_resolved_model"] = try_model
                    response["_fallback_triggered"] = (attempt > 0)
                elif response is not None:
                    try:
                        setattr(response, "_resolved_model", try_model)
                        setattr(response, "_fallback_triggered", (attempt > 0))
                    except Exception:
                        pass

                return response, response_text

            except Exception as exc:
                last_exc = exc
                if is_quota_error(exc):
                    reason = "PT quota exhausted" if is_pt_quota_error(exc) else "quota/rate-limit"
                    if attempt < len(fallback_chain) - 1:
                        next_model = fallback_chain[attempt + 1]
                        logger.warning(
                            "model=%s %s (attempt %d/%d), falling back to %s. Error: %s",
                            try_model, reason, attempt + 1, len(fallback_chain), next_model, exc,
                        )
                    else:
                        logger.error(
                            "model=%s %s and fallback chain exhausted (%d model(s) tried). Error: %s",
                            try_model, reason, len(fallback_chain), exc,
                        )
                else:
                    # Non-quota error: fail immediately, fallback won't help
                    logger.error("model=%s non-quota error, not falling back: %s", try_model, exc)
                    self.send_response_body(
                        502, json.dumps({"error": f"LLM backend error: {exc}"}).encode()
                    )
                    return None, None

        # All models in chain exhausted due to quota errors
        self.send_response_body(
            429, json.dumps({
                "error": "All models quota-exhausted. Fallback chain failed.",
                "models_tried": fallback_chain,
                "retry_after": 60,
            }).encode()
        )
        return None, None

    def send_response_body(self, status: int, body: bytes, content_type: str = "application/json"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/health":
            self.send_response_body(200, b'{"status":"ok"}')
        else:
            self.send_response_body(404, b'{"error":"not found"}')

    def do_POST(self):
        _init_singletons()

        path = self.path.split("?")[0]
        request_format, path_model = _detect_format(path)

        # Read body
        content_length = int(self.headers.get("Content-Length", 0))
        raw_body = self.rfile.read(content_length) if content_length else b""

        # --- Phase 1: Identity / auth ---
        # Support OIDC Bearer tokens, IAP JWT assertions, and test identities.
        auth_header = self.headers.get("Authorization", "")
        iap_header = self.headers.get("x-goog-iap-jwt-assertion", "")
        test_header = (
            self.headers.get("x-test-identity", "")
            if os.environ.get("SKIP_IAP_VERIFICATION", "false").lower() == "true"
            else ""
        )

        identity = None
        if auth_header.lower().startswith("bearer "):
            bearer_token = auth_header[7:].strip()
            identity = verify_bearer_token(bearer_token)
        elif iap_header:
            identity = verify_iap_jwt(iap_header)
        elif test_header:
            identity = test_header

        if not identity:
            status, body = _json_error(401, "Unauthenticated — send Authorization Bearer token or x-goog-iap-jwt-assertion header")
            self.send_response_body(status, body)
            return

        idd = _registry.lookup(identity)
        if not idd:
            status, body = _json_error(403, f"Caller {identity!r} is not registered in the gateway")
            self.send_response_body(status, body)
            return
        if not idd.get("enabled", True):
            status, body = _json_error(403, f"Access for {identity!r} is currently disabled")
            self.send_response_body(status, body)
            return

        # --- Phase 2: Parse body ---
        try:
            payload = json.loads(raw_body)
        except (json.JSONDecodeError, ValueError) as exc:
            status, body = _json_error(400, f"Invalid JSON body: {exc}")
            self.send_response_body(status, body)
            return

        if request_format == "anthropic":
            messages, requested_model, max_tokens = parse_anthropic_request(payload)
        elif request_format == "vertex":
            messages, requested_model, max_tokens = parse_vertex_request(payload, path_model)
        else:
            messages = payload.get("messages", [])
            requested_model = payload.get("model")
            max_tokens = payload.get("max_tokens", DEFAULT_MAX_TOKENS)

        if requested_model and requested_model.lower() in ("auto", "default", ""):
            requested_model = None

        if not messages:
            err = "Request body must contain a non-empty 'contents' array" if request_format == "vertex" \
                else "Request body must contain a non-empty 'messages' array"
            self.send_response_body(400, json.dumps({"error": err}).encode())
            return

        # --- Model permission check ---
        allowed_models = idd.get("allowed_models", [])
        # Models ending in "-quota-sim" are demo sentinels that simulate a 429
        # (see llm_client._raise_if_quota_sim) — exempt from the allow-list so
        # fallback demos work without provisioning the fake model per identity.
        if requested_model and not requested_model.endswith("-quota-sim") and allowed_models and requested_model not in allowed_models:
            status, body = _json_error(403, f"Model '{requested_model}' is not in your allowed models list: {allowed_models}")
            self.send_response_body(status, body)
            return

        # --- Rate limit ---
        rpm_limit = idd.get("rate_limit_rpm", int(os.environ.get("DEFAULT_RPM", "20")))
        tpm_limit = idd.get("rate_limit_tpm", 0)
        
        # --- Extract prompt ---
        prompt = ""
        for msg in reversed(messages):
            if msg.get("role") in ("user", None):
                prompt = msg.get("content", "")
                break

        # Estimate tokens (heuristic)
        estimated_tokens = len(prompt) // 4
        tenant_id = idd.get("tenant_id", "default")
        if not _limiter.check(tenant_id, rpm_limit, tpm_limit, tokens=estimated_tokens):
            self.send_response_body(429, json.dumps({"error": "Rate limit exceeded", "retry_after": 60}).encode())
            return

        # --- Model Armor: check prompt ---
        if _armor:
            safe, _ = _armor.check_prompt(prompt)
            if not safe:
                self.send_response_body(403, b'{"error":"Prompt blocked by content policy"}')
                return

        # --- Intent classification / model selection ---
        if requested_model:
            intent, model_id = "EXPLICIT", requested_model
        else:
            target_models = allowed_models if allowed_models else list(_classifier._catalog.keys())
            intent, model_id = _classifier.classify(prompt, target_models)
            
        logger.info(">>> [ROUTING DECISION] Identity: %s | Intent: %s | Selected Model: %s", identity, intent, model_id)

        # Check if streaming requested
        stream_requested = payload.get("stream", False)

        # --- LLM call ---
        if stream_requested:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            
            try:
                chunks = _llm.call_stream(model_id, messages, max_tokens)
                for chunk in chunks:
                    if request_format == "openai":
                        chunk_bytes = _llm.to_openai_chunk(chunk, model_id)
                        self.wfile.write(chunk_bytes)
                        self.wfile.flush()
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
            except Exception as exc:
                logger.error("Streaming failed for model=%s: %s", model_id, exc)
                self.wfile.write(f"data: {json.dumps({'error': str(exc)})}\n\n".encode())
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
            return
        else:
            # --- Semantic Cache Lookup ---
            prompt_text = ""
            for m in reversed(messages):
                if m.get("role") == "user":
                    prompt_text = m.get("content")
                    break
            
            cached_response = None
            if _cache and prompt_text:
                cached_response = _cache.lookup(prompt_text)
                
            fallback_triggered = False
            resolved_model = model_id

            if cached_response:
                response = None
                response_text = cached_response
                logger.info("Serving from semantic cache")
            else:
                response, response_text = self._call_with_fallback(
                    model_id, messages, max_tokens, idd, prompt_text
                )
                if response is None and response_text is None:
                    return  # error already sent

            if isinstance(response, dict):
                resolved_model = response.get("_resolved_model", model_id)
                fallback_triggered = response.get("_fallback_triggered", False)
            elif response is not None:
                resolved_model = getattr(response, "_resolved_model", model_id)
                fallback_triggered = getattr(response, "_fallback_triggered", False)

            if _armor:
                safe, _ = _armor.check_response(response_text)
                if not safe:
                    response_text = "[Response blocked by content policy]"

            # --- Chargeback log ---
            usage_dict = _llm.get_response_usage(response)
            _chargeback.log(
                tenant_id=idd.get("tenant_id", "default"),
                identity=idd.get("identity", "unknown"),
                model=resolved_model,
                intent=intent,
                usage=usage_dict,
                custom_labels=idd.get("custom_labels", {}),
            )

            telemetry_dict = {
                "tenant_id": idd.get("tenant_id", "default"),
                "identity": idd.get("identity", identity),
                "intent": intent,
                "selected_model": resolved_model,
                "fallback_triggered": fallback_triggered,
                "bigquery_logged": True,
            }

            # --- Serialize response ---
            if request_format == "anthropic":
                body_bytes = _llm.to_anthropic_format(response, resolved_model, override_text=response_text)
            elif request_format == "vertex":
                body_bytes = _llm.to_vertex_format(response, resolved_model, override_text=response_text)
            else:
                body_bytes = _llm.to_openai_format(response, resolved_model, override_text=response_text, telemetry=telemetry_dict)

            self.send_response_body(200, body_bytes)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    server = HTTPServer(("0.0.0.0", port), GatewayHandler)
    logger.info("Starting AI Gateway HTTP server on port %d (project=%s, region=%s)", port, PROJECT, REGION)
    server.serve_forever()
