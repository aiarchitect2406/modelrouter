"""Unit tests for llm_client.py — multi-provider LLM calls and response formatters."""

import json
from unittest.mock import MagicMock, patch

import pytest


SAMPLE_CATALOG = {
    "gemini-3.6-flash": {"publisher": "google", "vertex_model": "gemini-3.6-flash", "location": "global",
                        "description": "Fast multimodal"},
    "gemini-3.5-flash-lite": {"publisher": "google", "vertex_model": "gemini-3.5-flash-lite", "location": "global",
                             "description": "Ultra fast"},
    "claude-sonnet-5": {"publisher": "anthropic", "vertex_model": "claude-sonnet-5", "location": "global",
                        "description": "Balanced"},
    "claude-opus-5": {"publisher": "anthropic", "vertex_model": "claude-opus-5", "location": "global",
                      "description": "Reasoning"},
    "grok-4.20-reasoning": {"publisher": "xai", "vertex_model": "grok-4.20-reasoning", "location": "global",
                            "description": "xAI reasoning model"},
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
        client._global_anthropic_client = mock_anthropic
        client._catalog = SAMPLE_CATALOG
        return client, mock_client, mock_anthropic


# ---------------------------------------------------------------------------
# LLM call routing
# ---------------------------------------------------------------------------

def test_google_model_call(llm_client):
    """Google publisher uses Gemini Content format."""
    client, mock_genai, _ = llm_client
    mock_genai.models.generate_content.return_value = _make_mock_response()

    resp = client.call("gemini-3.6-flash", SAMPLE_MESSAGES, max_tokens=512)

    mock_genai.models.generate_content.assert_called_once()
    call_kwargs = mock_genai.models.generate_content.call_args
    assert call_kwargs.kwargs["model"] == "gemini-3.6-flash"

def test_call_stream(llm_client):
    """call_stream calls generate_content_stream."""
    client, mock_genai, _ = llm_client
    mock_genai.models.generate_content_stream.return_value = iter([_make_mock_response("Chunk")])

    resp = client.call_stream("gemini-3.6-flash", SAMPLE_MESSAGES, max_tokens=512)

    mock_genai.models.generate_content_stream.assert_called_once()
    call_kwargs = mock_genai.models.generate_content_stream.call_args
    assert call_kwargs.kwargs["model"] == "gemini-3.6-flash"


def test_anthropic_model_call(llm_client):
    """Anthropic publisher uses AnthropicVertex messages.create, not genai."""
    client, mock_genai, mock_anthropic = llm_client
    mock_anthropic.messages.create.return_value = _make_mock_response()

    client.call("claude-sonnet-5", SAMPLE_MESSAGES)

    # Anthropic calls go through _anthropic_client, not genai
    mock_anthropic.messages.create.assert_called_once()
    call_kwargs = mock_anthropic.messages.create.call_args
    assert call_kwargs.kwargs["model"] == "claude-sonnet-5"
    # genai should NOT have been called for an anthropic model
    mock_genai.models.generate_content.assert_not_called()


def test_xai_model_call(llm_client):
    """xAI Grok goes through the GenAI SDK: Gemini contents shape, and a full
    publisher path (a bare name resolves against publishers/google and 404s)."""
    client, mock_genai, _ = llm_client
    client._global_client = mock_genai
    mock_genai.models.generate_content.return_value = _make_mock_response()

    client.call("grok-4.20-reasoning", SAMPLE_MESSAGES)

    call_kwargs = mock_genai.models.generate_content.call_args
    assert call_kwargs.kwargs["model"] == "publishers/xai/models/grok-4.20-reasoning"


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
    client.call("gemini-3.6-flash", messages)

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
    output = client.to_openai_format(mock_resp, "claude-sonnet-5")
    data = json.loads(output)

    assert data["object"] == "chat.completion"
    assert data["model"] == "claude-sonnet-5"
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
    
    output = client.to_openai_chunk(mock_chunk, "claude-sonnet-5")
    
    assert output.startswith(b"data: ")
    json_str = output[6:].decode().strip()
    data = json.loads(json_str)
    
    assert data["object"] == "chat.completion.chunk"
    assert data["model"] == "claude-sonnet-5"
    assert len(data["choices"]) == 1
    assert data["choices"][0]["delta"]["content"] == "Chunk content"
    assert data["choices"][0]["finish_reason"] == "stop"

def test_to_openai_format_with_override_text(llm_client):
    """override_text replaces the LLM response text."""
    client, *_ = llm_client
    mock_resp = _make_mock_response("Original text")
    output = client.to_openai_format(mock_resp, "gemini-3.6-flash",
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
    output = client.to_vertex_format(mock_resp, "claude-sonnet-5")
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
    output = client.to_vertex_format(mock_resp, "claude-sonnet-5",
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
    messages, model, max_tokens = parse_vertex_request(body, "claude-sonnet-5")
    assert model == "claude-sonnet-5"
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
    messages, _, _ = parse_vertex_request(body, "gemini-3.6-flash")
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
    messages, _, _ = parse_vertex_request(body, "claude-sonnet-5")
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


# ---------------------------------------------------------------------------
# Vertex MaaS (xAI / Llama / Mistral) contents shape
# ---------------------------------------------------------------------------

def test_maas_model_converts_to_gemini_contents(llm_client):
    """MaaS publishers go through the GenAI SDK, which only accepts the Gemini
    contents/parts shape. Passing raw OpenAI message dicts fails Pydantic
    validation on _GenerateContentParameters at request time."""
    client, mock_client, _ = llm_client
    client._global_client = mock_client

    client.call("grok-4.20-reasoning", SAMPLE_MESSAGES)

    contents = mock_client.models.generate_content.call_args.kwargs["contents"]
    # Not the raw OpenAI dicts.
    assert contents != SAMPLE_MESSAGES
    assert all(not isinstance(c, dict) or "content" not in c for c in contents)
    # Gemini shape: role + parts, with the system message hoisted out.
    assert [c.role for c in contents] == ["user"]
    assert contents[0].parts[0].text == "Hello, world!"

    config = mock_client.models.generate_content.call_args.kwargs["config"]
    assert config.system_instruction == "You are a helpful assistant."


def test_maas_stream_converts_to_gemini_contents(llm_client):
    """call_stream must use the same conversion as call()."""
    client, mock_client, _ = llm_client
    client._global_client = mock_client

    client.call_stream("grok-4.20-reasoning", SAMPLE_MESSAGES)

    contents = mock_client.models.generate_content_stream.call_args.kwargs["contents"]
    assert contents != SAMPLE_MESSAGES
    assert [c.role for c in contents] == ["user"]


def test_maas_model_gets_publisher_prefix(llm_client):
    """A bare MaaS model name resolves against publishers/google in the GenAI
    SDK and 404s — it must carry its own publisher prefix."""
    client, mock_client, _ = llm_client
    client._global_client = mock_client

    client.call("grok-4.20-reasoning", SAMPLE_MESSAGES)

    model = mock_client.models.generate_content.call_args.kwargs["model"]
    assert model == "publishers/xai/models/grok-4.20-reasoning"


def test_maas_model_path_respects_explicit_full_path():
    """A catalog entry that already spells out a full path is left alone."""
    from llm_client import _maas_model_path
    cfg = {"vertex_model": "publishers/meta/models/llama-4@001"}
    assert _maas_model_path(cfg, "meta") == "publishers/meta/models/llama-4@001"


def test_google_model_keeps_bare_name(llm_client):
    """Google models must NOT be prefixed — the SDK expects the bare name."""
    client, mock_client, _ = llm_client
    client._global_client = mock_client
    client.call("gemini-3.6-flash", SAMPLE_MESSAGES)
    assert mock_client.models.generate_content.call_args.kwargs["model"] == "gemini-3.6-flash"


# ---------------------------------------------------------------------------
# Anthropic content blocks and finish reasons
# ---------------------------------------------------------------------------

class _Block:
    """A single Anthropic content block (thinking / text)."""

    def __init__(self, type_, text=None, thinking=None):
        self.type = type_
        if text is not None:
            self.text = text
        if thinking is not None:
            self.thinking = thinking


class _AnthropicResponse:
    """Minimal stand-in for an Anthropic Message — plain object, not a MagicMock,
    so a missing attribute really is missing."""

    def __init__(self, content, stop_reason="end_turn", in_tok=10, out_tok=5):
        self.content = content
        self.stop_reason = stop_reason
        self.usage = MagicMock(input_tokens=in_tok, output_tokens=out_tok)


def test_get_response_text_skips_leading_thinking_block(llm_client):
    """Reasoning models emit thinking first — the answer is not content[0]."""
    client, *_ = llm_client
    resp = _AnthropicResponse([
        _Block("thinking", thinking="Let me work through the payload..."),
        _Block("text", text="The command downloads and runs a remote script."),
    ])
    assert client.get_response_text(resp) == (
        "The command downloads and runs a remote script.")


def test_get_response_text_concatenates_all_text_blocks(llm_client):
    client, *_ = llm_client
    resp = _AnthropicResponse([
        _Block("thinking", thinking="..."),
        _Block("text", text="Part one. "),
        _Block("text", text="Part two."),
    ])
    assert client.get_response_text(resp) == "Part one. Part two."


def test_get_response_text_handles_blocks_without_type(llm_client):
    """Blocks lacking a `type` are treated as text (older SDKs / simple stubs)."""
    client, *_ = llm_client
    block = MagicMock(spec=["text"])
    block.text = "plain"
    resp = _AnthropicResponse([block])
    assert client.get_response_text(resp) == "plain"


def test_get_response_text_thinking_only_returns_empty(llm_client):
    """All budget spent on thinking → no answer text, and we must not crash."""
    client, *_ = llm_client
    resp = _AnthropicResponse([_Block("thinking", thinking="...")])
    assert client.get_response_text(resp) == ""


def test_openai_format_reports_length_when_truncated(llm_client):
    """A response cut off at max_tokens must not be reported as a clean stop."""
    client, *_ = llm_client
    resp = _AnthropicResponse([_Block("text", text="partial answer")],
                              stop_reason="max_tokens")
    data = json.loads(client.to_openai_format(resp, "claude-sonnet-5"))
    assert data["choices"][0]["finish_reason"] == "length"
    assert data["choices"][0]["message"]["content"] == "partial answer"


def test_openai_format_reports_stop_on_end_turn(llm_client):
    client, *_ = llm_client
    resp = _AnthropicResponse([_Block("text", text="done")], stop_reason="end_turn")
    data = json.loads(client.to_openai_format(resp, "claude-sonnet-5"))
    assert data["choices"][0]["finish_reason"] == "stop"


def test_anthropic_format_preserves_max_tokens_stop_reason(llm_client):
    client, *_ = llm_client
    resp = _AnthropicResponse([_Block("text", text="partial")], stop_reason="max_tokens")
    data = json.loads(client.to_anthropic_format(resp, "claude-sonnet-5"))
    assert data["stop_reason"] == "max_tokens"


def test_vertex_format_preserves_max_tokens_finish_reason(llm_client):
    client, *_ = llm_client
    resp = _AnthropicResponse([_Block("text", text="partial")], stop_reason="max_tokens")
    data = json.loads(client.to_vertex_format(resp, "claude-sonnet-5"))
    assert data["candidates"][0]["finishReason"] == "MAX_TOKENS"


def test_finish_reason_from_gemini_candidates(llm_client):
    """Gemini reports truncation on candidates[0].finish_reason, not stop_reason."""
    client, *_ = llm_client
    resp = MagicMock(spec=["text", "candidates", "usage_metadata"])
    resp.text = "partial"
    resp.candidates = [MagicMock(finish_reason="MAX_TOKENS")]
    assert client.get_finish_reason(resp) == "length"


def test_finish_reason_content_filter(llm_client):
    client, *_ = llm_client
    resp = MagicMock(spec=["text", "candidates"])
    resp.text = ""
    resp.candidates = [MagicMock(finish_reason="SAFETY")]
    assert client.get_finish_reason(resp) == "content_filter"


def test_default_max_tokens_leaves_room_for_thinking():
    """Reasoning models spend part of the budget before emitting any answer, so
    the default must be well above a couple of thousand tokens."""
    from llm_client import DEFAULT_MAX_TOKENS, parse_anthropic_request, parse_vertex_request
    assert DEFAULT_MAX_TOKENS >= 8192
    _, _, mt = parse_anthropic_request({"messages": [{"role": "user", "content": "hi"}]})
    assert mt == DEFAULT_MAX_TOKENS
    _, _, mt = parse_vertex_request({"contents": []}, "gemini-3.6-flash")
    assert mt == DEFAULT_MAX_TOKENS


def test_caller_supplied_max_tokens_still_wins():
    from llm_client import parse_anthropic_request
    _, _, mt = parse_anthropic_request(
        {"messages": [{"role": "user", "content": "hi"}], "max_tokens": 256})
    assert mt == 256
