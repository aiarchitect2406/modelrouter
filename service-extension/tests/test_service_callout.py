"""Unit tests for service_callout.py — full request cycle and all error cases."""

import json
from unittest.mock import MagicMock, patch

import pytest


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_headers(kv: dict):
    """Build a mock ext_proc HeadersResponse with the given header key-values."""
    mock_headers = MagicMock()
    header_list = []
    for k, v in kv.items():
        h = MagicMock()
        h.key = k
        h.value = v
        header_list.append(h)
    mock_headers.headers.headers = header_list
    return mock_headers


def _make_body(messages: list, model: str = None, max_tokens: int = None):
    payload = {"messages": messages}
    if model:
        payload["model"] = model
    if max_tokens:
        payload["max_tokens"] = max_tokens
    mock_body = MagicMock()
    mock_body.body = json.dumps(payload).encode()
    return mock_body


def _make_anthropic_body(messages: list, model: str = "claude-sonnet-4-6",
                          system: str = None, max_tokens: int = 1024):
    payload = {"model": model, "messages": messages, "max_tokens": max_tokens}
    if system:
        payload["system"] = system
    mock_body = MagicMock()
    mock_body.body = json.dumps(payload).encode()
    return mock_body


def _make_vertex_body(contents: list, max_output_tokens: int = 2048):
    payload = {
        "contents": contents,
        "generationConfig": {"maxOutputTokens": max_output_tokens},
    }
    mock_body = MagicMock()
    mock_body.body = json.dumps(payload).encode()
    return mock_body


def _make_identity_data(
    tenant="acme-corp",
    enabled=True,
    allowed_models=None,
    rpm=100,
    tpm=500000,
    labels=None,
):
    return {
        "identity": "alice@acme-corp.com",
        "tenant_id": tenant,
        "enabled": enabled,
        "allowed_models": allowed_models or ["gemini-2.5-pro", "gemini-2.5-flash",
                                              "claude-sonnet-4-6"],
        "rate_limit_rpm": rpm,
        "rate_limit_tpm": tpm,
        "custom_labels": labels or {"env": "prod", "cost_center": "CC-001"},
    }


def _make_llm_response(text="Hello!"):
    resp = MagicMock()
    resp.text = text
    resp.usage_metadata.prompt_token_count = 10
    resp.usage_metadata.candidates_token_count = 5
    resp.usage_metadata.total_token_count = 15
    return resp


# ---------------------------------------------------------------------------
# Callout setup
# ---------------------------------------------------------------------------

@pytest.fixture
def callout():
    """Build an AIGatewayCallout with all dependencies mocked."""
    with patch("service_callout.IdentityRegistry"), \
         patch("service_callout.RateLimiter"), \
         patch("service_callout.Classifier"), \
         patch("service_callout.LLMClient"), \
         patch("service_callout.ChargebackLogger"), \
         patch("service_callout.ModelArmorGuard"), \
         patch("service_callout.CalloutServer.__init__", return_value=None):
        from service_callout import AIGatewayCallout
        # Reset singletons
        AIGatewayCallout._registry = None

        co = AIGatewayCallout.__new__(AIGatewayCallout)
        co._identity_data = None
        co._request_format = "openai"
        co._path_model = None
        co._registry = MagicMock()
        co._limiter = MagicMock()
        co._classifier = MagicMock()
        co._llm = MagicMock()
        co._chargeback = MagicMock()
        co._armor = None  # disabled by default
        return co


# ---------------------------------------------------------------------------
# on_request_headers — IAP auth
# ---------------------------------------------------------------------------

def test_missing_iap_jwt_returns_401(callout):
    headers = _make_headers({":path": "/v1/chat/completions"})
    with patch("service_callout.verify_iap_jwt"):
        resp = callout.on_request_headers(headers, MagicMock())
    body = resp.immediate_response.body.decode()
    assert "IAP" in body or "Unauthenticated" in body


def test_invalid_iap_jwt_returns_403(callout):
    headers = _make_headers({
        ":path": "/v1/chat/completions",
        "x-goog-iap-jwt-assertion": "bad.token",
    })
    with patch("service_callout.verify_iap_jwt", return_value=None):
        resp = callout.on_request_headers(headers, MagicMock())
    body = resp.immediate_response.body.decode()
    assert "Invalid" in body


def test_unprovisioned_identity_returns_403(callout):
    headers = _make_headers({
        ":path": "/v1/chat/completions",
        "x-goog-iap-jwt-assertion": "valid.jwt",
    })
    callout._registry.lookup.return_value = None
    with patch("service_callout.verify_iap_jwt", return_value="alice@acme-corp.com"):
        resp = callout.on_request_headers(headers, MagicMock())
    body = resp.immediate_response.body.decode()
    assert "not registered" in body


def test_disabled_identity_returns_403(callout):
    headers = _make_headers({
        ":path": "/v1/chat/completions",
        "x-goog-iap-jwt-assertion": "valid.jwt",
    })
    callout._registry.lookup.return_value = _make_identity_data(enabled=False)
    with patch("service_callout.verify_iap_jwt", return_value="alice@acme-corp.com"):
        resp = callout.on_request_headers(headers, MagicMock())
    body = resp.immediate_response.body.decode()
    assert "disabled" in body


def test_valid_identity_injects_tenant_headers(callout):
    headers = _make_headers({
        ":path": "/v1/chat/completions",
        "x-goog-iap-jwt-assertion": "valid.jwt",
    })
    callout._registry.lookup.return_value = _make_identity_data()
    with patch("service_callout.verify_iap_jwt", return_value="alice@acme-corp.com"), \
         patch("service_callout.add_header_mutation") as mock_add:
        mock_add.return_value = MagicMock()
        callout.on_request_headers(headers, MagicMock())
        mock_add.assert_called_once()
        added = mock_add.call_args.kwargs.get("add") or mock_add.call_args.args[0]
        header_keys = [h[0] for h in added]
        assert "x-ai-gateway-tenant-id" in header_keys
        assert "x-ai-gateway-identity" in header_keys


# ---------------------------------------------------------------------------
# Format detection
# ---------------------------------------------------------------------------

def test_openai_format_detected(callout):
    headers = _make_headers({
        ":path": "/v1/chat/completions",
        "x-goog-iap-jwt-assertion": "valid.jwt",
    })
    callout._registry.lookup.return_value = _make_identity_data()
    with patch("service_callout.verify_iap_jwt", return_value="alice@acme-corp.com"), \
         patch("service_callout.add_header_mutation", return_value=MagicMock()):
        callout.on_request_headers(headers, MagicMock())
    assert callout._request_format == "openai"


def test_anthropic_format_detected(callout):
    headers = _make_headers({
        ":path": "/v1/messages",
        "x-goog-iap-jwt-assertion": "valid.jwt",
    })
    callout._registry.lookup.return_value = _make_identity_data()
    with patch("service_callout.verify_iap_jwt", return_value="alice@acme-corp.com"), \
         patch("service_callout.add_header_mutation", return_value=MagicMock()):
        callout.on_request_headers(headers, MagicMock())
    assert callout._request_format == "anthropic"


def test_vertex_format_detected(callout):
    path = "/v1/projects/my-proj/locations/us-central1/publishers/google/models/gemini-2.5-pro:generateContent"
    headers = _make_headers({
        ":path": path,
        "x-goog-iap-jwt-assertion": "valid.jwt",
    })
    callout._registry.lookup.return_value = _make_identity_data()
    with patch("service_callout.verify_iap_jwt", return_value="alice@acme-corp.com"), \
         patch("service_callout.add_header_mutation", return_value=MagicMock()):
        callout.on_request_headers(headers, MagicMock())
    assert callout._request_format == "vertex"
    assert callout._path_model == "gemini-2.5-pro"


# ---------------------------------------------------------------------------
# on_request_body — OpenAI format
# ---------------------------------------------------------------------------

def test_model_not_in_allowed_list_returns_403(callout):
    callout._identity_data = _make_identity_data(
        allowed_models=["gemini-2.5-flash"]
    )
    body = _make_body(
        messages=[{"role": "user", "content": "Hello"}],
        model="claude-opus-4-6",
    )
    resp = callout.on_request_body(body, MagicMock())
    body_str = resp.immediate_response.body.decode()
    assert "not in your allowed" in body_str


def test_rate_limit_exceeded_returns_429(callout):
    callout._identity_data = _make_identity_data()
    callout._limiter.check.return_value = False
    body = _make_body([{"role": "user", "content": "Hello"}])
    resp = callout.on_request_body(body, MagicMock())
    body_str = resp.immediate_response.body.decode()
    assert "Rate limit" in body_str


def test_model_armor_blocks_prompt(callout):
    callout._identity_data = _make_identity_data()
    callout._limiter.check.return_value = True
    callout._armor = MagicMock()
    callout._armor.check_prompt.return_value = (False, "Dangerous content")
    body = _make_body([{"role": "user", "content": "Harmful prompt"}])
    resp = callout.on_request_body(body, MagicMock())
    body_str = resp.immediate_response.body.decode()
    assert "content policy" in body_str


def test_successful_openai_request(callout):
    callout._identity_data = _make_identity_data()
    callout._limiter.check.return_value = True
    callout._classifier.classify.return_value = ("CODE", "gemini-2.5-pro")
    callout._llm.call.return_value = _make_llm_response("def hello(): pass")
    callout._llm.to_openai_format.return_value = json.dumps({
        "id": "chatcmpl-abc", "object": "chat.completion",
        "model": "gemini-2.5-pro",
        "choices": [{"index": 0, "message": {"role": "assistant",
                                               "content": "def hello(): pass"},
                     "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
    }).encode()

    body = _make_body([{"role": "user", "content": "Write hello world"}])
    resp = callout.on_request_body(body, MagicMock())
    assert b"chat.completion" in resp.immediate_response.body
    callout._llm.to_openai_format.assert_called_once()


def test_explicit_model_override_skips_classifier(callout):
    callout._identity_data = _make_identity_data()
    callout._limiter.check.return_value = True
    callout._llm.call.return_value = _make_llm_response("ok")
    callout._llm.to_openai_format.return_value = b'{"choices":[]}'

    body = _make_body(
        [{"role": "user", "content": "Hello"}],
        model="gemini-2.5-flash",
    )
    callout.on_request_body(body, MagicMock())
    callout._classifier.classify.assert_not_called()


def test_model_armor_sanitizes_response(callout):
    """Blocked LLM response should return placeholder text, not raise."""
    callout._identity_data = _make_identity_data()
    callout._limiter.check.return_value = True
    callout._classifier.classify.return_value = ("GENERAL", "gemini-2.5-flash")
    callout._llm.call.return_value = _make_llm_response("Harmful LLM output")
    callout._armor = MagicMock()
    callout._armor.check_prompt.return_value = (True, "")
    callout._armor.check_response.return_value = (False, "Blocked")
    callout._llm.to_openai_format.return_value = b'{"choices":[{"message":{"content":"[Blocked]"}}]}'

    body = _make_body([{"role": "user", "content": "A question"}])
    callout.on_request_body(body, MagicMock())
    call_kwargs = callout._llm.to_openai_format.call_args
    override = call_kwargs.kwargs.get("override_text")
    assert override == "[Response blocked by content policy]"


def test_chargeback_logged_with_custom_labels(callout):
    callout._identity_data = _make_identity_data(
        labels={"env": "prod", "cost_center": "CC-001", "team": "search"}
    )
    callout._limiter.check.return_value = True
    callout._classifier.classify.return_value = ("CODE", "gemini-2.5-pro")
    callout._llm.call.return_value = _make_llm_response("result")
    callout._llm.to_openai_format.return_value = b'{"choices":[]}'

    body = _make_body([{"role": "user", "content": "Write code"}])
    callout.on_request_body(body, MagicMock())

    callout._chargeback.log.assert_called_once()
    log_call = callout._chargeback.log.call_args
    labels = log_call.kwargs.get("custom_labels")
    assert labels.get("cost_center") == "CC-001"


def test_invalid_json_body_returns_400(callout):
    callout._identity_data = _make_identity_data()
    body = MagicMock()
    body.body = b"not valid json"
    resp = callout.on_request_body(body, MagicMock())
    body_str = resp.immediate_response.body.decode()
    assert "Invalid JSON" in body_str


# ---------------------------------------------------------------------------
# on_request_body — Anthropic format
# ---------------------------------------------------------------------------

def test_anthropic_format_response_shape(callout):
    """POST /v1/messages returns Anthropic Messages API response."""
    callout._identity_data = _make_identity_data()
    callout._request_format = "anthropic"
    callout._path_model = None
    callout._limiter.check.return_value = True
    callout._llm.call.return_value = _make_llm_response("Hello from Claude")
    callout._llm.to_anthropic_format.return_value = json.dumps({
        "id": "msg_abc123",
        "type": "message",
        "role": "assistant",
        "model": "claude-sonnet-4-6",
        "content": [{"type": "text", "text": "Hello from Claude"}],
        "stop_reason": "end_turn",
        "usage": {"input_tokens": 10, "output_tokens": 5},
    }).encode()

    body = _make_anthropic_body(
        messages=[{"role": "user", "content": "Say hello"}],
        model="claude-sonnet-4-6",
    )
    resp = callout.on_request_body(body, MagicMock())
    assert b'"type": "message"' in resp.immediate_response.body or \
           b"message" in resp.immediate_response.body
    callout._llm.to_anthropic_format.assert_called_once()
    # OpenAI format should NOT be called
    callout._llm.to_openai_format.assert_not_called()


def test_anthropic_system_prompt_parsed(callout):
    """system field in Anthropic request is passed as system message."""
    callout._identity_data = _make_identity_data()
    callout._request_format = "anthropic"
    callout._limiter.check.return_value = True
    callout._llm.call.return_value = _make_llm_response("ok")
    callout._llm.to_anthropic_format.return_value = b'{"type":"message"}'

    body = _make_anthropic_body(
        messages=[{"role": "user", "content": "Hello"}],
        system="You are a coding assistant.",
    )
    callout.on_request_body(body, MagicMock())
    call_args = callout._llm.call.call_args
    messages_passed = call_args.args[1] if call_args.args else call_args.kwargs.get("openai_messages")
    system_msgs = [m for m in messages_passed if m.get("role") == "system"]
    assert any("coding assistant" in m.get("content", "") for m in system_msgs)


# ---------------------------------------------------------------------------
# on_request_body — Vertex AI format
# ---------------------------------------------------------------------------

def test_vertex_format_response_shape(callout):
    """Vertex AI :generateContent path returns Vertex-native response."""
    callout._identity_data = _make_identity_data()
    callout._request_format = "vertex"
    callout._path_model = "gemini-2.5-pro"
    callout._limiter.check.return_value = True
    callout._llm.call.return_value = _make_llm_response("The sky is blue.")
    callout._llm.to_vertex_format.return_value = json.dumps({
        "candidates": [{"content": {"role": "model",
                                    "parts": [{"text": "The sky is blue."}]},
                        "finishReason": "STOP"}],
        "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5,
                          "totalTokenCount": 15},
    }).encode()

    body = _make_vertex_body(
        contents=[{"role": "user", "parts": [{"text": "Why is the sky blue?"}]}]
    )
    resp = callout.on_request_body(body, MagicMock())
    assert b"candidates" in resp.immediate_response.body
    callout._llm.to_vertex_format.assert_called_once()
    callout._llm.to_openai_format.assert_not_called()


def test_vertex_model_from_path_used(callout):
    """Model name from URL path is used when no model in body."""
    callout._identity_data = _make_identity_data()
    callout._request_format = "vertex"
    callout._path_model = "gemini-2.5-pro"
    callout._limiter.check.return_value = True
    callout._llm.call.return_value = _make_llm_response("ok")
    callout._llm.to_vertex_format.return_value = b'{"candidates":[]}'

    body = _make_vertex_body(
        contents=[{"role": "user", "parts": [{"text": "Hello"}]}]
    )
    callout.on_request_body(body, MagicMock())
    call_args = callout._llm.call.call_args
    model_used = call_args.args[0] if call_args.args else call_args.kwargs.get("model_id")
    assert model_used == "gemini-2.5-pro"
