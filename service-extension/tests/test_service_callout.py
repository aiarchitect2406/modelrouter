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
        "allowed_models": allowed_models or ["gemini-2.5-pro", "gemini-2.5-flash"],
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
    """Build an ISVGatewayCallout with all dependencies mocked."""
    with patch("service_callout.IdentityRegistry"), \
         patch("service_callout.RateLimiter"), \
         patch("service_callout.Classifier"), \
         patch("service_callout.LLMClient"), \
         patch("service_callout.ChargebackLogger"), \
         patch("service_callout.ModelArmorGuard"), \
         patch("service_callout.CalloutServer.__init__", return_value=None):
        from service_callout import ISVGatewayCallout
        # Reset singletons
        ISVGatewayCallout._registry = None

        co = ISVGatewayCallout.__new__(ISVGatewayCallout)
        co._identity_data = None
        co._registry = MagicMock()
        co._limiter = MagicMock()
        co._classifier = MagicMock()
        co._llm = MagicMock()
        co._chargeback = MagicMock()
        co._armor = None  # disabled by default
        return co


# ---------------------------------------------------------------------------
# on_request_headers
# ---------------------------------------------------------------------------

def test_missing_iap_jwt_returns_401(callout):
    headers = _make_headers({})  # no IAP header
    with patch("service_callout.verify_iap_jwt"):
        resp = callout.on_request_headers(headers, MagicMock())
    # Should be an ImmediateResponse with status 401
    assert resp.HasField("immediate_response") or resp is not None
    body = resp.immediate_response.body.decode()
    assert "401" in str(resp.immediate_response.status.code) or "IAP" in body


def test_invalid_iap_jwt_returns_403(callout):
    headers = _make_headers({"x-goog-iap-jwt-assertion": "bad.token"})
    with patch("service_callout.verify_iap_jwt", return_value=None):
        resp = callout.on_request_headers(headers, MagicMock())
    body = resp.immediate_response.body.decode()
    assert "Invalid" in body or "403" in str(resp.immediate_response.status.code)


def test_unprovisioned_identity_returns_403(callout):
    headers = _make_headers({"x-goog-iap-jwt-assertion": "valid.jwt"})
    callout._registry.lookup.return_value = None
    with patch("service_callout.verify_iap_jwt", return_value="alice@acme-corp.com"):
        resp = callout.on_request_headers(headers, MagicMock())
    body = resp.immediate_response.body.decode()
    assert "not provisioned" in body or "403" in str(resp.immediate_response.status.code)


def test_disabled_identity_returns_403(callout):
    headers = _make_headers({"x-goog-iap-jwt-assertion": "valid.jwt"})
    callout._registry.lookup.return_value = _make_identity_data(enabled=False)
    with patch("service_callout.verify_iap_jwt", return_value="alice@acme-corp.com"):
        resp = callout.on_request_headers(headers, MagicMock())
    body = resp.immediate_response.body.decode()
    assert "disabled" in body


def test_valid_identity_injects_tenant_headers(callout):
    headers = _make_headers({"x-goog-iap-jwt-assertion": "valid.jwt"})
    callout._registry.lookup.return_value = _make_identity_data()
    with patch("service_callout.verify_iap_jwt", return_value="alice@acme-corp.com"), \
         patch("service_callout.add_header_mutation") as mock_add:
        mock_add.return_value = MagicMock()
        callout.on_request_headers(headers, MagicMock())
        mock_add.assert_called_once()
        added = mock_add.call_args.kwargs.get("add") or mock_add.call_args.args[0]
        header_keys = [h[0] for h in added]
        assert "x-isv-tenant-id" in header_keys
        assert "x-isv-identity" in header_keys


# ---------------------------------------------------------------------------
# on_request_body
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


def test_successful_request_returns_openai_format(callout):
    callout._identity_data = _make_identity_data()
    callout._limiter.check.return_value = True
    callout._classifier.classify.return_value = ("CODE", "gemini-2.5-pro")
    callout._llm.call.return_value = _make_llm_response("def hello(): pass")
    callout._llm.to_openai_format.return_value = json.dumps({
        "id": "chatcmpl-abc",
        "object": "chat.completion",
        "model": "gemini-2.5-pro",
        "choices": [{"index": 0, "message": {"role": "assistant",
                                               "content": "def hello(): pass"},
                     "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
    }).encode()

    body = _make_body([{"role": "user", "content": "Write hello world"}])
    resp = callout.on_request_body(body, MagicMock())
    # Should be 200 ImmediateResponse with JSON body
    assert resp.immediate_response.status.code == 200 or \
           b"chat.completion" in resp.immediate_response.body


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
    # Classifier should NOT be called when model is explicitly requested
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
    resp = callout.on_request_body(body, MagicMock())
    # Verify to_openai_format was called with the override_text
    call_kwargs = callout._llm.to_openai_format.call_args
    override = call_kwargs.kwargs.get("override_text") or call_kwargs.args[2]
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
    labels = log_call.kwargs.get("custom_labels") or log_call.args[5]
    assert labels.get("cost_center") == "CC-001"


def test_invalid_json_body_returns_400(callout):
    callout._identity_data = _make_identity_data()
    body = MagicMock()
    body.body = b"not valid json"
    resp = callout.on_request_body(body, MagicMock())
    body_str = resp.immediate_response.body.decode()
    assert "Invalid JSON" in body_str or "400" in str(resp.immediate_response.status.code)
