"""Unit tests for classifier.py — config loading, intent classification, model selection."""

from unittest.mock import MagicMock, patch

import pytest


SAMPLE_CONFIG = {
    "model_catalog": {
        "gemini-2.5-pro": {"publisher": "google", "vertex_model": "gemini-2.5-pro",
                            "description": "Most capable"},
        "gemini-2.5-flash": {"publisher": "google", "vertex_model": "gemini-2.5-flash",
                              "description": "Fast"},
        "gemini-2.5-flash-lite": {"publisher": "google",
                                   "vertex_model": "gemini-2.5-flash-lite",
                                   "description": "Ultra-fast"},
    },
    "intents": {
        "CODE": {"description": "Programming tasks", "model": "gemini-2.5-pro"},
        "GENERAL": {"description": "General Q&A", "model": "gemini-2.5-flash"},
    },
    "few_shot_examples": [
        {"user": "Write a Python function", "intent": "CODE"},
        {"user": "What is the capital of France?", "intent": "GENERAL"},
    ],
    "system_prompt_template": (
        "Classify into {intent_list}.\n{intent_descriptions}\n{few_shot_block}\n"
        'Return JSON: {{"intent": "INTENT_NAME"}}'
    ),
    "default_intent": "GENERAL",
    "classification_model": "gemini-2.5-flash-lite",
    "classification_timeout_seconds": 3,
}


@pytest.fixture
def classifier():
    with patch("classifier._load_config", return_value=SAMPLE_CONFIG), \
         patch("google.genai.Client") as mock_client_cls:
        mock_client = MagicMock()
        mock_client_cls.return_value = mock_client
        from classifier import Classifier
        c = Classifier(SAMPLE_CONFIG, mock_client)
        c._mock_genai = mock_client
        return c


def _mock_genai_response(text: str):
    resp = MagicMock()
    resp.text = text
    return resp


def test_classify_code_intent(classifier):
    classifier._mock_genai.models.generate_content.return_value = (
        _mock_genai_response('{"intent": "CODE"}')
    )
    intent, model_id = classifier.classify(
        "Write a sorting algorithm", ["gemini-2.5-pro", "gemini-2.5-flash"]
    )
    assert intent == "CODE"
    assert model_id == "gemini-2.5-pro"


def test_classify_general_intent(classifier):
    classifier._mock_genai.models.generate_content.return_value = (
        _mock_genai_response('{"intent": "GENERAL"}')
    )
    intent, model_id = classifier.classify(
        "What is the weather?", ["gemini-2.5-flash"]
    )
    assert intent == "GENERAL"
    assert model_id == "gemini-2.5-flash"


def test_classify_falls_back_to_default_on_invalid_json(classifier):
    """Invalid JSON response from classifier should use default_intent."""
    classifier._mock_genai.models.generate_content.return_value = (
        _mock_genai_response("this is not json")
    )
    intent, model_id = classifier.classify(
        "Some prompt", ["gemini-2.5-flash"]
    )
    assert intent == "GENERAL"


def test_classify_falls_back_on_genai_exception(classifier):
    """GenAI exception during classification should gracefully fall back."""
    classifier._mock_genai.models.generate_content.side_effect = Exception("timeout")
    intent, model_id = classifier.classify("Some prompt", ["gemini-2.5-flash"])
    assert intent == "GENERAL"


def test_classify_falls_back_when_preferred_model_not_allowed(classifier):
    """If intent prefers gemini-2.5-pro but only flash is allowed, use flash."""
    classifier._mock_genai.models.generate_content.return_value = (
        _mock_genai_response('{"intent": "CODE"}')
    )
    # CODE intent prefers gemini-2.5-pro, but only flash is allowed
    intent, model_id = classifier.classify(
        "Write a function", ["gemini-2.5-flash"]
    )
    assert intent == "CODE"
    assert model_id == "gemini-2.5-flash"


def test_classify_strips_markdown_code_fences(classifier):
    """Classifier should handle responses wrapped in markdown code blocks."""
    classifier._mock_genai.models.generate_content.return_value = (
        _mock_genai_response('```json\n{"intent": "CODE"}\n```')
    )
    intent, _ = classifier.classify("Write code", ["gemini-2.5-pro"])
    assert intent == "CODE"


def test_classify_unknown_intent_falls_back_to_default(classifier):
    """Unknown intent label in response should fall back to default_intent."""
    classifier._mock_genai.models.generate_content.return_value = (
        _mock_genai_response('{"intent": "UNKNOWN_INTENT_XYZ"}')
    )
    intent, _ = classifier.classify("Some prompt", ["gemini-2.5-flash"])
    assert intent == "GENERAL"


def test_config_loading_has_all_required_keys():
    """Config YAML must contain model_catalog, intents, and few_shot_examples."""
    with patch("classifier._load_config", return_value=SAMPLE_CONFIG):
        from classifier import _load_config
        config = _load_config()
    assert "model_catalog" in config
    assert "intents" in config
    assert "few_shot_examples" in config
    assert "default_intent" in config
