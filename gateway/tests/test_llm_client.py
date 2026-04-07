"""Unit tests for llm_client.py — multi-provider LLM calls and response formatters."""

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
         patch("google.genai.Client") as mock_genai_cls, \
         patch("anthropic.AnthropicVertex") as mock_anthropic_cls:
        mock_client = MagicMock()
        mock_genai_cls.return_value = mock_client
        mock_anthropic = MagicMock()
        mock_anthropic_cls.return_value = mock_anthropic
        from llm_client import LLMClient
        client = LLMClient("test-project", "us-central1")
        client._client = mock_client
        client._anthropic_client = mock_anthropic
        client._catalog = SAMPLE_CATALOG
        return client, mock_client, mock_anthropic


# ---------------------------------------------------------------------------
# LLM call routing
# ---------------------------------------------------------------------------

def test_google_model_call(llm_client):
    """Google publisher uses Gemini Content format."""
    client, mock_genai, _ = llm_client
    mock_genai.models.generate_content.return_value = _make_mock_response()

    resp = client.call("gemini-2.5-pro", SAMPLE_MESSAGES, max_tokens=512)

    mock_genai.models.generate_content.assert_called_once()
    call_kwargs = mock_genai.models.generate_content.call_args
    assert call_kwargs.kwargs["model"] == "gemini-2.5-pro"

def test_call_stream(llm_client):
    """call_stream calls generate_content_stream."""
    client, mock_genai, _ = llm_client
    mock_genai.models.generate_content_stream.return_value = iter([_make_mock_response("Chunk")])

    resp = client.call_stream("gemini-2.5-pro", SAMPLE_MESSAGES, max_tokens=512)

    mock_genai.models.generate_content_stream.assert_called_once()
    call_kwargs = mock_genai.models.generate_content_stream.call_args
    assert call_kwargs.kwargs["model"] == "gemini-2.5-pro"


def test_anthropic_model_call(llm_client):
    """Anthropic publisher uses AnthropicVertex messages.create, not genai."""
    client, mock_genai, mock_anthropic = llm_client
    mock_anthropic.messages.create.return_value = _make_mock_response()

    client.call("claude-sonnet-4-6", SAMPLE_MESSAGES)

    # Anthropic calls go through _anthropic_client, not genai
    mock_anthropic.messages.create.assert_called_once()
    call_kwargs = mock_anthropic.messages.create.call_args
    assert call_kwargs.kwargs["model"] == "claude-sonnet-4-6"
    # genai should NOT have been called for an anthropic model
    mock_genai.models.generate_content.assert_not_called()


def test_meta_model_call(llm_client):
    """Meta Llama MaaS passes messages in OpenAI-compatible format."""
    client, mock_genai, _ = llm_client
    mock_genai.models.generate_content.return_value = _make_mock_response()

    client.call("llama-4-maverick", SAMPLE_MESSAGES)

    call_kwargs = mock_genai.models.generate_content.call_args
    assert call_kwargs.kwargs["model"] == "llama-4-maverick-instruct-maas"


def test_mistral_model_call(llm_client):
    """Mistral MaaS uses OpenAI-compatible format."""
    client, mock_genai, _ = llm_client
    mock_genai.models.generate_content.return_value = _make_mock_response()

    client.call("mistral-medium-3", SAMPLE_MESSAGES)

    call_kwargs = mock_genai.models.generate_content.call_args
    assert call_kwargs.kwargs["model"] == "mistral-medium-2505"


def test_call_raises_on_unknown_model(llm_client):
    """Calling with an unknown model ID should raise ValueError."""
    client, *_ = llm_client
    with pytest.raises(ValueError, match="Unknown model"):
        client.call("does-not-exist", SAMPLE_MESSAGES)


def test_system_message_extracted_for_google(llm_client):
    """System messages should be extracted as system_instruction for Gemini."""
    client, mock_genai, _ = llm_client
    mock_genai.models.generate_content.return_value = _make_mock_response()

    messages = [
        {"role": "system", "content": "You are a coder."},
        {"role": "user", "content": "Write hello world."},
    ]
    client.call("gemini-2.5-pro", messages)

    call_kwargs = mock_genai.models.generate_content.call_args
    config = call_kwargs.kwargs.get("config")
    assert config is not None
    assert "You are a coder." in str(config.system_instruction)


# ---------------------------------------------------------------------------
# Response formatters
# ---------------------------------------------------------------------------

def test_to_openai_format_structure(llm_client):
    """Output must be valid OpenAI ChatCompletion JSON."""
    client, *_ = llm_client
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

def test_to_openai_chunk(llm_client):
    """Output must be valid OpenAI chat.completion.chunk SSE."""
    client, *_ = llm_client
    mock_chunk = MagicMock()
    mock_chunk.text = "Chunk content"
    mock_chunk.candidates = [MagicMock(finish_reason="STOP")]
    
    output = client.to_openai_chunk(mock_chunk, "gemini-2.5-pro")
    
    assert output.startswith(b"data: ")
    json_str = output[6:].decode().strip()
    data = json.loads(json_str)
    
    assert data["object"] == "chat.completion.chunk"
    assert data["model"] == "gemini-2.5-pro"
    assert len(data["choices"]) == 1
    assert data["choices"][0]["delta"]["content"] == "Chunk content"
    assert data["choices"][0]["finish_reason"] == "stop"

def test_to_openai_format_with_override_text(llm_client):
    """override_text replaces the LLM response text."""
    client, *_ = llm_client
    mock_resp = _make_mock_response("Original text")
    output = client.to_openai_format(mock_resp, "gemini-2.5-flash",
                                      override_text="[Blocked]")
    data = json.loads(output)
    assert data["choices"][0]["message"]["content"] == "[Blocked]"


def test_to_anthropic_format_structure(llm_client):
    """Output must be a valid Anthropic Messages API response."""
    client, *_ = llm_client
    mock_resp = _make_mock_response("Hello from Claude!")
    output = client.to_anthropic_format(mock_resp, "claude-sonnet-4-6")
    data = json.loads(output)

    assert data["type"] == "message"
    assert data["role"] == "assistant"
    assert data["model"] == "claude-sonnet-4-6"
    assert len(data["content"]) == 1
    assert data["content"][0]["type"] == "text"
    assert data["content"][0]["text"] == "Hello from Claude!"
    assert data["stop_reason"] == "end_turn"
    assert data["usage"]["input_tokens"] == 10
    assert data["usage"]["output_tokens"] == 5


def test_to_anthropic_format_with_override_text(llm_client):
    """override_text replaces the LLM text in Anthropic response."""
    client, *_ = llm_client
    mock_resp = _make_mock_response("Original")
    output = client.to_anthropic_format(mock_resp, "claude-sonnet-4-6",
                                         override_text="[Response blocked by content policy]")
    data = json.loads(output)
    assert data["content"][0]["text"] == "[Response blocked by content policy]"


def test_to_vertex_format_structure(llm_client):
    """Output must be a valid Vertex AI generateContent response."""
    client, *_ = llm_client
    mock_resp = _make_mock_response("The sky is blue due to Rayleigh scattering.")
    output = client.to_vertex_format(mock_resp, "gemini-2.5-pro")
    data = json.loads(output)

    assert "candidates" in data
    assert len(data["candidates"]) == 1
    candidate = data["candidates"][0]
    assert candidate["content"]["role"] == "model"
    assert len(candidate["content"]["parts"]) == 1
    assert "Rayleigh" in candidate["content"]["parts"][0]["text"]
    assert candidate["finishReason"] == "STOP"

    usage = data["usageMetadata"]
    assert usage["promptTokenCount"] == 10
    assert usage["candidatesTokenCount"] == 5
    assert usage["totalTokenCount"] == 15


def test_to_vertex_format_with_override_text(llm_client):
    """override_text replaces the LLM text in Vertex response."""
    client, *_ = llm_client
    mock_resp = _make_mock_response("Original")
    output = client.to_vertex_format(mock_resp, "gemini-2.5-pro",
                                      override_text="[Blocked]")
    data = json.loads(output)
    assert data["candidates"][0]["content"]["parts"][0]["text"] == "[Blocked]"


# ---------------------------------------------------------------------------
# Request format parsers
# ---------------------------------------------------------------------------

def test_parse_anthropic_request_basic():
    from llm_client import parse_anthropic_request
    body = {
        "model": "claude-sonnet-4-6",
        "messages": [{"role": "user", "content": "Hello"}],
        "max_tokens": 512,
    }
    messages, model, max_tokens = parse_anthropic_request(body)
    assert model == "claude-sonnet-4-6"
    assert max_tokens == 512
    user_msgs = [m for m in messages if m["role"] == "user"]
    assert any("Hello" in m["content"] for m in user_msgs)


def test_parse_anthropic_request_with_system():
    from llm_client import parse_anthropic_request
    body = {
        "model": "claude-sonnet-4-6",
        "system": "You are a coding assistant.",
        "messages": [{"role": "user", "content": "Write hello world"}],
        "max_tokens": 1024,
    }
    messages, model, max_tokens = parse_anthropic_request(body)
    system_msgs = [m for m in messages if m["role"] == "system"]
    assert len(system_msgs) == 1
    assert "coding assistant" in system_msgs[0]["content"]


def test_parse_anthropic_request_content_blocks():
    """Content can be a list of typed blocks, not just a string."""
    from llm_client import parse_anthropic_request
    body = {
        "model": "claude-sonnet-4-6",
        "messages": [
            {"role": "user", "content": [
                {"type": "text", "text": "Part one "},
                {"type": "text", "text": "part two"},
            ]},
        ],
        "max_tokens": 256,
    }
    messages, _, _ = parse_anthropic_request(body)
    user_msgs = [m for m in messages if m["role"] == "user"]
    assert "Part one part two" in user_msgs[0]["content"]


def test_parse_anthropic_request_assistant_role():
    """Anthropic assistant role maps to OpenAI assistant role."""
    from llm_client import parse_anthropic_request
    body = {
        "messages": [
            {"role": "user", "content": "Hi"},
            {"role": "assistant", "content": "Hello"},
            {"role": "user", "content": "Thanks"},
        ],
        "max_tokens": 256,
    }
    messages, _, _ = parse_anthropic_request(body)
    roles = [m["role"] for m in messages]
    assert "assistant" in roles


def test_parse_vertex_request_basic():
    from llm_client import parse_vertex_request
    body = {
        "contents": [
            {"role": "user", "parts": [{"text": "Why is the sky blue?"}]}
        ],
        "generationConfig": {"maxOutputTokens": 1024},
    }
    messages, model, max_tokens = parse_vertex_request(body, "gemini-2.5-pro")
    assert model == "gemini-2.5-pro"
    assert max_tokens == 1024
    user_msgs = [m for m in messages if m["role"] == "user"]
    assert any("sky" in m["content"] for m in user_msgs)


def test_parse_vertex_request_with_system_instruction():
    from llm_client import parse_vertex_request
    body = {
        "contents": [
            {"role": "user", "parts": [{"text": "Hello"}]}
        ],
        "systemInstruction": {
            "parts": [{"text": "You are a concise assistant."}]
        },
    }
    messages, _, _ = parse_vertex_request(body, "gemini-2.5-flash")
    system_msgs = [m for m in messages if m["role"] == "system"]
    assert len(system_msgs) == 1
    assert "concise" in system_msgs[0]["content"]


def test_parse_vertex_request_model_role():
    """Vertex 'model' role maps to OpenAI 'assistant' role."""
    from llm_client import parse_vertex_request
    body = {
        "contents": [
            {"role": "user", "parts": [{"text": "Hi"}]},
            {"role": "model", "parts": [{"text": "Hello"}]},
            {"role": "user", "parts": [{"text": "Thanks"}]},
        ],
    }
    messages, _, _ = parse_vertex_request(body, "gemini-2.5-pro")
    roles = [m["role"] for m in messages]
    assert "assistant" in roles
    assert "model" not in roles


# ---------------------------------------------------------------------------
# Quota error detection
# ---------------------------------------------------------------------------

def test_is_quota_error_resource_exhausted():
    from llm_client import is_quota_error
    assert is_quota_error(Exception("RESOURCE_EXHAUSTED: Quota exceeded"))


def test_is_quota_error_429_in_message():
    from llm_client import is_quota_error
    assert is_quota_error(Exception("HTTP 429: Too Many Requests"))


def test_is_quota_error_quota_keyword():
    from llm_client import is_quota_error
    assert is_quota_error(Exception("Quota limit reached for this model"))


def test_is_quota_error_rate_limit():
    from llm_client import is_quota_error
    assert is_quota_error(Exception("Rate limit exceeded. Please slow down."))


def test_is_quota_error_too_many_requests():
    from llm_client import is_quota_error
    assert is_quota_error(Exception("Too many requests. Please retry later."))


def test_is_quota_error_false_for_auth_error():
    from llm_client import is_quota_error
    assert not is_quota_error(Exception("PERMISSION_DENIED: caller lacks permission"))


def test_is_quota_error_false_for_bad_request():
    from llm_client import is_quota_error
    assert not is_quota_error(Exception("INVALID_ARGUMENT: model not found"))


def test_is_quota_error_case_insensitive():
    from llm_client import is_quota_error
    assert is_quota_error(Exception("Resource Exhausted - try again"))


def test_is_pt_quota_error_provisioned_throughput():
    from llm_client import is_pt_quota_error
    assert is_pt_quota_error(
        Exception("Too many requests. Exceeded the Provisioned Throughput.")
    )


def test_is_pt_quota_error_exceeded_the_provisioned():
    from llm_client import is_pt_quota_error
    assert is_pt_quota_error(Exception("Exceeded the Provisioned capacity"))


def test_is_pt_quota_error_false_for_shared_quota():
    from llm_client import is_pt_quota_error
    # Shared quota 429 — not a PT error
    assert not is_pt_quota_error(Exception("Resource exhausted, please try again later"))


def test_is_pt_quota_error_false_for_rate_limit():
    from llm_client import is_pt_quota_error
    assert not is_pt_quota_error(Exception("Rate limit exceeded"))


def test_is_pt_quota_error_false_for_auth_error():
    from llm_client import is_pt_quota_error
    assert not is_pt_quota_error(Exception("PERMISSION_DENIED: invalid credentials"))


def test_is_pt_quota_error_case_insensitive():
    from llm_client import is_pt_quota_error
    assert is_pt_quota_error(Exception("exceeded the PROVISIONED THROUGHPUT limit"))
