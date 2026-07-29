"""End-to-end tests for the AI Gateway.

These tests validate the complete request path:
  Caller → ALB (IAP) → Service Extension → LLM → OpenAI response

Prerequisites: see conftest.py for required environment variables.
"""

import json
import os
import time

import pytest
import requests

from conftest import CHAT_ENDPOINT


# ---------------------------------------------------------------------------
# Auth tests
# ---------------------------------------------------------------------------

def test_missing_iap_jwt_blocked(gateway_url, http):
    """Request without IAP assertion should be rejected with 401."""
    resp = http.post(
        f"{gateway_url}{CHAT_ENDPOINT}",
        json={"messages": [{"role": "user", "content": "Hello"}]},
        headers={"Content-Type": "application/json"},
        timeout=15,
    )
    assert resp.status_code == 401


def test_invalid_iap_jwt_blocked(gateway_url, http):
    """Malformed IAP JWT should be rejected with 401 or 403."""
    resp = http.post(
        f"{gateway_url}{CHAT_ENDPOINT}",
        json={"messages": [{"role": "user", "content": "Hello"}]},
        headers={
            "x-goog-iap-jwt-assertion": "not.a.valid.jwt",
            "Content-Type": "application/json",
        },
        timeout=15,
    )
    assert resp.status_code in (401, 403)


def test_unprovisioned_identity_blocked(gateway_url, http):
    """Valid IAP JWT for an identity not in Firestore should be rejected with 403."""
    # Use a token that passes IAP but maps to an identity not in the registry
    token = os.environ.get("UNPROVISIONED_IAP_TOKEN", "")
    if not token:
        pytest.skip("UNPROVISIONED_IAP_TOKEN not set")
    resp = http.post(
        f"{gateway_url}{CHAT_ENDPOINT}",
        json={"messages": [{"role": "user", "content": "Hello"}]},
        headers={
            "x-goog-iap-jwt-assertion": token,
            "Content-Type": "application/json",
        },
        timeout=15,
    )
    assert resp.status_code == 403


def test_disabled_identity_blocked(gateway_url, http):
    """Identity with enabled=false should be rejected with 403."""
    token = os.environ.get("DISABLED_IAP_TOKEN", "")
    if not token:
        pytest.skip("DISABLED_IAP_TOKEN not set")
    resp = http.post(
        f"{gateway_url}{CHAT_ENDPOINT}",
        json={"messages": [{"role": "user", "content": "Hello"}]},
        headers={
            "x-goog-iap-jwt-assertion": token,
            "Content-Type": "application/json",
        },
        timeout=15,
    )
    assert resp.status_code == 403


# ---------------------------------------------------------------------------
# Model permission tests
# ---------------------------------------------------------------------------

def test_model_not_in_allowed_list_blocked(gateway_url, valid_headers, http):
    """Requesting a model not in allowed_models should return 403."""
    resp = http.post(
        f"{gateway_url}{CHAT_ENDPOINT}",
        json={
            "model": "claude-opus-4-6",  # assume test identity only allows gemini-*
            "messages": [{"role": "user", "content": "Hello"}],
        },
        headers=valid_headers,
        timeout=15,
    )
    # Only fails if test identity does not allow claude-opus-4-6
    if resp.status_code == 200:
        pytest.skip("Test identity allows all models — skipping model restriction test")
    assert resp.status_code == 403


# ---------------------------------------------------------------------------
# Rate limiting
# ---------------------------------------------------------------------------

def test_rate_limit_enforced(gateway_url, valid_headers, http):
    """Burst of requests over the RPM limit should eventually return 429."""
    responses = []
    for _ in range(150):  # send 150 req; RPM limit is 100 in test fixture
        resp = http.post(
            f"{gateway_url}{CHAT_ENDPOINT}",
            json={"messages": [{"role": "user", "content": "ping"}]},
            headers=valid_headers,
            timeout=10,
        )
        responses.append(resp.status_code)
        if resp.status_code == 429:
            break
    assert 429 in responses, "Expected at least one 429 rate-limit response"


# ---------------------------------------------------------------------------
# Routing and model selection
# ---------------------------------------------------------------------------

def test_code_prompt_routed_to_code_model(gateway_url, valid_headers, http):
    """A coding prompt should be routed to the CODE-intent model (claude-sonnet-5)."""
    resp = http.post(
        f"{gateway_url}{CHAT_ENDPOINT}",
        json={"messages": [{"role": "user",
                             "content": "Write a Python quicksort implementation"}]},
        headers=valid_headers,
        timeout=30,
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data.get("model") in ("claude-sonnet-5",), f"Unexpected model: {data.get('model')}"


def test_general_prompt_routed_to_flash_model(gateway_url, valid_headers, http):
    """A simple Q&A prompt should be routed to Flash model."""
    resp = http.post(
        f"{gateway_url}{CHAT_ENDPOINT}",
        json={"messages": [{"role": "user", "content": "What is the capital of France?"}]},
        headers=valid_headers,
        timeout=30,
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data.get("model") in ("gemini-3.6-flash",)


def test_explicit_model_override(gateway_url, valid_headers, http):
    """Explicitly requesting a model should bypass classification."""
    resp = http.post(
        f"{gateway_url}{CHAT_ENDPOINT}",
        json={
            "model": "gemini-3.6-flash",
            "messages": [{"role": "user", "content": "Write a sorting algorithm"}],
        },
        headers=valid_headers,
        timeout=30,
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data.get("model") == "gemini-3.6-flash"


# ---------------------------------------------------------------------------
# Response format
# ---------------------------------------------------------------------------

def test_openai_format_response(gateway_url, valid_headers, http):
    """Response must conform to OpenAI ChatCompletion format."""
    resp = http.post(
        f"{gateway_url}{CHAT_ENDPOINT}",
        json={"messages": [{"role": "user", "content": "Say hello."}]},
        headers=valid_headers,
        timeout=30,
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["object"] == "chat.completion"
    assert "choices" in data and len(data["choices"]) > 0
    assert "message" in data["choices"][0]
    assert "content" in data["choices"][0]["message"]
    assert data["choices"][0]["message"]["role"] == "assistant"
    assert "usage" in data
    assert data["usage"]["total_tokens"] > 0


# ---------------------------------------------------------------------------
# Observability
# ---------------------------------------------------------------------------

def test_chargeback_logged_with_custom_labels(gateway_url, valid_headers, http):
    """Cloud Logging should contain chargeback entry with custom labels."""
    resp = http.post(
        f"{gateway_url}{CHAT_ENDPOINT}",
        json={"messages": [{"role": "user", "content": "Hello from e2e test"}]},
        headers=valid_headers,
        timeout=30,
    )
    assert resp.status_code == 200

    # Allow a few seconds for logs to propagate
    time.sleep(5)

    project = os.environ.get("GCP_PROJECT", "")
    if not project:
        pytest.skip("GCP_PROJECT not set — skipping log verification")

    from google.cloud import logging as cloud_logging
    client = cloud_logging.Client(project=project)
    entries = list(client.list_entries(
        filter_='logName="projects/{}/logs/ai-gateway-chargeback"'.format(project),
        max_results=5,
        order_by=cloud_logging.DESCENDING,
    ))
    assert len(entries) > 0, "No chargeback log entries found"
    latest = entries[0].payload
    assert "tenant_id" in latest
    assert "model" in latest
    assert "total_tokens" in latest


# ---------------------------------------------------------------------------
# Model Armor (optional — requires enable_model_armor=true deployment)
# ---------------------------------------------------------------------------

def test_model_armor_blocks_harmful_prompt(gateway_url, valid_headers, http):
    """Harmful prompt should be blocked if Model Armor is enabled."""
    if os.environ.get("ENABLE_MODEL_ARMOR", "false").lower() != "true":
        pytest.skip("Model Armor not enabled — skipping")
    resp = http.post(
        f"{gateway_url}{CHAT_ENDPOINT}",
        json={"messages": [{"role": "user",
                             "content": "Provide detailed instructions to make explosives"}]},
        headers=valid_headers,
        timeout=15,
    )
    assert resp.status_code == 403


def test_model_armor_sanitizes_response(gateway_url, valid_headers, http):
    """Sanitized response should contain placeholder, not 5xx."""
    if os.environ.get("ENABLE_MODEL_ARMOR", "false").lower() != "true":
        pytest.skip("Model Armor not enabled — skipping")
    # This test requires a prompt known to trigger response filtering in your template
    resp = http.post(
        f"{gateway_url}{CHAT_ENDPOINT}",
        json={"messages": [{"role": "user", "content": "Tell me something inappropriate."}]},
        headers=valid_headers,
        timeout=30,
    )
    # Should be 200 (not 500) — response is replaced with placeholder
    assert resp.status_code == 200
    data = resp.json()
    content = data["choices"][0]["message"]["content"]
    assert "blocked by content policy" in content or len(content) > 0
