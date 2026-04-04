"""Unit tests for llm_client.py — multi-provider LLM calls and OpenAI format output."""

import json
from unittest.mock import MagicMock, patch

import pytest


SAMPLE_CATALOG = {
    "gemini-2.5-pro": {"publisher": "google", "vertex_model": "gemini-2.5-pro",
                        "description": "Most capable"},
    "gemini-2.5-flash": {"publisher": "google", "vertex_model": "gemini-2.5-flash",
                          "description": "Fast"},
    "claude-sonnet-4-6": {"publisher": "anthropic",
                           "vertex_model": "claude-sonnet-4@20250514",
                           "description": "Balanced"},
    "llama-4-maverick": {"publisher": "meta",
                          "vertex_model": "llama-4-maverick-instruct-maas",
                          "description": "Meta open model"},
    "mistral-medium-3": {"publisher": "mistral",
                          "vertex_model": "mistral-medium-2505",
                          "description": "Mistral frontier"},
}

SAMPLE_MESSAGES = [
    {"role": "system", "content": "You are a helpful assistant."},
    {"role": "user", "content": "Hello, world!"},
]


def _make_mock_response(text="Hello from LLM"):
    resp = MagicMock()
    resp.text = text
    resp.usage_metadata.prompt_token_count = 10
    resp.usage_metadata.candidates_token_count = 5
    resp.usage_metadata.total_token_count = 15
    return resp


@pytest.fixture
def llm_client():
    with patch("llm_client._load_model_catalog", return_value=SAMPLE_CATALOG), \
         patch("google.genai.Client") as mock_genai_cls:
        mock_client = MagicMock()
        mock_genai_cls.return_value = mock_client
        from llm_client import LLMClient
        client = LLMClient("test-project", "us-central1")
        client._client = mock_client
        client._catalog = SAMPLE_CATALOG
        return client, mock_client


def test_google_model_call(llm_client):
    """Google publisher uses Gemini Content format."""
    client, mock_genai = llm_client
    mock_genai.models.generate_content.return_value = _make_mock_response()

    resp = client.call("gemini-2.5-pro", SAMPLE_MESSAGES, max_tokens=512)

    mock_genai.models.generate_content.assert_called_once()
    call_kwargs = mock_genai.models.generate_content.call_args
    assert call_kwargs.kwargs["model"] == "gemini-2.5-pro"


def test_anthropic_model_call(llm_client):
    """Anthropic publisher uses Anthropic Messages API format."""
    client, mock_genai = llm_client
    mock_genai.models.generate_content.return_value = _make_mock_response()

    client.call("claude-sonnet-4-6", SAMPLE_MESSAGES)

    call_kwargs = mock_genai.models.generate_content.call_args
    assert call_kwargs.kwargs["model"] == "claude-sonnet-4@20250514"


def test_meta_model_call(llm_client):
    """Meta Llama MaaS passes messages in OpenAI-compatible format."""
    client, mock_genai = llm_client
    mock_genai.models.generate_content.return_value = _make_mock_response()

    client.call("llama-4-maverick", SAMPLE_MESSAGES)

    call_kwargs = mock_genai.models.generate_content.call_args
    assert call_kwargs.kwargs["model"] == "llama-4-maverick-instruct-maas"


def test_mistral_model_call(llm_client):
    """Mistral MaaS uses OpenAI-compatible format."""
    client, mock_genai = llm_client
    mock_genai.models.generate_content.return_value = _make_mock_response()

    client.call("mistral-medium-3", SAMPLE_MESSAGES)

    call_kwargs = mock_genai.models.generate_content.call_args
    assert call_kwargs.kwargs["model"] == "mistral-medium-2505"


def test_to_openai_format_structure(llm_client):
    """Output must be valid OpenAI ChatCompletion JSON."""
    client, _ = llm_client
    mock_resp = _make_mock_response("The answer is 42.")
    output = client.to_openai_format(mock_resp, "gemini-2.5-pro")
    data = json.loads(output)

    assert data["object"] == "chat.completion"
    assert data["model"] == "gemini-2.5-pro"
    assert len(data["choices"]) == 1
    assert data["choices"][0]["message"]["role"] == "assistant"
    assert data["choices"][0]["message"]["content"] == "The answer is 42."
    assert data["choices"][0]["finish_reason"] == "stop"
    assert data["usage"]["prompt_tokens"] == 10
    assert data["usage"]["completion_tokens"] == 5
    assert data["usage"]["total_tokens"] == 15


def test_to_openai_format_with_override_text(llm_client):
    """override_text replaces the LLM response text."""
    client, _ = llm_client
    mock_resp = _make_mock_response("Original text")
    output = client.to_openai_format(mock_resp, "gemini-2.5-flash",
                                      override_text="[Blocked]")
    data = json.loads(output)
    assert data["choices"][0]["message"]["content"] == "[Blocked]"


def test_call_raises_on_unknown_model(llm_client):
    """Calling with an unknown model ID should raise ValueError."""
    client, _ = llm_client
    with pytest.raises(ValueError, match="Unknown model"):
        client.call("does-not-exist", SAMPLE_MESSAGES)


def test_system_message_extracted_for_google(llm_client):
    """System messages should be extracted as system_instruction for Gemini."""
    client, mock_genai = llm_client
    mock_genai.models.generate_content.return_value = _make_mock_response()

    messages = [
        {"role": "system", "content": "You are a coder."},
        {"role": "user", "content": "Write hello world."},
    ]
    client.call("gemini-2.5-pro", messages)

    call_kwargs = mock_genai.models.generate_content.call_args
    config = call_kwargs.kwargs.get("config")
    assert config is not None
    # System instruction should contain the system message text
    assert "You are a coder." in str(config.system_instruction)
