"""Google Cloud Model Armor integration for prompt and response sanitization.

Enabled only when ENABLE_MODEL_ARMOR=true. When disabled (default), the
guard is a no-op with zero latency and zero dependency overhead.

Filters applied (configured in Terraform modules/model-armor/):
  - RAI: dangerous content, hate speech, harassment, sexually explicit content
  - SDP: personally identifiable information detection
  - Prompt injection / jailbreak detection
  - Malicious URI detection

Usage in service_callout.py:
    armor = ModelArmorGuard.from_env()  # None if disabled
    if armor:
        safe, reason = armor.check_prompt(prompt)
        safe, reason = armor.check_response(response_text)
"""

import logging
import os
from typing import Optional

logger = logging.getLogger(__name__)


class ModelArmorGuard:
    """Wraps Google Cloud Model Armor for prompt and response sanitization."""

    def __init__(self, project: str, location: str, template_id: str):
        from google.cloud.modelarmor_v1 import ModelArmorClient
        from google.api_core.client_options import ClientOptions

        endpoint = f"modelarmor.{location}.rep.googleapis.com"
        self._client = ModelArmorClient(
            client_options=ClientOptions(api_endpoint=endpoint)
        )
        self._template = (
            f"projects/{project}/locations/{location}/templates/{template_id}"
        )

    @classmethod
    def from_env(cls) -> Optional["ModelArmorGuard"]:
        """Return a guard instance, or None if ENABLE_MODEL_ARMOR != 'true'."""
        if os.environ.get("ENABLE_MODEL_ARMOR", "false").lower() != "true":
            return None
        project = os.environ.get("VERTEX_PROJECT", "")
        location = os.environ.get("VERTEX_REGION", "us-central1")
        template_id = os.environ.get("MODEL_ARMOR_TEMPLATE_ID", "")
        if not template_id:
            logger.error(
                "ENABLE_MODEL_ARMOR=true but MODEL_ARMOR_TEMPLATE_ID is not set"
            )
            return None
        return cls(project, location, template_id)

    def check_prompt(self, prompt: str) -> tuple[bool, str]:
        """Sanitize the user prompt. Returns (is_safe, reason).

        is_safe=False means the prompt matched a content filter and should be blocked.
        """
        from google.cloud.modelarmor_v1 import (
            SanitizeUserPromptRequest,
            DataItem,
        )
        try:
            resp = self._client.sanitize_user_prompt(
                SanitizeUserPromptRequest(
                    name=self._template,
                    user_prompt_data=DataItem(text=prompt),
                )
            )
            result = resp.sanitization_result
            matched = result.filter_match_state.name == "MATCH_FOUND"
            reason = str(result.filter_results) if matched else ""
            return not matched, reason
        except Exception as exc:
            logger.error("Model Armor prompt check failed: %s", exc)
            return True, ""  # fail-open: don't block on API errors

    def check_response(self, response_text: str) -> tuple[bool, str]:
        """Sanitize the LLM response. Returns (is_safe, reason).

        is_safe=False means the response matched a content filter.
        The caller should substitute a safe placeholder rather than returning the raw text.
        """
        from google.cloud.modelarmor_v1 import (
            SanitizeModelResponseRequest,
            DataItem,
        )
        try:
            resp = self._client.sanitize_model_response(
                SanitizeModelResponseRequest(
                    name=self._template,
                    model_response_data=DataItem(text=response_text),
                )
            )
            result = resp.sanitization_result
            matched = result.filter_match_state.name == "MATCH_FOUND"
            reason = str(result.filter_results) if matched else ""
            return not matched, reason
        except Exception as exc:
            logger.error("Model Armor response check failed: %s", exc)
            return True, ""  # fail-open
