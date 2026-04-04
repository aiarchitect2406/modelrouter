"""GenAI SDK wrapper for multi-provider LLM calls.

Supports Google Gemini, Anthropic Claude (via Vertex Model Garden),
Meta Llama, and Mistral (both via Vertex MaaS) — all through the
unified google-genai SDK with Vertex AI backend.

Input: OpenAI ChatCompletion messages format.
Output: OpenAI ChatCompletion JSON bytes (for ImmediateResponse body).
"""

import json
import logging
import os
import uuid

import yaml
from google import genai
from google.genai.types import Content, GenerateContentConfig, Part

logger = logging.getLogger(__name__)


def _load_model_catalog() -> dict:
    """Load the model catalog from classifier_config.yaml."""
    config_path = os.path.join(os.path.dirname(__file__), "classifier_config.yaml")
    with open(config_path) as f:
        config = yaml.safe_load(f)
    return config.get("model_catalog", {})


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
            # Anthropic uses "user" and "assistant"
            anthropic_role = "assistant" if role == "assistant" else "user"
            msgs.append({"role": anthropic_role, "content": text})
    return msgs, "\n".join(system_parts)


class LLMClient:
    """Calls any Vertex AI model and returns a response with usage metadata."""

    def __init__(self, project: str, region: str):
        self._client = genai.Client(vertexai=True, project=project, location=region)
        self._catalog = _load_model_catalog()

    def call(self, model_id: str, openai_messages: list[dict],
             max_tokens: int = 2048):
        """Call the specified model and return the GenAI response object."""
        cfg = self._catalog.get(model_id)
        if not cfg:
            raise ValueError(f"Unknown model: {model_id}")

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
            return self._client.models.generate_content(
                model=vertex_model,
                contents=msgs,
                config=GenerateContentConfig(
                    system_instruction=system if system else None,
                    max_output_tokens=max_tokens,
                ),
            )
        else:
            # Meta Llama and Mistral: Vertex MaaS accepts OpenAI-compatible format
            return self._client.models.generate_content(
                model=vertex_model,
                contents=openai_messages,
                config=GenerateContentConfig(max_output_tokens=max_tokens),
            )

    def to_openai_format(self, response, model_id: str,
                          override_text: str = None) -> bytes:
        """Serialize GenAI response to OpenAI ChatCompletion JSON bytes."""
        text = override_text if override_text is not None else response.text
        usage = response.usage_metadata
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
                "prompt_tokens": getattr(usage, "prompt_token_count", 0) or 0,
                "completion_tokens": getattr(usage, "candidates_token_count", 0) or 0,
                "total_tokens": getattr(usage, "total_token_count", 0) or 0,
            },
        }).encode()
