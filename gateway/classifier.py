"""Config-driven Gemini Flash Lite intent classifier.

Loads classifier_config.yaml (or a GCS override) to build a few-shot prompt,
calls Gemini 2.5 Flash Lite, and returns (intent, model_id) for routing.

ISVs customise intents, few-shot examples, and model mappings in the YAML
without rebuilding the container. Set CLASSIFIER_CONFIG_GCS_URI to point to
a GCS object for runtime override.
"""

import json
import logging
import os
from typing import Optional

import yaml
from google import genai
from google.genai.types import GenerateContentConfig
from pydantic import BaseModel

logger = logging.getLogger(__name__)

class IntentResponse(BaseModel):
    intent: str


def _load_config() -> dict:
    """Load classifier config from GCS URI (if set) or bundled YAML."""
    gcs_uri = os.environ.get("CLASSIFIER_CONFIG_GCS_URI", "").strip()
    if gcs_uri:
        from google.cloud import storage
        bucket_name, blob_name = gcs_uri.replace("gs://", "").split("/", 1)
        client = storage.Client()
        blob = client.bucket(bucket_name).blob(blob_name)
        content = blob.download_as_text()
        return yaml.safe_load(content)

    config_path = os.path.join(os.path.dirname(__file__), "classifier_config.yaml")
    with open(config_path) as f:
        return yaml.safe_load(f)


class Classifier:
    """Classifies a prompt into an intent and selects the best allowed model."""

    def __init__(self, config: dict, genai_client):
        self._config = config
        self._client = genai_client
        self._intents = config.get("intents", {})
        self._catalog = config.get("model_catalog", {})
        self._default_intent = config.get("default_intent", "GENERAL")
        self._classification_model = config.get(
            "classification_model", "gemini-2.5-flash-lite"
        )
        self._timeout = config.get("classification_timeout_seconds", 3)

    @classmethod
    def from_config(cls) -> "Classifier":
        config = _load_config()
        project = os.environ.get("VERTEX_PROJECT", "")
        region = os.environ.get("VERTEX_REGION", "us-central1")
        # Gemini 3.x classification models require the global endpoint.
        # Check the catalog entry for the configured classification model.
        catalog = config.get("model_catalog", {})
        classification_model = config.get("classification_model", "gemini-2.5-flash-lite")
        model_cfg = catalog.get(classification_model, {})
        client_location = model_cfg.get("location", region)
        client = genai.Client(vertexai=True, project=project, location=client_location)
        return cls(config, client)

    def _build_system_prompt(self) -> str:
        intent_list = ", ".join(self._intents.keys())
        intent_descriptions = "\n".join(
            f"  {name}: {data['description']}"
            for name, data in self._intents.items()
        )
        few_shot_examples = self._config.get("few_shot_examples", [])
        few_shot_block = "\n".join(
            f"  User: {ex['user']}\n  Intent: {ex['intent']}"
            for ex in few_shot_examples
        )
        template = self._config.get("system_prompt_template", "")
        return template.format(
            intent_list=intent_list,
            intent_descriptions=intent_descriptions,
            few_shot_block=few_shot_block,
        )

    def _select_model(self, intent: str, allowed_models: list[str]) -> str:
        """Pick the intent's preferred model if allowed; fall back to first allowed."""
        preferred = self._intents.get(intent, {}).get("model")
        if preferred and preferred in allowed_models:
            return preferred
        # Fall back to first allowed model that is in the catalog
        for model in allowed_models:
            if model in self._catalog:
                return model
        # Last resort: return first allowed model regardless
        return allowed_models[0] if allowed_models else preferred

    def classify(self, prompt: str, allowed_models: list[str]) -> tuple[str, str]:
        """Return (intent, model_id) for the given prompt.

        Falls back to (default_intent, first_allowed_model) on any error.
        """
        system_prompt = self._build_system_prompt()
        vertex_model = self._catalog.get(self._classification_model, {}).get(
            "vertex_model", self._classification_model
        )
        try:
            response = self._client.models.generate_content(
                model=vertex_model,
                contents=prompt,
                config=GenerateContentConfig(
                    system_instruction=system_prompt,
                    max_output_tokens=32,
                    temperature=0.0,
                    response_mime_type="application/json",
                    response_schema=IntentResponse,
                ),
            )
            parsed = json.loads(response.text)
            intent = parsed.get("intent", self._default_intent).upper()
            if intent not in self._intents:
                intent = self._default_intent
        except Exception as exc:
            logger.warning("Classification failed (%s); using default intent", exc)
            intent = self._default_intent

        model_id = self._select_model(intent, allowed_models)
        return intent, model_id
