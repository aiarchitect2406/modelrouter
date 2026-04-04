"""Unit tests for model_armor_guard.py — prompt and response sanitization."""

import os
from unittest.mock import MagicMock, patch

import pytest


# ---------------------------------------------------------------------------
# from_env factory
# ---------------------------------------------------------------------------

def test_from_env_returns_none_when_disabled(monkeypatch):
    """Model Armor guard must be None when ENABLE_MODEL_ARMOR != 'true'."""
    monkeypatch.setenv("ENABLE_MODEL_ARMOR", "false")
    from model_armor_guard import ModelArmorGuard
    result = ModelArmorGuard.from_env()
    assert result is None


def test_from_env_returns_none_by_default(monkeypatch):
    """ENABLE_MODEL_ARMOR defaults to 'false' if unset."""
    monkeypatch.delenv("ENABLE_MODEL_ARMOR", raising=False)
    from model_armor_guard import ModelArmorGuard
    result = ModelArmorGuard.from_env()
    assert result is None


def test_from_env_returns_guard_when_enabled(monkeypatch):
    """Guard should be instantiated when all required env vars are set."""
    monkeypatch.setenv("ENABLE_MODEL_ARMOR", "true")
    monkeypatch.setenv("VERTEX_PROJECT", "my-project")
    monkeypatch.setenv("VERTEX_REGION", "us-central1")
    monkeypatch.setenv("MODEL_ARMOR_TEMPLATE_ID", "ai-gateway-default")

    # ModelArmorClient and ClientOptions are lazy-imported inside __init__,
    # so patch at their actual package location (stubbed by conftest).
    with patch("google.cloud.modelarmor_v1.ModelArmorClient"), \
         patch("google.api_core.client_options.ClientOptions"):
        from model_armor_guard import ModelArmorGuard
        guard = ModelArmorGuard.from_env()
    assert guard is not None


def test_from_env_returns_none_when_template_id_missing(monkeypatch):
    """Missing MODEL_ARMOR_TEMPLATE_ID should log error and return None."""
    monkeypatch.setenv("ENABLE_MODEL_ARMOR", "true")
    monkeypatch.setenv("VERTEX_PROJECT", "my-project")
    monkeypatch.delenv("MODEL_ARMOR_TEMPLATE_ID", raising=False)

    from model_armor_guard import ModelArmorGuard
    result = ModelArmorGuard.from_env()
    assert result is None


# ---------------------------------------------------------------------------
# check_prompt
# ---------------------------------------------------------------------------

def _make_guard():
    """Build a ModelArmorGuard with a mocked ModelArmorClient."""
    # ModelArmorClient and ClientOptions are lazy-imported inside __init__,
    # so we patch at the actual package location then override _client directly.
    with patch("google.cloud.modelarmor_v1.ModelArmorClient"), \
         patch("google.api_core.client_options.ClientOptions"):
        from model_armor_guard import ModelArmorGuard
        guard = ModelArmorGuard("proj", "us-central1", "tmpl-001")
    guard._client = MagicMock()
    return guard


def _make_sanitize_response(matched: bool):
    from unittest.mock import MagicMock
    resp = MagicMock()
    resp.sanitization_result.filter_match_state.name = (
        "MATCH_FOUND" if matched else "NO_MATCH_FOUND"
    )
    resp.sanitization_result.filter_results = {}
    return resp


def test_check_prompt_safe(monkeypatch):
    guard = _make_guard()
    guard._client.sanitize_user_prompt.return_value = _make_sanitize_response(False)

    safe, reason = guard.check_prompt("Write a sorting algorithm")
    assert safe is True
    assert reason == ""


def test_check_prompt_blocked(monkeypatch):
    guard = _make_guard()
    guard._client.sanitize_user_prompt.return_value = _make_sanitize_response(True)

    safe, reason = guard.check_prompt("Harmful content here")
    assert safe is False
    assert reason != "" or reason == "{}"


def test_check_prompt_api_error_fails_open(monkeypatch):
    """API errors must fail-open (return is_safe=True) to maintain availability."""
    guard = _make_guard()
    guard._client.sanitize_user_prompt.side_effect = Exception("API unavailable")

    safe, reason = guard.check_prompt("Any prompt")
    assert safe is True  # fail-open


# ---------------------------------------------------------------------------
# check_response
# ---------------------------------------------------------------------------

def test_check_response_safe(monkeypatch):
    guard = _make_guard()
    guard._client.sanitize_model_response.return_value = _make_sanitize_response(False)

    safe, reason = guard.check_response("Here is a safe answer.")
    assert safe is True
    assert reason == ""


def test_check_response_blocked(monkeypatch):
    guard = _make_guard()
    guard._client.sanitize_model_response.return_value = _make_sanitize_response(True)

    safe, reason = guard.check_response("Harmful LLM response")
    assert safe is False


def test_check_response_api_error_fails_open(monkeypatch):
    """API errors on response check must fail-open."""
    guard = _make_guard()
    guard._client.sanitize_model_response.side_effect = Exception("Timeout")

    safe, reason = guard.check_response("Any response")
    assert safe is True
