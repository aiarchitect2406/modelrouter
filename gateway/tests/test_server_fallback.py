"""Unit tests for GatewayHandler._call_with_fallback.

Tests the fallback chain logic:
  - Primary model succeeds → no fallback
  - PT quota 429 → immediate fallback skip
  - Shared quota 429 → walk fallback chain
  - Non-quota error → fail fast, no fallback
  - Full chain exhausted → 429 with models_tried
  - Fallback chain ordering: primary → fallback_models → additional allowed
"""

import json
from unittest.mock import MagicMock, patch


def _make_handler(fallback_models=None, allowed_models=None):
    """Create a GatewayHandler-like mock object for testing _call_with_fallback."""
    handler = MagicMock()
    # Track calls to send_response_body
    handler.send_response_body = MagicMock()
    return handler


def _make_idd(primary_model, fallback_models=None, allowed_models=None):
    """Build an identity dict as the gateway would use it."""
    return {
        "tenant_id": "test-tenant",
        "allowed_models": allowed_models or [primary_model],
        "fallback_models": fallback_models or [],
    }


# ---------------------------------------------------------------------------
# Import helpers — patch globals before importing server
# ---------------------------------------------------------------------------

def _run_call_with_fallback(
    primary_model, messages, max_tokens, idd, prompt_text,
    llm_side_effects, cache_response=None
):
    """
    Invoke _call_with_fallback on a mock handler.

    llm_side_effects: list of return values or exceptions for _llm.call, in order.
    cache_response: if set, _cache.lookup returns this (cache hit).
    """
    import server as srv

    # Build mock LLM — side_effect list consumed per call
    mock_llm = MagicMock()
    mock_llm.call.side_effect = llm_side_effects
    mock_llm.get_response_text.return_value = "LLM response text"

    # Build mock cache
    mock_cache = MagicMock()
    mock_cache.lookup.return_value = cache_response
    mock_cache.store = MagicMock()

    handler = _make_handler()

    with patch.object(srv, "_llm", mock_llm), patch.object(srv, "_cache", mock_cache):
        result = srv.GatewayHandler._call_with_fallback(
            handler, primary_model, messages, max_tokens, idd, prompt_text
        )

    return result, handler, mock_llm, mock_cache


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

def test_primary_success_no_fallback():
    """Primary model succeeds — no fallback attempted, response returned."""
    mock_response = MagicMock()
    idd = _make_idd("gemini-3.6-flash",
                    fallback_models=["claude-sonnet-5"],
                    allowed_models=["gemini-3.6-flash", "claude-sonnet-5"])

    result, handler, mock_llm, mock_cache = _run_call_with_fallback(
        primary_model="gemini-3.6-flash",
        messages=[{"role": "user", "content": "Hello"}],
        max_tokens=512,
        idd=idd,
        prompt_text="Hello",
        llm_side_effects=[mock_response],
    )

    response, response_text = result
    assert response == mock_response
    assert response_text == "LLM response text"
    # LLM called exactly once
    assert mock_llm.call.call_count == 1
    assert mock_llm.call.call_args_list[0].args[0] == "gemini-3.6-flash"
    # No error response sent
    handler.send_response_body.assert_not_called()


def test_pt_quota_triggers_immediate_fallback():
    """PT quota 429 skips directly to next fallback — no retry on same model."""
    from llm_client import is_pt_quota_error

    pt_exc = Exception("Too many requests. Exceeded the Provisioned Throughput.")
    assert is_pt_quota_error(pt_exc)

    mock_response = MagicMock()
    idd = _make_idd(
        "claude-opus-5",
        fallback_models=["gemini-3.6-flash"],
        allowed_models=["claude-opus-5", "gemini-3.6-flash"],
    )

    result, handler, mock_llm, _ = _run_call_with_fallback(
        primary_model="claude-opus-5",
        messages=[{"role": "user", "content": "Write code"}],
        max_tokens=1024,
        idd=idd,
        prompt_text="Write code",
        llm_side_effects=[pt_exc, mock_response],
    )

    response, response_text = result
    assert response == mock_response
    # Primary tried first, fallback tried second
    assert mock_llm.call.call_count == 2
    models_called = [c.args[0] for c in mock_llm.call.call_args_list]
    assert models_called == ["claude-opus-5", "gemini-3.6-flash"]
    handler.send_response_body.assert_not_called()


def test_shared_quota_walks_chain():
    """Shared quota 429 tries each model in the fallback chain."""
    quota_exc = Exception("Resource exhausted, please try again later")
    mock_response = MagicMock()
    idd = _make_idd(
        "gemini-3.6-flash",
        fallback_models=["claude-sonnet-5", "gemini-3.5-flash-lite"],
        allowed_models=["gemini-3.6-flash", "claude-sonnet-5", "gemini-3.5-flash-lite"],
    )

    result, handler, mock_llm, _ = _run_call_with_fallback(
        primary_model="gemini-3.6-flash",
        messages=[{"role": "user", "content": "Hello"}],
        max_tokens=256,
        idd=idd,
        prompt_text="Hello",
        llm_side_effects=[quota_exc, quota_exc, mock_response],
    )

    response, response_text = result
    assert response == mock_response
    assert mock_llm.call.call_count == 3
    models_called = [c.args[0] for c in mock_llm.call.call_args_list]
    assert models_called == ["gemini-3.6-flash", "claude-sonnet-5", "gemini-3.5-flash-lite"]
    handler.send_response_body.assert_not_called()


def test_non_quota_error_fails_fast():
    """Non-quota error (auth, bad request, model error) → 502, no fallback."""
    non_quota_exc = Exception("PERMISSION_DENIED: The caller does not have permission")
    idd = _make_idd(
        "gemini-3.6-flash",
        fallback_models=["claude-sonnet-5"],
        allowed_models=["gemini-3.6-flash", "claude-sonnet-5"],
    )

    result, handler, mock_llm, _ = _run_call_with_fallback(
        primary_model="gemini-3.6-flash",
        messages=[{"role": "user", "content": "Hello"}],
        max_tokens=256,
        idd=idd,
        prompt_text="Hello",
        llm_side_effects=[non_quota_exc],
    )

    assert result == (None, None)
    # LLM called only once — no fallback
    assert mock_llm.call.call_count == 1
    # 502 sent
    handler.send_response_body.assert_called_once()
    status = handler.send_response_body.call_args.args[0]
    assert status == 502


def test_full_chain_exhausted_returns_429():
    """All models in chain return quota errors → 429 with models_tried list."""
    quota_exc = Exception("429: rate limit exceeded")
    idd = _make_idd(
        "claude-opus-5",
        fallback_models=["gemini-3.6-flash"],
        allowed_models=["claude-opus-5", "gemini-3.6-flash"],
    )

    result, handler, mock_llm, _ = _run_call_with_fallback(
        primary_model="claude-opus-5",
        messages=[{"role": "user", "content": "Hello"}],
        max_tokens=512,
        idd=idd,
        prompt_text="Hello",
        llm_side_effects=[quota_exc, quota_exc],
    )

    assert result == (None, None)
    handler.send_response_body.assert_called_once()
    status, body_bytes = handler.send_response_body.call_args.args[:2]
    assert status == 429
    body = json.loads(body_bytes)
    assert "models_tried" in body
    assert "claude-opus-5" in body["models_tried"]
    assert "gemini-3.6-flash" in body["models_tried"]
    assert body.get("retry_after") == 60


def test_fallback_chain_ordering():
    """Chain order: primary → fallback_models → additional allowed models not in fallback list."""
    from unittest.mock import call

    quota_exc = Exception("resource exhausted")
    mock_response = MagicMock()

    # primary: model-A
    # fallback_models: model-B, model-C (ISV-configured)
    # additional allowed (not in fallback): model-D
    idd = {
        "tenant_id": "test",
        "allowed_models": ["model-A", "model-D"],  # model-B and model-C not in allowed
        "fallback_models": ["model-B", "model-C"],
    }

    result, handler, mock_llm, _ = _run_call_with_fallback(
        primary_model="model-A",
        messages=[{"role": "user", "content": "Hello"}],
        max_tokens=256,
        idd=idd,
        prompt_text="Hello",
        llm_side_effects=[quota_exc, quota_exc, quota_exc, mock_response],
    )

    response, _ = result
    assert response == mock_response
    models_called = [c.args[0] for c in mock_llm.call.call_args_list]
    # Expected: A (primary) → B → C (fallback_models) → D (additional allowed)
    assert models_called == ["model-A", "model-B", "model-C", "model-D"]


def test_successful_response_stored_in_cache():
    """On LLM success, response is stored in semantic cache."""
    mock_response = MagicMock()
    idd = _make_idd("gemini-3.6-flash")

    _, handler, _, mock_cache = _run_call_with_fallback(
        primary_model="gemini-3.6-flash",
        messages=[{"role": "user", "content": "Summarize this"}],
        max_tokens=256,
        idd=idd,
        prompt_text="Summarize this",
        llm_side_effects=[mock_response],
    )

    mock_cache.store.assert_called_once_with("Summarize this", "LLM response text")


def test_fallback_success_also_stored_in_cache():
    """Cache store is called even when a fallback model succeeds."""
    quota_exc = Exception("resource exhausted")
    mock_response = MagicMock()
    idd = _make_idd(
        "claude-opus-5",
        fallback_models=["gemini-3.6-flash"],
        allowed_models=["claude-opus-5", "gemini-3.6-flash"],
    )

    _, _, _, mock_cache = _run_call_with_fallback(
        primary_model="claude-opus-5",
        messages=[{"role": "user", "content": "Hello"}],
        max_tokens=256,
        idd=idd,
        prompt_text="Hello",
        llm_side_effects=[quota_exc, mock_response],
    )

    # Cache should be populated after fallback success
    mock_cache.store.assert_called_once()


# ---------------------------------------------------------------------------
# Quota simulation ("-quota-sim" sentinel models)
# ---------------------------------------------------------------------------

def test_quota_sim_raises_synthetic_429():
    """Any model ending in -quota-sim raises a synthetic quota error."""
    import pytest
    from llm_client import _raise_if_quota_sim, is_quota_error

    with pytest.raises(RuntimeError) as excinfo:
        _raise_if_quota_sim("gemini-3.6-flash-quota-sim")
    assert "simulated" in str(excinfo.value)
    assert is_quota_error(excinfo.value)

    # Real models pass through untouched
    _raise_if_quota_sim("gemini-3.6-flash")
    _raise_if_quota_sim("claude-sonnet-5")


def test_quota_sim_walks_fallback_chain():
    """A -quota-sim primary model triggers the fallback chain like a real 429."""
    sim_exc = RuntimeError(
        "429 RESOURCE_EXHAUSTED (simulated): quota exhausted for gemini-3.6-flash-quota-sim"
    )
    mock_response = MagicMock()
    idd = _make_idd(
        "gemini-3.6-flash-quota-sim",
        fallback_models=["claude-sonnet-5"],
        allowed_models=["gemini-3.6-flash", "claude-sonnet-5"],
    )

    result, handler, mock_llm, _ = _run_call_with_fallback(
        primary_model="gemini-3.6-flash-quota-sim",
        messages=[{"role": "user", "content": "Analyze this phishing email"}],
        max_tokens=512,
        idd=idd,
        prompt_text="Analyze this phishing email",
        llm_side_effects=[sim_exc, mock_response],
    )

    response, _ = result
    assert response == mock_response
    models_called = [c.args[0] for c in mock_llm.call.call_args_list]
    assert models_called == ["gemini-3.6-flash-quota-sim", "claude-sonnet-5"]
    handler.send_response_body.assert_not_called()
