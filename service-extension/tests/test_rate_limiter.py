"""Unit tests for rate_limiter.py — Firestore and Redis backends."""

from unittest.mock import MagicMock, patch, call
import pytest


# ---------------------------------------------------------------------------
# Firestore backend
# ---------------------------------------------------------------------------

def _make_firestore_limiter():
    with patch("google.cloud.firestore.Client"):
        from rate_limiter import _FirestoreRateLimiter
        mock_db = MagicMock()
        limiter = _FirestoreRateLimiter(mock_db)
        return limiter, mock_db


def test_firestore_allows_request_under_rpm_limit():
    limiter, mock_db = _make_firestore_limiter()
    mock_doc = MagicMock()
    mock_doc.exists = True
    mock_doc.to_dict.return_value = {"window_start": 0, "count": 5}
    limiter._collection.document().get.return_value = mock_doc

    with patch.object(limiter, "_check_counter", return_value=True):
        result = limiter.check("tenant-a", rpm_limit=100, tpm_limit=0)
    assert result is True


def test_firestore_blocks_request_over_rpm_limit():
    limiter, mock_db = _make_firestore_limiter()
    with patch.object(limiter, "_check_counter", return_value=False):
        result = limiter.check("tenant-a", rpm_limit=100, tpm_limit=0)
    assert result is False


def test_firestore_tenant_isolation():
    """Different tenants have independent rate limit counters."""
    limiter, _ = _make_firestore_limiter()
    calls = []
    def fake_check(counter_id, limit, window, increment=1):
        calls.append(counter_id)
        return True
    with patch.object(limiter, "_check_counter", side_effect=fake_check):
        limiter.check("tenant-a", 100, 0)
        limiter.check("tenant-b", 100, 0)
    assert "tenant-a_rpm" in calls
    assert "tenant-b_rpm" in calls


def test_firestore_tpm_check_called_with_tokens():
    limiter, _ = _make_firestore_limiter()
    checked = []
    def fake_check(counter_id, limit, window, increment=1):
        checked.append((counter_id, increment))
        return True
    with patch.object(limiter, "_check_counter", side_effect=fake_check):
        limiter.check("tenant-a", rpm_limit=100, tpm_limit=50000, tokens=1024)
    counter_ids = [c[0] for c in checked]
    assert "tenant-a_tpm" in counter_ids
    # Verify token count passed as increment
    tpm_call = next(c for c in checked if c[0] == "tenant-a_tpm")
    assert tpm_call[1] == 1024


def test_firestore_error_fails_open():
    """Firestore errors should fail-open (return True) to maintain availability."""
    limiter, _ = _make_firestore_limiter()
    with patch.object(limiter, "_check_counter", side_effect=Exception("Firestore down")):
        result = limiter.check("tenant-a", 100, 0)
    assert result is True


# ---------------------------------------------------------------------------
# Redis backend
# ---------------------------------------------------------------------------

def test_redis_allows_request_under_limit():
    try:
        import fakeredis
    except ImportError:
        pytest.skip("fakeredis not installed")

    with patch("rate_limiter.redis") as mock_redis_mod:
        fake_client = fakeredis.FakeRedis()
        mock_redis_mod.Redis.return_value = fake_client
        from rate_limiter import _RedisRateLimiter
        limiter = _RedisRateLimiter.from_env()

    with patch.object(limiter, "_check", return_value=True):
        result = limiter.check("tenant-a", rpm_limit=100, tpm_limit=0)
    assert result is True


def test_redis_blocks_request_over_limit():
    try:
        import fakeredis
    except ImportError:
        pytest.skip("fakeredis not installed")

    with patch("rate_limiter.redis") as mock_redis_mod:
        fake_client = fakeredis.FakeRedis()
        mock_redis_mod.Redis.return_value = fake_client
        from rate_limiter import _RedisRateLimiter
        limiter = _RedisRateLimiter.from_env()

    with patch.object(limiter, "_check", side_effect=[False, True]):
        result = limiter.check("tenant-a", rpm_limit=1, tpm_limit=0)
    assert result is False


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------

def test_factory_returns_firestore_by_default(monkeypatch):
    monkeypatch.setenv("RATE_LIMITER_BACKEND", "firestore")
    monkeypatch.setenv("FIRESTORE_DATABASE", "(default)")
    with patch("google.cloud.firestore.Client"):
        from rate_limiter import RateLimiter, _FirestoreRateLimiter
        limiter = RateLimiter.from_env()
    assert isinstance(limiter, _FirestoreRateLimiter)


def test_factory_returns_redis_when_configured(monkeypatch):
    monkeypatch.setenv("RATE_LIMITER_BACKEND", "redis")
    monkeypatch.setenv("REDIS_HOST", "localhost")
    with patch("redis.Redis"):
        from rate_limiter import RateLimiter, _RedisRateLimiter
        limiter = RateLimiter.from_env()
    assert isinstance(limiter, _RedisRateLimiter)
