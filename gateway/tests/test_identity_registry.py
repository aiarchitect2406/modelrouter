"""Unit tests for identity_registry.py — IAP JWT verification and Firestore lookup."""

import time
from unittest.mock import MagicMock, patch

import pytest

# We patch external deps before importing
with patch("google.cloud.firestore.Client"):
    from identity_registry import IdentityRegistry, verify_iap_jwt, _identity_cache


@pytest.fixture(autouse=True)
def clear_cache():
    """Clear the in-memory identity cache between tests."""
    _identity_cache.clear()
    yield
    _identity_cache.clear()


# ---------------------------------------------------------------------------
# verify_iap_jwt
# ---------------------------------------------------------------------------

def _make_valid_jwt_payload():
    return {
        "iss": "https://cloud.google.com/iap",
        "sub": "accounts.google.com:12345",
        "email": "alice@acme-corp.com",
        "aud": "/projects/123/global/backendServices/456",
        "exp": int(time.time()) + 3600,
        "iat": int(time.time()),
    }


def test_verify_iap_jwt_returns_email_on_valid_token():
    """Valid decode path should return the email claim from JWT payload.

    jwt (PyJWT) is imported lazily inside verify_iap_jwt(), so we patch at
    the package level (jwt.decode, jwt.get_unverified_header) and mock the
    JWKS fetch to control key lookup.
    """
    payload = _make_valid_jwt_payload()
    with patch("identity_registry._fetch_iap_jwks") as mock_jwks, \
         patch("jwt.get_unverified_header") as mock_header, \
         patch("jwt.decode") as mock_decode:
        from jwt.algorithms import RSAAlgorithm
        mock_jwks.return_value = {"keys": [{"kid": "key1", "kty": "RSA", "n": "x", "e": "y"}]}
        mock_header.return_value = {"kid": "key1", "alg": "RS256"}
        mock_decode.return_value = payload
        with patch.object(RSAAlgorithm, "from_jwk", return_value=MagicMock()):
            result = verify_iap_jwt("fake.jwt.token")
    assert result == "alice@acme-corp.com"


def test_verify_iap_jwt_returns_none_on_exception():
    """Any exception during JWT verification must return None (not raise)."""
    with patch("identity_registry._fetch_iap_jwks", side_effect=Exception("network error")):
        result = verify_iap_jwt("bad.token")
    assert result is None


# ---------------------------------------------------------------------------
# IdentityRegistry.lookup
# ---------------------------------------------------------------------------

@pytest.fixture
def registry():
    with patch("google.cloud.firestore.Client") as mock_client_cls:
        mock_db = MagicMock()
        mock_client_cls.return_value = mock_db
        reg = IdentityRegistry()
        reg._db = mock_db
        reg._collection = mock_db.collection("identities")
        return reg


def _make_identity_doc(enabled=True):
    return {
        "tenant_id": "acme-corp",
        "enabled": enabled,
        "allowed_models": ["gemini-3.6-flash", "claude-sonnet-5"],
        "rate_limit_rpm": 100,
        "rate_limit_tpm": 500000,
        "custom_labels": {"env": "prod", "cost_center": "CC-001"},
    }


def test_lookup_returns_identity_data(registry):
    """Existing, enabled identity returns full document."""
    mock_doc = MagicMock()
    mock_doc.exists = True
    mock_doc.to_dict.return_value = _make_identity_doc()
    registry._collection.document().get.return_value = mock_doc

    result = registry.lookup("alice@acme-corp.com")
    assert result["tenant_id"] == "acme-corp"
    assert result["identity"] == "alice@acme-corp.com"


def test_lookup_returns_none_for_missing_identity(registry):
    """Non-existent identity returns None."""
    mock_doc = MagicMock()
    mock_doc.exists = False
    registry._collection.document().get.return_value = mock_doc

    result = registry.lookup("unknown@other.com")
    assert result is None


def test_lookup_cache_hit_avoids_firestore(registry):
    """Second lookup within 60s uses cache, not Firestore."""
    mock_doc = MagicMock()
    mock_doc.exists = True
    mock_doc.to_dict.return_value = _make_identity_doc()
    registry._collection.document().get.return_value = mock_doc

    registry.lookup("alice@acme-corp.com")
    registry.lookup("alice@acme-corp.com")

    # Firestore should only be hit once
    assert registry._collection.document().get.call_count == 1


def test_lookup_disabled_identity(registry):
    """A disabled identity returns the doc (caller checks enabled field)."""
    mock_doc = MagicMock()
    mock_doc.exists = True
    mock_doc.to_dict.return_value = _make_identity_doc(enabled=False)
    registry._collection.document().get.return_value = mock_doc

    result = registry.lookup("disabled@acme-corp.com")
    assert result is not None
    assert result["enabled"] is False


def test_lookup_firestore_error_returns_none(registry):
    """Firestore exceptions are caught; returns None (not raised to caller)."""
    registry._collection.document().get.side_effect = Exception("Firestore down")

    result = registry.lookup("alice@acme-corp.com")
    assert result is None


def test_allowed_model_check(registry):
    """allowed_models field is surfaced correctly for model permission checks."""
    mock_doc = MagicMock()
    mock_doc.exists = True
    mock_doc.to_dict.return_value = _make_identity_doc()
    registry._collection.document().get.return_value = mock_doc

    result = registry.lookup("alice@acme-corp.com")
    assert "gemini-3.6-flash" in result["allowed_models"]
    assert "claude-opus-5" not in result["allowed_models"]


# ---------------------------------------------------------------------------
# verify_bearer_token
# ---------------------------------------------------------------------------

def test_verify_bearer_token_skip_verification(monkeypatch):
    """If SKIP_IAP_VERIFICATION=true, the token should be returned directly."""
    monkeypatch.setenv("SKIP_IAP_VERIFICATION", "true")
    from identity_registry import verify_bearer_token
    token = "some-mock-email@serviceaccount.com"
    result = verify_bearer_token(token)
    assert result == token


def test_verify_bearer_token_success(monkeypatch):
    """Valid OIDC token verification returns the email claim."""
    monkeypatch.setenv("SKIP_IAP_VERIFICATION", "false")
    monkeypatch.setenv("BEARER_AUDIENCE", "https://modelrouter-test")
    
    from identity_registry import verify_bearer_token
    
    mock_id_info = {"email": "agent@my-project.iam.gserviceaccount.com"}
    with patch("google.oauth2.id_token.verify_oauth2_token", return_value=mock_id_info) as mock_verify:
        result = verify_bearer_token("valid-jwt-token")
        
    assert result == "agent@my-project.iam.gserviceaccount.com"
    mock_verify.assert_called_once()
    # Verify first argument is the token, second is a Request instance, and audience is set
    args, kwargs = mock_verify.call_args
    assert args[0] == "valid-jwt-token"
    assert kwargs["audience"] == "https://modelrouter-test"


def test_verify_bearer_token_missing_email(monkeypatch):
    """If the token lacks an email claim, return None."""
    monkeypatch.setenv("SKIP_IAP_VERIFICATION", "false")
    from identity_registry import verify_bearer_token
    
    mock_id_info = {"sub": "12345"} # missing email
    with patch("google.oauth2.id_token.verify_oauth2_token", return_value=mock_id_info):
        result = verify_bearer_token("valid-jwt-token-no-email")
        
    assert result is None


def test_verify_bearer_token_exception(monkeypatch):
    """Exceptions raised during OIDC verification are caught and return None."""
    monkeypatch.setenv("SKIP_IAP_VERIFICATION", "false")
    from identity_registry import verify_bearer_token
    
    with patch("google.oauth2.id_token.verify_oauth2_token", side_effect=ValueError("Token expired")):
        result = verify_bearer_token("expired-jwt-token")
        
    assert result is None

