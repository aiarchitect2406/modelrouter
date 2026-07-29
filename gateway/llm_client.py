"""GenAI SDK wrapper for multi-provider LLM calls.

Supports Google Gemini, Anthropic Claude (via Vertex Model Garden),
Meta Llama, and Mistral (both via Vertex MaaS) — all through the
unified google-genai SDK with Vertex AI backend.

Input formats accepted (detected by the callout layer):
  - OpenAI ChatCompletion   POST /v1/chat/completions
  - Anthropic Messages API  POST /v1/messages
  - Vertex AI generateContent  POST /v1/projects/.../models/{model}:generateContent

Output format matches the caller's input format so existing client SDKs work
without any code changes.
"""

import json
import logging
import os
import re
import uuid

import requests
import yaml
import google.auth
import google.auth.transport.requests
from google import genai
from google.genai.types import Content, GenerateContentConfig, Part
from anthropic import AnthropicVertex

logger = logging.getLogger(__name__)

# Ceiling on generated tokens when the caller doesn't specify one. Reasoning
# models (Claude Sonnet/Opus 5) spend part of this budget on thinking tokens
# before emitting any answer, so a small default truncates the visible reply.
DEFAULT_MAX_TOKENS = 8192

# Anthropic stop_reason → OpenAI finish_reason.
_ANTHROPIC_STOP_REASONS = {
    "end_turn": "stop",
    "stop_sequence": "stop",
    "max_tokens": "length",
    "tool_use": "tool_calls",
    "refusal": "content_filter",
}

# Reverse mappings, so a caller using the Anthropic or Vertex wire format sees a
# truncated response reported in its own vocabulary rather than a clean stop.
_OPENAI_TO_ANTHROPIC_STOP = {
    "stop": "end_turn",
    "length": "max_tokens",
    "tool_calls": "tool_use",
    "content_filter": "refusal",
}
_OPENAI_TO_VERTEX_FINISH = {
    "stop": "STOP",
    "length": "MAX_TOKENS",
    "content_filter": "SAFETY",
}


# ── Quota / 429 error detection ──────────────────────────────────────────────

def is_quota_error(exc: Exception) -> bool:
    """Return True if the exception is a Vertex AI quota / rate-limit error (HTTP 429).

    Catches both pay-as-you-go shared quota exhaustion and Provisioned Throughput
    quota exhaustion. These are the only cases where trying a fallback model makes
    sense — all other errors (auth, bad request, model error) should fail fast.
    """
    msg = str(exc).lower()
    return (
        "resource exhausted" in msg
        or "429" in msg
        or "quota" in msg
        or "rate limit" in msg
        or "too many requests" in msg
    )


QUOTA_SIM_SUFFIX = "-quota-sim"


def _raise_if_quota_sim(model_id: str) -> None:
    """Raise a synthetic 429 for demo/test models ending in '-quota-sim'.

    Requesting e.g. "gemini-3.6-flash-quota-sim" deterministically simulates a
    quota outage on that model so the fallback chain can be demonstrated without
    exhausting real Vertex AI quota. The request never reaches Vertex AI.
    """
    if model_id.endswith(QUOTA_SIM_SUFFIX):
        raise RuntimeError(
            f"429 RESOURCE_EXHAUSTED (simulated): quota exhausted for {model_id}"
        )


def is_pt_quota_error(exc: Exception) -> bool:
    """Return True if the 429 is specifically a Provisioned Throughput exhaustion.

    PT quota errors mean reserved capacity is used up. Retrying the same model
    will not help — the gateway should immediately fall to the next model in the
    fallback chain rather than applying any backoff.

    PT error message from Vertex AI: "Too many requests. Exceeded the Provisioned Throughput."
    """
    msg = str(exc).lower()
    return "provisioned throughput" in msg or "exceeded the provisioned" in msg


# ── Model catalog ────────────────────────────────────────────────────────────

def _load_model_catalog() -> dict:
    """Load the model catalog from classifier_config.yaml."""
    config_path = os.path.join(os.path.dirname(__file__), "classifier_config.yaml")
    with open(config_path) as f:
        config = yaml.safe_load(f)
    return config.get("model_catalog", {})


# ── Request format parsers ───────────────────────────────────────────────────

def _content_to_text(content) -> str:
    """Normalise Anthropic content (string or content-block array) to plain text."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            block.get("text", "") for block in content if block.get("type") == "text"
        )
    return str(content)


def parse_anthropic_request(body: dict) -> tuple[list[dict], str | None, int]:
    """Parse an Anthropic Messages API request body into (openai_messages, model, max_tokens).

    Anthropic POST /v1/messages:
      { "model": "claude-...", "messages": [...], "max_tokens": 1024,
        "system": "You are ...", ... }

    Returns messages in OpenAI format so the rest of the pipeline is unchanged.
    """
    openai_messages = []
    system = body.get("system", "")
    if system:
        openai_messages.append({"role": "system", "content": _content_to_text(system)})

    for msg in body.get("messages", []):
        role = msg.get("role", "user")
        # Anthropic "assistant" maps to OpenAI "assistant"; everything else → "user"
        openai_role = "assistant" if role == "assistant" else "user"
        openai_messages.append({
            "role": openai_role,
            "content": _content_to_text(msg.get("content", "")),
        })

    model = body.get("model")
    max_tokens = body.get("max_tokens", DEFAULT_MAX_TOKENS)
    return openai_messages, model, max_tokens


def parse_vertex_request(body: dict, path_model: str | None) -> tuple[list[dict], str | None, int]:
    """Parse a Vertex AI generateContent request body into (openai_messages, model, max_tokens).

    Vertex POST /v1/projects/.../models/{model}:generateContent:
      { "contents": [{"role": "user", "parts": [{"text": "..."}]}],
        "systemInstruction": {"parts": [{"text": "..."}]},
        "generationConfig": {"maxOutputTokens": 2048} }

    Model is taken from the URL path (path_model), not the body.
    Returns messages in OpenAI format.
    """
    openai_messages = []

    sys_instruction = body.get("systemInstruction")
    if sys_instruction:
        parts = sys_instruction.get("parts", [])
        sys_text = "".join(p.get("text", "") for p in parts)
        if sys_text:
            openai_messages.append({"role": "system", "content": sys_text})

    for item in body.get("contents", []):
        role = item.get("role", "user")
        # Vertex uses "model" for assistant turns; OpenAI uses "assistant"
        openai_role = "assistant" if role == "model" else "user"
        parts = item.get("parts", [])
        text = "".join(p.get("text", "") for p in parts)
        openai_messages.append({"role": openai_role, "content": text})

    gen_cfg = body.get("generationConfig", {})
    max_tokens = gen_cfg.get("maxOutputTokens", DEFAULT_MAX_TOKENS)

    # Map short model names to catalog IDs (e.g. "gemini-3.6-flash" → already a catalog key)
    model = path_model
    return openai_messages, model, max_tokens


def _maas_model_path(cfg: dict, publisher: str) -> str:
    """Full publisher resource path for a Vertex MaaS model.

    The GenAI SDK resolves a bare model name against publishers/google, so
    "grok-4.20-reasoning" becomes publishers/google/models/grok-4.20-reasoning
    and 404s. Third-party MaaS models (xAI, Meta, Mistral, AI21) must carry an
    explicit publisher prefix. Catalog entries stay clean — the prefix is
    derived from the entry's `publisher` field unless vertex_model already
    spells out a full path.
    """
    vertex_model = cfg["vertex_model"]
    if "/" in vertex_model:
        return vertex_model
    return f"publishers/{publisher}/models/{vertex_model}"


# ── Internal format converters (OpenAI → provider format) ────────────────────

def _openai_to_gemini(messages: list[dict]) -> tuple[list[Content], str]:
    """Convert OpenAI messages to Gemini Content list + system instruction."""
    system_parts = []
    contents = []
    for msg in messages:
        role = msg.get("role", "user")
        text = msg.get("content", "")
        if role == "system":
            system_parts.append(text)
        elif role == "assistant":
            contents.append(Content(role="model", parts=[Part(text=text)]))
        else:
            contents.append(Content(role="user", parts=[Part(text=text)]))
    return contents, "\n".join(system_parts)


def _openai_to_anthropic(messages: list[dict]) -> tuple[list[dict], str]:
    """Convert OpenAI messages to Anthropic Messages API format."""
    system_parts = []
    msgs = []
    for msg in messages:
        role = msg.get("role", "user")
        text = msg.get("content", "")
        if role == "system":
            system_parts.append(text)
        else:
            anthropic_role = "assistant" if role == "assistant" else "user"
            msgs.append({"role": anthropic_role, "content": text})
    return msgs, "\n".join(system_parts)


# ── Custom endpoint response wrapper ────────────────────────────────────────

class _OpenAICompatResponse:
    """Wraps an OpenAI-compatible HTTP response to match the GenAI SDK interface.

    Allows response formatters (to_openai_format, to_anthropic_format, etc.) to
    work identically whether the response came from Vertex AI or a custom endpoint.
    """

    def __init__(self, data: dict):
        choice = data.get("choices", [{}])[0]
        self.text = choice.get("message", {}).get("content", "")
        usage = data.get("usage", {})
        prompt = usage.get("prompt_tokens", 0)
        completion = usage.get("completion_tokens", 0)

        class _Usage:
            prompt_token_count = prompt
            candidates_token_count = completion
            total_token_count = prompt + completion

        self.usage_metadata = _Usage()

    def __repr__(self):
        return f"_OpenAICompatResponse(text={self.text[:50]!r})"


# ── Response serialisers ─────────────────────────────────────────────────────

class LLMClient:
    """Calls any Vertex AI model and returns a response with usage metadata."""

    def __init__(self, project: str, region: str):
        self._project = project
        self._region = region
        self._client = genai.Client(vertexai=True, project=project, location=region)
        # Separate client for models that require the global endpoint (e.g. Gemini 3.x preview)
        self._global_client = genai.Client(vertexai=True, project=project, location="global")
        self._anthropic_client = AnthropicVertex(region=region, project_id=project)
        self._global_anthropic_client = AnthropicVertex(region="global", project_id=project)
        self._catalog = _load_model_catalog()

    def _google_client(self, cfg: dict) -> "genai.Client":
        """Return the appropriate genai Client for this model catalog entry.

        Models with location=global in the catalog (e.g. Gemini 3.x preview)
        use the global endpoint. All other Google models use the regional client.
        """
        if cfg.get("location") == "global":
            return self._global_client
        return self._client

    def _call_http(
        self,
        endpoint_url: str,
        model_name: str | None,
        openai_messages: list[dict],
        max_tokens: int,
        use_google_auth: bool = False,
        auth_token_env: str | None = None,
    ) -> _OpenAICompatResponse:
        """Call an OpenAI-compatible HTTP endpoint.

        Used for:
          - publisher=vertex_endpoint: Vertex AI prediction endpoints (fine-tuned /
            Model Garden deployed models) with automatic Google service account auth.
          - publisher=openai_compatible: vLLM on GKE or any OpenAI-compatible server;
            optional bearer token read from an env var named by auth_token_env.

        The endpoint_url must be the full path to the chat completions API, e.g.:
          http://vllm-service.ai.svc.cluster.local:8000/v1/chat/completions
          https://us-central1-aiplatform.googleapis.com/v1/projects/P/locations/L/endpoints/E/chat/completions
        """
        payload: dict = {"messages": openai_messages, "max_tokens": max_tokens}
        if model_name:
            payload["model"] = model_name

        headers = {"Content-Type": "application/json"}

        if use_google_auth:
            credentials, _ = google.auth.default(
                scopes=["https://www.googleapis.com/auth/cloud-platform"]
            )
            credentials.refresh(google.auth.transport.requests.Request())
            headers["Authorization"] = f"Bearer {credentials.token}"
        elif auth_token_env:
            token = os.environ.get(auth_token_env, "")
            if token:
                headers["Authorization"] = f"Bearer {token}"

        resp = requests.post(endpoint_url, json=payload, headers=headers, timeout=120)
        resp.raise_for_status()
        return _OpenAICompatResponse(resp.json())

    def call(self, model_id: str, openai_messages: list[dict],
             max_tokens: int = DEFAULT_MAX_TOKENS):
        """Call the specified model and return the GenAI response object.

        Always accepts OpenAI-format messages regardless of the original caller format.
        """
        _raise_if_quota_sim(model_id)
        cfg = self._catalog.get(model_id)
        if not cfg:
            raise ValueError(f"Unknown model: {model_id!r}. "
                             f"Available: {list(self._catalog)}")

        publisher = cfg["publisher"]

        if publisher == "google":
            vertex_model = cfg["vertex_model"]
            contents, system = _openai_to_gemini(openai_messages)
            return self._google_client(cfg).models.generate_content(
                model=vertex_model,
                contents=contents,
                config=GenerateContentConfig(
                    system_instruction=system if system else None,
                    max_output_tokens=max_tokens,
                ),
            )
        elif publisher == "anthropic":
            msgs, system = _openai_to_anthropic(openai_messages)
            anthropic_model = cfg.get("vertex_model", model_id)
            if anthropic_model.startswith("publishers/anthropic/models/"):
                anthropic_model = anthropic_model.replace("publishers/anthropic/models/", "")
            kwargs = {
                "model": anthropic_model,
                "messages": msgs,
                "max_tokens": max_tokens,
            }
            if system:
                kwargs["system"] = [{"type": "text", "text": system}]
            anthropic_client = self._global_anthropic_client if cfg.get("location") == "global" else self._anthropic_client
            return anthropic_client.messages.create(**kwargs)
        elif publisher == "vertex_endpoint":
            return self._call_http(
                endpoint_url=cfg["endpoint_url"],
                model_name=cfg.get("model_name"),
                openai_messages=openai_messages,
                max_tokens=max_tokens,
                use_google_auth=True,
            )
        elif publisher == "openai_compatible":
            return self._call_http(
                endpoint_url=cfg["endpoint_url"],
                model_name=cfg.get("model_name"),
                openai_messages=openai_messages,
                max_tokens=max_tokens,
                use_google_auth=False,
                auth_token_env=cfg.get("auth_token_env"),
            )
        else:
            # xAI Grok, Meta Llama, Mistral, AI21, and other Vertex MaaS models.
            # These are reached through the GenAI SDK, which always speaks the
            # Gemini contents/parts shape — passing raw OpenAI message dicts here
            # fails Pydantic validation on _GenerateContentParameters.
            contents, system = _openai_to_gemini(openai_messages)
            client = self._global_client if cfg.get("location") == "global" else self._client
            return client.models.generate_content(
                model=_maas_model_path(cfg, publisher),
                contents=contents,
                config=GenerateContentConfig(
                    system_instruction=system if system else None,
                    max_output_tokens=max_tokens,
                ),
            )

    def call_stream(self, model_id: str, openai_messages: list[dict],
                    max_tokens: int = DEFAULT_MAX_TOKENS):
        """Call the specified model and yield chunks from the GenAI response stream.

        For vertex_endpoint and openai_compatible publishers, falls back to a
        non-streaming call and yields the full response as a single chunk.
        """
        _raise_if_quota_sim(model_id)
        cfg = self._catalog.get(model_id)
        if not cfg:
            raise ValueError(f"Unknown model: {model_id!r}")

        publisher = cfg["publisher"]

        if publisher == "google":
            vertex_model = cfg["vertex_model"]
            contents, system = _openai_to_gemini(openai_messages)
            return self._google_client(cfg).models.generate_content_stream(
                model=vertex_model,
                contents=contents,
                config=GenerateContentConfig(
                    system_instruction=system if system else None,
                    max_output_tokens=max_tokens,
                ),
            )
        elif publisher == "anthropic":
            msgs, system = _openai_to_anthropic(openai_messages)
            kwargs = {
                "model": model_id,
                "messages": msgs,
                "max_tokens": max_tokens,
            }
            if system:
                kwargs["system"] = [{"type": "text", "text": system}]
            anthropic_client = self._global_anthropic_client if cfg.get("location") == "global" else self._anthropic_client
            return anthropic_client.messages.stream(**kwargs)
        elif publisher in ("vertex_endpoint", "openai_compatible"):
            # Yield the full response as a single chunk for custom endpoints.
            response = self.call(model_id, openai_messages, max_tokens)

            class _SingleChunk:
                text = response.text
                candidates = [type("C", (), {"finish_reason": "stop"})()]

            return iter([_SingleChunk()])
        else:
            # xAI Grok, Meta Llama, Mistral, AI21 MaaS — Gemini contents shape,
            # not raw OpenAI messages (see the matching branch in call()).
            contents, system = _openai_to_gemini(openai_messages)
            client = self._global_client if cfg.get("location") == "global" else self._client
            return client.models.generate_content_stream(
                model=_maas_model_path(cfg, publisher),
                contents=contents,
                config=GenerateContentConfig(
                    system_instruction=system if system else None,
                    max_output_tokens=max_tokens,
                ),
            )

    def get_response_text(self, response) -> str:
        if response is None:
            return ""
        if hasattr(response, 'text') and response.text is not None:
            return response.text
        if hasattr(response, 'content') and response.content:
            # Anthropic returns a list of content blocks. Reasoning models emit a
            # `thinking` block first, so content[0] is frequently not the answer —
            # taking only the first block silently returns "". Concatenate every
            # text block and drop thinking / redacted_thinking. Blocks with no
            # `type` are treated as text so simple stubs keep working.
            return "".join(
                b.text for b in response.content
                if getattr(b, 'type', 'text') == 'text' and getattr(b, 'text', None)
            )
        return ""

    def get_finish_reason(self, response) -> str:
        """Map a provider stop reason onto an OpenAI `finish_reason`.

        Anthropic reports `stop_reason`; Gemini reports candidates[0].finish_reason.
        A response truncated at max_tokens must not be reported as a clean "stop" —
        callers rely on this to tell a complete answer from a cut-off one.
        """
        stop_reason = getattr(response, 'stop_reason', None)
        if stop_reason:
            return _ANTHROPIC_STOP_REASONS.get(stop_reason, "stop")
        candidates = getattr(response, 'candidates', None)
        if candidates:
            raw = str(getattr(candidates[0], 'finish_reason', '') or "").upper()
            if "MAX_TOKENS" in raw:
                return "length"
            if any(k in raw for k in ("SAFETY", "BLOCKLIST", "RECITATION", "PROHIBITED")):
                return "content_filter"
        return "stop"

    def get_response_usage(self, response) -> dict:
        if response is None:
            return {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        if hasattr(response, 'usage_metadata'):
            usage = response.usage_metadata
            return {
                "prompt_tokens": getattr(usage, "prompt_token_count", 0) or 0,
                "completion_tokens": getattr(usage, "candidates_token_count", 0) or 0,
                "total_tokens": getattr(usage, "total_token_count", 0) or 0,
            }
        return {
            "prompt_tokens": response.usage.input_tokens,
            "completion_tokens": response.usage.output_tokens,
            "total_tokens": response.usage.input_tokens + response.usage.output_tokens,
        }

    # ── Response formatters ──────────────────────────────────────────────────

    def to_openai_format(self, response, model_id: str,
                          override_text: str = None, telemetry: dict = None) -> bytes:
        """OpenAI ChatCompletion response — for POST /v1/chat/completions callers."""
        text = override_text if override_text is not None else self.get_response_text(response)
        usage = self.get_response_usage(response)
        prompt_tokens = usage["prompt_tokens"]
        completion_tokens = usage["completion_tokens"]
        total_tokens = usage["total_tokens"]

        # FinOps cost estimation
        rate_per_1k = 0.000075 if "flash" in model_id.lower() else 0.003
        cost_est_usd = round((total_tokens / 1000.0) * rate_per_1k, 6)

        telemetry_payload = telemetry.copy() if telemetry else {}
        telemetry_payload["cost_est_usd"] = cost_est_usd

        return json.dumps({
            "id": f"chatcmpl-{uuid.uuid4().hex[:12]}",
            "object": "chat.completion",
            "created": int(__import__("time").time()),
            "model": model_id,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": text},
                    "finish_reason": self.get_finish_reason(response),
                }
            ],
            "usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": total_tokens,
            },
            "telemetry": telemetry_payload,
        }).encode()

    def to_openai_chunk(self, chunk, model_id: str) -> bytes:
        """Format a GenAI chunk as an OpenAI chat.completion.chunk SSE."""
        text = chunk.text or ""
        finish_reason = None
        if chunk.candidates and chunk.candidates[0].finish_reason:
            finish_reason = str(chunk.candidates[0].finish_reason).lower()
            if finish_reason == "stop":
                finish_reason = "stop"
                
        chunk_data = {
            "id": f"chatcmpl-{uuid.uuid4().hex[:12]}",
            "object": "chat.completion.chunk",
            "created": int(__import__("time").time()),
            "model": model_id,
            "choices": [
                {
                    "index": 0,
                    "delta": {"content": text},
                    "finish_reason": finish_reason
                }
            ]
        }
        return f"data: {json.dumps(chunk_data)}\n\n".encode()

    def to_anthropic_format(self, response, model_id: str,
                             override_text: str = None) -> bytes:
        """Anthropic Messages API response — for POST /v1/messages callers.

        Anthropic Python SDK and other Anthropic-format callers get a native
        response without any client-side changes.
        """
        text = override_text if override_text is not None else self.get_response_text(response)
        usage = self.get_response_usage(response)
        return json.dumps({
            "id": f"msg_{uuid.uuid4().hex[:24]}",
            "type": "message",
            "role": "assistant",
            "model": model_id,
            "content": [{"type": "text", "text": text}],
            "stop_reason": _OPENAI_TO_ANTHROPIC_STOP.get(
                self.get_finish_reason(response), "end_turn"),
            "stop_sequence": None,
            "usage": {
                "input_tokens": usage["prompt_tokens"],
                "output_tokens": usage["completion_tokens"],
            },
        }).encode()

    def to_vertex_format(self, response, model_id: str,
                          override_text: str = None) -> bytes:
        """Vertex AI generateContent response — for Vertex AI SDK callers.

        The Vertex AI Python SDK (google-cloud-aiplatform or google-genai with
        vertexai=True) can point at this gateway and receive a native Vertex
        generateContent response without any SDK changes.
        """
        text = override_text if override_text is not None else self.get_response_text(response)
        usage = self.get_response_usage(response)
        prompt_tokens = usage["prompt_tokens"]
        completion_tokens = usage["completion_tokens"]
        return json.dumps({
            "candidates": [
                {
                    "index": 0,
                    "content": {
                        "role": "model",
                        "parts": [{"text": text}],
                    },
                    "finishReason": _OPENAI_TO_VERTEX_FINISH.get(
                        self.get_finish_reason(response), "STOP"),
                }
            ],
            "usageMetadata": {
                "promptTokenCount": prompt_tokens,
                "candidatesTokenCount": completion_tokens,
                "totalTokenCount": prompt_tokens + completion_tokens,
            },
            "modelVersion": model_id,
        }).encode()
