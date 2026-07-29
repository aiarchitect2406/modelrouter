"""Integration tests for Bearer token authorization in the HTTP gateway server."""

import json
import os
import threading
from http.server import HTTPServer
from unittest.mock import MagicMock, patch

import pytest
import requests

import server as srv


@pytest.fixture(scope="module")
def mock_gateway_server():
    """Start the GatewayHandler HTTP server in a background thread."""
    # Set necessary environment variables
    os.environ["SKIP_IAP_VERIFICATION"] = "true"
    os.environ["VERTEX_PROJECT"] = "test-project"
    os.environ["VERTEX_REGION"] = "us-central1"

    # Create mock singletons
    mock_registry = MagicMock()
    mock_limiter = MagicMock()
    mock_classifier = MagicMock()
    mock_llm = MagicMock()
    mock_chargeback = MagicMock()
    mock_armor = MagicMock()

    # Configure defaults for mock singletons
    mock_limiter.check.return_value = True
    mock_armor.check_prompt.return_value = (True, [])
    mock_armor.check_response.return_value = (True, [])
    mock_classifier.classify.return_value = ("EXPLICIT", "gemini-3.6-flash")
    mock_llm.get_response_text.return_value = "Mock LLM output text"
    mock_llm.get_response_usage.return_value = {"prompt_tokens": 10, "completion_tokens": 20}
    mock_llm.to_openai_format.return_value = json.dumps({
        "choices": [{"message": {"role": "assistant", "content": "Mock OpenAI response"}}]
    }).encode()
    mock_llm.to_anthropic_format.return_value = json.dumps({
        "content": [{"type": "text", "text": "Mock Anthropic response"}]
    }).encode()
    mock_llm.to_vertex_format.return_value = json.dumps({
        "candidates": [{"content": {"parts": [{"text": "Mock Vertex response"}]}}]
    }).encode()

    # Pre-populate server singletons to bypass real Firestore/client init
    with patch.object(srv, "_registry", mock_registry), \
         patch.object(srv, "_limiter", mock_limiter), \
         patch.object(srv, "_classifier", mock_classifier), \
         patch.object(srv, "_llm", mock_llm), \
         patch.object(srv, "_chargeback", mock_chargeback), \
         patch.object(srv, "_armor", mock_armor), \
         patch.object(srv, "_cache", None):
        
        # Bind to 127.0.0.1 and port 0 to let OS assign an available ephemeral port
        httpd = HTTPServer(("127.0.0.1", 0), srv.GatewayHandler)
        port = httpd.server_port
        base_url = f"http://127.0.0.1:{port}"

        # Run the server in a background daemon thread
        server_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        server_thread.start()

        yield base_url, mock_registry, mock_limiter, mock_llm

        # Teardown: shut down the HTTP server
        httpd.shutdown()
        httpd.server_close()
        server_thread.join()


def test_unauthenticated_request_blocked(mock_gateway_server):
    """A request with no auth headers must be blocked with 401."""
    base_url, _, _, _ = mock_gateway_server
    resp = requests.post(
        f"{base_url}/v1/chat/completions",
        json={"messages": [{"role": "user", "content": "Hello"}]},
    )
    assert resp.status_code == 401
    assert "Unauthenticated" in resp.json()["error"]


def test_bearer_token_authenticated_success(mock_gateway_server):
    """An identity that is registered and enabled should successfully request a completion."""
    base_url, mock_registry, _, mock_llm = mock_gateway_server
    
    # Configure registry mock
    identity = "app-agent@my-project.iam.gserviceaccount.com"
    mock_registry.lookup.return_value = {
        "identity": identity,
        "tenant_id": "my-project",
        "enabled": True,
        "allowed_models": ["gemini-3.6-flash"],
        "rate_limit_rpm": 100,
        "rate_limit_tpm": 100000,
    }

    headers = {
        "Authorization": f"Bearer {identity}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": "gemini-3.6-flash",
        "messages": [{"role": "user", "content": "Explain AI in 5 words."}],
    }

    resp = requests.post(f"{base_url}/v1/chat/completions", json=payload, headers=headers)
    
    assert resp.status_code == 200
    data = resp.json()
    assert "choices" in data
    assert data["choices"][0]["message"]["content"] == "Mock OpenAI response"
    
    # Verify mock registry lookup was called with our identity
    mock_registry.lookup.assert_called_with(identity)


def test_bearer_token_unregistered_identity(mock_gateway_server):
    """An unregistered bearer identity should be rejected with 403."""
    base_url, mock_registry, _, _ = mock_gateway_server
    
    # Unregistered identity returns None on lookup
    identity = "unregistered-app@example.com"
    mock_registry.lookup.return_value = None

    headers = {
        "Authorization": f"Bearer {identity}",
        "Content-Type": "application/json",
    }
    payload = {
        "messages": [{"role": "user", "content": "Hello"}],
    }

    resp = requests.post(f"{base_url}/v1/chat/completions", json=payload, headers=headers)
    
    assert resp.status_code == 403
    assert "not registered" in resp.json()["error"]


def test_bearer_token_disabled_identity(mock_gateway_server):
    """A registered but disabled bearer identity should be rejected with 403."""
    base_url, mock_registry, _, _ = mock_gateway_server
    
    # Identity exists but enabled is False
    identity = "disabled-agent@example.com"
    mock_registry.lookup.return_value = {
        "identity": identity,
        "tenant_id": "example",
        "enabled": False,
    }

    headers = {
        "Authorization": f"Bearer {identity}",
        "Content-Type": "application/json",
    }
    payload = {
        "messages": [{"role": "user", "content": "Hello"}],
    }

    resp = requests.post(f"{base_url}/v1/chat/completions", json=payload, headers=headers)
    
    assert resp.status_code == 403
    assert "currently disabled" in resp.json()["error"]


def test_bearer_token_unsupported_model_blocked(mock_gateway_server):
    """Requesting a model not in allowed_models list should return 403."""
    base_url, mock_registry, _, _ = mock_gateway_server
    
    identity = "restricted-app@example.com"
    mock_registry.lookup.return_value = {
        "identity": identity,
        "tenant_id": "example",
        "enabled": True,
        "allowed_models": ["gemini-3.6-flash"],
    }

    headers = {
        "Authorization": f"Bearer {identity}",
        "Content-Type": "application/json",
    }
    # Request a model we are not allowed to access
    payload = {
        "model": "unallowed-mega-llm",
        "messages": [{"role": "user", "content": "Hello"}],
    }

    resp = requests.post(f"{base_url}/v1/chat/completions", json=payload, headers=headers)
    
    assert resp.status_code == 403
    assert "not in your allowed models list" in resp.json()["error"]


def test_different_payload_formats_routing(mock_gateway_server):
    """Test Anthropic and Vertex AI payload routes with Bearer token authentication."""
    base_url, mock_registry, _, _ = mock_gateway_server
    
    identity = "multi-format-app@example.com"
    mock_registry.lookup.return_value = {
        "identity": identity,
        "tenant_id": "example",
        "enabled": True,
        "allowed_models": ["gemini-3.6-flash", "claude-sonnet-5"],
    }

    headers = {
        "Authorization": f"Bearer {identity}",
        "Content-Type": "application/json",
    }

    # 1. Anthropic messages endpoint
    anthropic_payload = {
        "messages": [{"role": "user", "content": "Hi there"}],
        "max_tokens": 100,
    }
    resp = requests.post(f"{base_url}/v1/messages", json=anthropic_payload, headers=headers)
    assert resp.status_code == 200
    assert "content" in resp.json()
    assert resp.json()["content"][0]["text"] == "Mock Anthropic response"

    # 2. Vertex AI publish generateContent endpoint
    vertex_url = f"{base_url}/v1/projects/my-gcp-proj/locations/us-central1/publishers/google/models/gemini-3.6-flash:generateContent"
    vertex_payload = {
        "contents": [{"role": "user", "parts": [{"text": "Hello Vertex"}]}]
    }
    resp = requests.post(vertex_url, json=vertex_payload, headers=headers)
    assert resp.status_code == 200
    assert "candidates" in resp.json()
    assert resp.json()["candidates"][0]["content"]["parts"][0]["text"] == "Mock Vertex response"
