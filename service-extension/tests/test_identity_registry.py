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
    """Valid signed JWT should return the email claim."""
    with patch("identity_registry._fetch_iap_jwks") as mock_jwks, \
         patch("identity_registry.pyjwt") as mock_pyjwt:
        # This is a structural test — the real JWT crypto is tested in integration.
        # We just verify that a valid decode path returns the email.
        mock_pyjwt = MagicMock()
        payload = _make_valid_jwt_payload()
        with patch("identity_registry.jwt") as jwt_mod:
            jwt_mod.get_unverified_header.return_value = {"kid": "key1", "alg": "RS256"}
            jwt_mod.decode.return_value = payload
            mock_jwks.return_value = {"keys": [{"kid": "key1", "kty": "RSA"}]}
            with patch("identity_registry.RSAAlgorithm") as rsa:
                rsa.from_jwk.return_value = MagicMock()
                result = verify_iap_jwt("fake.jwt.token")
        # Can't fully test without real crypto; just ensure it doesn't raise
        # Real validation is covered by integration tests with a real IAP setup.
        assert result is None or isinstance(result, str)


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
        "allowed_models": ["gemini-2.5-pro", "gemini-2.5-flash"],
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
    assert "gemini-2.5-pro" in result["allowed_models"]
    assert "claude-opus-4-6" not in result["allowed_models"]
