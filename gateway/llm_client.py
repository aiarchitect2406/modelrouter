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

import yaml
from google import genai
from google.genai.types import Content, GenerateContentConfig, Part
from anthropic import AnthropicVertex

logger = logging.getLogger(__name__)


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
    max_tokens = body.get("max_tokens", 2048)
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
    max_tokens = gen_cfg.get("maxOutputTokens", 2048)

    # Map short model names to catalog IDs (e.g. "gemini-2.5-pro" → already a catalog key)
    model = path_model
    return openai_messages, model, max_tokens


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


# ── Response serialisers ─────────────────────────────────────────────────────

class LLMClient:
    """Calls any Vertex AI model and returns a response with usage metadata."""

    def __init__(self, project: str, region: str):
        self._client = genai.Client(vertexai=True, project=project, location=region)
        self._anthropic_client = AnthropicVertex(region=region, project_id=project)
        self._catalog = _load_model_catalog()

    def call(self, model_id: str, openai_messages: list[dict],
             max_tokens: int = 2048):
        """Call the specified model and return the GenAI response object.

        Always accepts OpenAI-format messages regardless of the original caller format.
        """
        cfg = self._catalog.get(model_id)
        if not cfg:
            raise ValueError(f"Unknown model: {model_id!r}. "
                             f"Available: {list(self._catalog)}")

        vertex_model = cfg["vertex_model"]
        publisher = cfg["publisher"]

        if publisher == "google":
            contents, system = _openai_to_gemini(openai_messages)
            return self._client.models.generate_content(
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
            return self._anthropic_client.messages.create(**kwargs)
        else:
            # Meta Llama and Mistral: Vertex MaaS accepts OpenAI-compatible format
            return self._client.models.generate_content(
                model=vertex_model,
                contents=openai_messages,
                config=GenerateContentConfig(max_output_tokens=max_tokens),
            )

    def call_stream(self, model_id: str, openai_messages: list[dict],
                    max_tokens: int = 2048):
        """Call the specified model and yield chunks from the GenAI response stream."""
        cfg = self._catalog.get(model_id)
        if not cfg:
            raise ValueError(f"Unknown model: {model_id!r}")

        vertex_model = cfg["vertex_model"]
        publisher = cfg["publisher"]

        if publisher == "google":
            contents, system = _openai_to_gemini(openai_messages)
            return self._client.models.generate_content_stream(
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
            return self._anthropic_client.messages.stream(**kwargs)
        else:
            return self._client.models.generate_content_stream(
                model=vertex_model,
                contents=openai_messages,
                config=GenerateContentConfig(max_output_tokens=max_tokens),
            )

    def get_response_text(self, response) -> str:
        if response is None:
            return ""
        if hasattr(response, 'text'):
            return response.text
        return response.content[0].text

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
                          override_text: str = None) -> bytes:
        """OpenAI ChatCompletion response — for POST /v1/chat/completions callers."""
        text = override_text if override_text is not None else self.get_response_text(response)
        usage = self.get_response_usage(response)
        prompt_tokens = usage["prompt_tokens"]
        completion_tokens = usage["completion_tokens"]
        total_tokens = usage["total_tokens"]

        return json.dumps({
            "id": f"chatcmpl-{uuid.uuid4().hex[:12]}",
            "object": "chat.completion",
            "created": int(__import__("time").time()),
            "model": model_id,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": text},
                    "finish_reason": "stop",
                }
            ],
            "usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": total_tokens,
            },
        }).encode()

    def to_openai_chunk(self, chunk, model_id: str) -> bytes:
        """Format a GenAI chunk as an OpenAI chat.completion.chunk SSE."""
        text = chunk.text or ""
        finish_reason = None
        if chunk.candidates and chunk.candidates[0].finish_reason:
            finish_reason = str(chunk.candidates[0].finish_reason).lower()
            if finish_reason == "stop":
                finish_reason = "stop"
                
        return f"data: {json.dumps({
            'id': f'chatcmpl-{uuid.uuid4().hex[:12]}',
            'object': 'chat.completion.chunk',
            'created': int(__import__('time').time()),
            'model': model_id,
            'choices': [
                {
                    'index': 0,
                    'delta': {'content': text},
                    'finish_reason': finish_reason
                }
            ]
        })}\n\n".encode()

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
            "stop_reason": "end_turn",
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
                    "finishReason": "STOP",
                }
            ],
            "usageMetadata": {
                "promptTokenCount": prompt_tokens,
                "candidatesTokenCount": completion_tokens,
                "totalTokenCount": prompt_tokens + completion_tokens,
            },
            "modelVersion": model_id,
        }).encode()
