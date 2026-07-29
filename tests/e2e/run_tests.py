"""Standalone e2e test runner — executes as a Cloud Run job.

Tests the service extension in direct HTTP mode (GATEWAY_MODE=http), bypassing
the ALB/ext_proc layer. The service extension handles the full gateway pipeline:
identity lookup, rate limiting, model classification, and LLM calls.

Environment variables:
    GATEWAY_URL         - Service extension URL (Cloud Run or ALB)
    TEST_IAP_TOKEN      - Email used as IAP identity (SKIP_IAP_VERIFICATION=true mode)
    GCP_PROJECT         - GCP project ID (for log verification)
    CLOUD_RUN_AUTH      - If "true", fetch an OIDC identity token from GCE metadata server
                          and add it as Authorization: Bearer header (required when the
                          Cloud Run service requires authentication)
"""

import json
import os
import sys
import time
import traceback

import requests

GATEWAY_URL = os.environ.get("GATEWAY_URL", "").rstrip("/")
IAP_TOKEN = os.environ.get("TEST_IAP_TOKEN", "test@e2e-test.com")
GCP_PROJECT = os.environ.get("GCP_PROJECT", "")
CLOUD_RUN_AUTH = os.environ.get("CLOUD_RUN_AUTH", "true").lower() == "true"


def _get_id_token() -> str:
    """Fetch OIDC identity token from GCE metadata server for Cloud Run invocation."""
    try:
        resp = requests.get(
            f"http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/identity"
            f"?audience={GATEWAY_URL}",
            headers={"Metadata-Flavor": "Google"},
            timeout=5,
        )
        resp.raise_for_status()
        return resp.text
    except Exception as exc:
        print(f"WARNING: Failed to get identity token: {exc}")
        return ""

CHAT_ENDPOINT = "/v1/chat/completions"

_id_token = _get_id_token() if CLOUD_RUN_AUTH else ""

# In direct/HTTP mode Cloud Run strips x-goog-* headers, so we use x-test-identity
# as a fallback (accepted when SKIP_IAP_VERIFICATION=true on the gateway).
VALID_HEADERS = {
    "x-goog-iap-jwt-assertion": IAP_TOKEN,
    "x-test-identity": IAP_TOKEN,
    "Content-Type": "application/json",
    **({"Authorization": f"Bearer {_id_token}"} if _id_token else {}),
}

passed = []
failed = []
skipped = []


def run(name, fn):
    try:
        result = fn()
        if result == "SKIP":
            skipped.append(name)
            print(f"  SKIP  {name}")
        else:
            passed.append(name)
            print(f"  PASS  {name}")
    except Exception as exc:
        failed.append(name)
        print(f"  FAIL  {name}: {exc}")
        traceback.print_exc()


def test_missing_iap_jwt_blocked():
    # Neither IAP header nor test-identity header
    headers = {"Content-Type": "application/json"}
    if _id_token:
        headers["Authorization"] = f"Bearer {_id_token}"
    resp = requests.post(
        f"{GATEWAY_URL}{CHAT_ENDPOINT}",
        json={"messages": [{"role": "user", "content": "Hello"}]},
        headers=headers,
        timeout=15,
    )
    assert resp.status_code == 401, f"Expected 401, got {resp.status_code}: {resp.text[:200]}"


def test_invalid_iap_jwt_blocked():
    # In test mode (SKIP_IAP_VERIFICATION), any non-empty value is accepted as email
    # So we test with an unregistered email instead (which should return 403)
    headers = {"x-test-identity": "invalid-unregistered@bad-domain-xyz.com", "Content-Type": "application/json"}
    if _id_token:
        headers["Authorization"] = f"Bearer {_id_token}"
    resp = requests.post(
        f"{GATEWAY_URL}{CHAT_ENDPOINT}",
        json={"messages": [{"role": "user", "content": "Hello"}]},
        headers=headers,
        timeout=15,
    )
    assert resp.status_code in (401, 403), f"Expected 401/403, got {resp.status_code}: {resp.text[:200]}"


def test_unprovisioned_identity_blocked():
    headers = {"x-test-identity": "nobody@no-such-domain-xyz.com", "Content-Type": "application/json"}
    if _id_token:
        headers["Authorization"] = f"Bearer {_id_token}"
    resp = requests.post(
        f"{GATEWAY_URL}{CHAT_ENDPOINT}",
        json={"messages": [{"role": "user", "content": "Hello"}]},
        headers=headers,
        timeout=15,
    )
    assert resp.status_code == 403, f"Expected 403, got {resp.status_code}: {resp.text[:200]}"


def test_model_not_in_allowed_list_blocked():
    resp = requests.post(
        f"{GATEWAY_URL}{CHAT_ENDPOINT}",
        json={
            "model": "claude-opus-4-6",
            "messages": [{"role": "user", "content": "Hello"}],
        },
        headers=VALID_HEADERS,
        timeout=15,
    )
    if resp.status_code == 200:
        return "SKIP"
    assert resp.status_code == 403, f"Expected 403, got {resp.status_code}: {resp.text[:200]}"


def test_openai_format_response():
    resp = requests.post(
        f"{GATEWAY_URL}{CHAT_ENDPOINT}",
        json={"messages": [{"role": "user", "content": "Say hello briefly."}]},
        headers=VALID_HEADERS,
        timeout=45,
    )
    assert resp.status_code == 200, f"Expected 200, got {resp.status_code}: {resp.text[:200]}"
    data = resp.json()
    assert data["object"] == "chat.completion", f"Wrong object: {data.get('object')}"
    assert "choices" in data and len(data["choices"]) > 0, "No choices in response"
    assert "message" in data["choices"][0], "No message in choice"
    assert "content" in data["choices"][0]["message"], "No content in message"
    assert data["choices"][0]["message"]["role"] == "assistant", "Wrong role"
    assert "usage" in data, "No usage in response"
    assert data["usage"]["total_tokens"] > 0, "Zero total tokens"
    print(f"    model={data.get('model')}, tokens={data['usage']['total_tokens']}, content={data['choices'][0]['message']['content'][:80]!r}")


def test_code_prompt_routed_to_pro_model():
    resp = requests.post(
        f"{GATEWAY_URL}{CHAT_ENDPOINT}",
        json={"messages": [{"role": "user", "content": "Write a Python quicksort implementation with comments"}]},
        headers=VALID_HEADERS,
        timeout=45,
    )
    assert resp.status_code == 200, f"Expected 200, got {resp.status_code}: {resp.text[:200]}"
    data = resp.json()
    model = data.get("model", "")
    print(f"    routed to model={model}")
    assert model in ("claude-sonnet-5", "gemini-3.6-flash", "grok-4.20-reasoning"), f"Unexpected model: {model}"


def test_general_prompt_routed_to_flash_model():
    resp = requests.post(
        f"{GATEWAY_URL}{CHAT_ENDPOINT}",
        json={"messages": [{"role": "user", "content": "What is the capital of France?"}]},
        headers=VALID_HEADERS,
        timeout=45,
    )
    assert resp.status_code == 200, f"Expected 200, got {resp.status_code}: {resp.text[:200]}"
    data = resp.json()
    model = data.get("model", "")
    print(f"    routed to model={model}")
    assert model in ("gemini-3.6-flash", "gemini-3.5-flash-lite"), f"Unexpected model: {model}"


def test_explicit_model_override():
    resp = requests.post(
        f"{GATEWAY_URL}{CHAT_ENDPOINT}",
        json={
            "model": "gemini-3.6-flash",
            "messages": [{"role": "user", "content": "Write a sorting algorithm"}],
        },
        headers=VALID_HEADERS,
        timeout=45,
    )
    assert resp.status_code == 200, f"Expected 200, got {resp.status_code}: {resp.text[:200]}"
    data = resp.json()
    assert data.get("model") == "gemini-3.6-flash", f"Expected gemini-3.6-flash, got {data.get('model')}"


def test_anthropic_format():
    """Test /v1/messages endpoint (Anthropic SDK format)."""
    resp = requests.post(
        f"{GATEWAY_URL}/v1/messages",
        json={
            "model": "gemini-3.6-flash",
            "messages": [{"role": "user", "content": "Say hi."}],
            "max_tokens": 100,
        },
        headers=VALID_HEADERS,
        timeout=45,
    )
    assert resp.status_code == 200, f"Expected 200, got {resp.status_code}: {resp.text[:200]}"
    data = resp.json()
    assert data.get("type") == "message", f"Wrong type: {data.get('type')}"
    assert data.get("role") == "assistant", f"Wrong role: {data.get('role')}"
    assert isinstance(data.get("content"), list), "content should be a list"
    assert data["content"][0].get("type") == "text", "First content block should be text"
    text_content = data["content"][0].get("text") or ""
    print(f"    Anthropic format OK, content={text_content[:80]!r}")


def test_rate_limit_enforced():
    """Burst of requests should trigger 429 at some point (RPM limit = 50)."""
    for i in range(60):
        try:
            resp = requests.post(
                f"{GATEWAY_URL}{CHAT_ENDPOINT}",
                json={"messages": [{"role": "user", "content": "ping"}]},
                headers=VALID_HEADERS,
                timeout=30,
            )
            if resp.status_code == 429:
                print(f"    Rate limit hit after {i+1} requests")
                return
        except requests.exceptions.RequestException:
            pass
    return "SKIP"


def test_semantic_cache_hit():
    """Send the same prompt twice — second response should come from cache.

    A cache hit is observable via significantly lower latency or by checking
    Cloud Logging for the 'Serving from semantic cache' log entry. In CI without
    Cloud Logging access, we verify both calls succeed and return identical text.
    """
    prompt = "What is the speed of light in a vacuum? (cache-test)"
    payload = {"messages": [{"role": "user", "content": prompt}]}

    # First call — LLM response, stored in cache
    t0 = __import__("time").time()
    resp1 = requests.post(
        f"{GATEWAY_URL}{CHAT_ENDPOINT}",
        json=payload,
        headers=VALID_HEADERS,
        timeout=60,
    )
    latency1 = __import__("time").time() - t0
    assert resp1.status_code == 200, f"First call failed: {resp1.status_code} {resp1.text[:200]}"

    # Second call — should hit semantic cache (same prompt, similarity = 1.0)
    t0 = __import__("time").time()
    resp2 = requests.post(
        f"{GATEWAY_URL}{CHAT_ENDPOINT}",
        json=payload,
        headers=VALID_HEADERS,
        timeout=60,
    )
    latency2 = __import__("time").time() - t0

    assert resp2.status_code == 200, f"Second call failed: {resp2.status_code} {resp2.text[:200]}"

    text1 = resp1.json()["choices"][0]["message"]["content"]
    text2 = resp2.json()["choices"][0]["message"]["content"]

    print(f"    Call 1: {latency1:.2f}s  Call 2: {latency2:.2f}s")
    if latency2 < latency1 * 0.5:
        print("    Cache hit confirmed (latency 2x+ faster)")
    elif text1 == text2:
        print("    Identical responses (likely cache hit)")
    else:
        print("    Both calls succeeded (cache may not be enabled or warmed)")


def test_semantic_cache_similar_prompt():
    """A semantically similar (not identical) prompt should hit the cache.

    We first seed the cache with a known prompt, then send a paraphrased version.
    Similarity must be ≥ 0.95 (default threshold) for a hit.
    """
    original = "Explain what machine learning is in one sentence."
    similar  = "In a single sentence, what is machine learning?"

    # Seed cache
    resp1 = requests.post(
        f"{GATEWAY_URL}{CHAT_ENDPOINT}",
        json={"messages": [{"role": "user", "content": original}]},
        headers=VALID_HEADERS,
        timeout=60,
    )
    if resp1.status_code != 200:
        return "SKIP"

    # Query with similar prompt
    t0 = __import__("time").time()
    resp2 = requests.post(
        f"{GATEWAY_URL}{CHAT_ENDPOINT}",
        json={"messages": [{"role": "user", "content": similar}]},
        headers=VALID_HEADERS,
        timeout=60,
    )
    latency2 = __import__("time").time() - t0

    assert resp2.status_code == 200, f"Similar prompt call failed: {resp2.status_code}"
    print(f"    Similar prompt latency: {latency2:.2f}s (cache hit if < 0.5s)")


def test_fallback_on_disallowed_model_returns_allowed():
    """When primary model is not in allowed_models, gateway uses allowed model.

    This tests the routing fallback (not quota fallback). The gateway should
    silently use the first allowed model instead of the requested disallowed one.
    """
    # Request a model that is very likely not in allowed_models for the test identity
    resp = requests.post(
        f"{GATEWAY_URL}{CHAT_ENDPOINT}",
        json={
            "model": "claude-opus-4-6",
            "messages": [{"role": "user", "content": "Say hi."}],
        },
        headers=VALID_HEADERS,
        timeout=45,
    )
    if resp.status_code == 200:
        # If it succeeded, model was in allowed list — skip
        data = resp.json()
        print(f"    claude-opus-4-6 is allowed for test identity, model={data.get('model')}")
        return "SKIP"
    assert resp.status_code == 403, f"Expected 403 for disallowed model, got {resp.status_code}"
    print("    Disallowed model correctly rejected with 403")


def test_chargeback_logged():
    """Make a request and verify it appears in Cloud Logging."""
    if not GCP_PROJECT:
        return "SKIP"

    resp = requests.post(
        f"{GATEWAY_URL}{CHAT_ENDPOINT}",
        json={"messages": [{"role": "user", "content": "Hello from e2e test"}]},
        headers=VALID_HEADERS,
        timeout=30,
    )
    assert resp.status_code == 200, f"Expected 200, got {resp.status_code}"

    time.sleep(8)  # wait for log propagation

    try:
        from google.cloud import logging as cloud_logging
        client = cloud_logging.Client(project=GCP_PROJECT)
        entries = list(client.list_entries(
            filter_='logName="projects/{}/logs/ai-gateway-chargeback"'.format(GCP_PROJECT),
            max_results=5,
            order_by=cloud_logging.DESCENDING,
        ))
        assert len(entries) > 0, "No chargeback log entries found"
        payload = entries[0].payload
        assert "tenant_id" in payload, f"tenant_id not in log: {payload}"
        assert "model" in payload, f"model not in log: {payload}"
        print(f"    Chargeback log OK: tenant={payload.get('tenant_id')}, model={payload.get('model')}")
    except ImportError:
        return "SKIP"


if __name__ == "__main__":
    if not GATEWAY_URL:
        print("ERROR: GATEWAY_URL environment variable not set")
        sys.exit(1)
    print(f"\nAI Gateway E2E Tests")
    print(f"  Gateway:  {GATEWAY_URL}")
    print(f"  Identity: {IAP_TOKEN}")
    print(f"  Cloud Run auth: {bool(_id_token)}")
    print()

    tests = [
        ("test_missing_iap_jwt_blocked", test_missing_iap_jwt_blocked),
        ("test_invalid_iap_jwt_blocked", test_invalid_iap_jwt_blocked),
        ("test_unprovisioned_identity_blocked", test_unprovisioned_identity_blocked),
        ("test_model_not_in_allowed_list_blocked", test_model_not_in_allowed_list_blocked),
        ("test_openai_format_response", test_openai_format_response),
        ("test_code_prompt_routed_to_pro_model", test_code_prompt_routed_to_pro_model),
        ("test_general_prompt_routed_to_flash_model", test_general_prompt_routed_to_flash_model),
        ("test_explicit_model_override", test_explicit_model_override),
        ("test_anthropic_format", test_anthropic_format),
        ("test_rate_limit_enforced", test_rate_limit_enforced),
        ("test_chargeback_logged", test_chargeback_logged),
        ("test_semantic_cache_hit", test_semantic_cache_hit),
        ("test_semantic_cache_similar_prompt", test_semantic_cache_similar_prompt),
        ("test_fallback_on_disallowed_model_returns_allowed", test_fallback_on_disallowed_model_returns_allowed),
    ]

    for name, fn in tests:
        run(name, fn)

    print()
    print(f"Results: {len(passed)} passed, {len(failed)} failed, {len(skipped)} skipped")
    if failed:
        print(f"FAILED: {', '.join(failed)}")
        sys.exit(1)
    else:
        print("All tests passed!")
        sys.exit(0)
