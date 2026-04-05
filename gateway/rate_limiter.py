"""Rate limiter with pluggable Firestore (default) and Redis backends.

Firestore backend: zero additional infrastructure, ~10ms latency, suits <1K RPM.
Redis backend: Memorystore Redis, sub-millisecond latency, required for >10K RPM.

Select backend via RATE_LIMITER_BACKEND env var: "firestore" (default) or "redis".
"""

import logging
import os
import time
from abc import ABC, abstractmethod

logger = logging.getLogger(__name__)


class RateLimiter(ABC):
    """Abstract rate limiter interface."""

    @abstractmethod
    def check(self, tenant_id: str, rpm_limit: int, tpm_limit: int,
               tokens: int = 0) -> bool:
        """Return True if request is within limits, False if rate-limited."""

    @classmethod
    def from_env(cls) -> "RateLimiter":
        backend = os.environ.get("RATE_LIMITER_BACKEND", "firestore").lower()
        if backend == "redis":
            return _RedisRateLimiter.from_env()
        return _FirestoreRateLimiter.from_env()


# ---------------------------------------------------------------------------
# Firestore backend
# ---------------------------------------------------------------------------

class _FirestoreRateLimiter(RateLimiter):
    """Firestore transaction-based rate limiter.

    Counters are stored in `rate_counters/{tenant_id}_{rpm|tpm}` documents.
    Each document holds a `count` and a `window_start` epoch second.
    """

    def __init__(self, db):
        self._db = db
        self._collection = db.collection("rate_counters")

    @classmethod
    def from_env(cls) -> "_FirestoreRateLimiter":
        from google.cloud import firestore
        db_name = os.environ.get("FIRESTORE_DATABASE", "(default)")
        db = firestore.Client(database=db_name)
        return cls(db)

    def _check_counter(self, counter_id: str, limit: int,
                       window_seconds: int, increment: int = 1) -> bool:
        """Transactional increment and window-based limit check."""
        ref = self._collection.document(counter_id)
        now = int(time.time())
        window_start = now - (now % window_seconds)

        from google.cloud import firestore
        
        transaction = self._db.transaction()

        @firestore.transactional
        def txn(transaction):
            doc = ref.get(transaction=transaction)
            if doc.exists:
                data = doc.to_dict()
                if data.get("window_start", 0) == window_start:
                    current = data.get("count", 0)
                    if current + increment > limit:
                        return False
                    transaction.update(ref, {"count": current + increment})
                    return True
            # New window or new document
            transaction.set(ref, {"count": increment, "window_start": window_start})
            return True

        try:
            return txn(transaction)
        except Exception as exc:
            logger.error("Rate limit Firestore error for %s: %s", counter_id, exc)
            return True  # fail-open: prefer availability over strict limiting on errors

    def check(self, tenant_id: str, rpm_limit: int, tpm_limit: int,
               tokens: int = 0) -> bool:
        try:
            rpm_ok = self._check_counter(f"{tenant_id}_rpm", rpm_limit, 60, 1)
            if not rpm_ok:
                return False
            if tokens > 0 and tpm_limit > 0:
                return self._check_counter(f"{tenant_id}_tpm", tpm_limit, 60, tokens)
            return True
        except Exception as exc:
            logger.error("Rate limit check failed for %s: %s", tenant_id, exc)
            return True  # fail-open: prefer availability over strict limiting


# ---------------------------------------------------------------------------
# Redis backend
# ---------------------------------------------------------------------------

_REDIS_LUA_SCRIPT = """
local key = KEYS[1]
local limit = tonumber(ARGV[1])
local increment = tonumber(ARGV[2])
local window = tonumber(ARGV[3])
local current = redis.call('GET', key)
if current == false then
    redis.call('SET', key, increment, 'EX', window)
    return 1
end
current = tonumber(current)
if current + increment > limit then
    return 0
end
redis.call('INCRBY', key, increment)
return 1
"""


class _RedisRateLimiter(RateLimiter):
    """Redis Lua-script rate limiter. Sub-millisecond; suitable for >10K RPM."""

    def __init__(self, client):
        self._client = client
        self._script = client.register_script(_REDIS_LUA_SCRIPT)

    @classmethod
    def from_env(cls) -> "_RedisRateLimiter":
        import redis
        host = os.environ.get("REDIS_HOST", "localhost")
        port = int(os.environ.get("REDIS_PORT", "6379"))
        client = redis.Redis(host=host, port=port, decode_responses=False)
        return cls(client)

    def _check(self, key: str, limit: int, increment: int) -> bool:
        try:
            result = self._script(keys=[key], args=[limit, increment, 60])
            return bool(result)
        except Exception as exc:
            logger.error("Redis rate limit error for %s: %s", key, exc)
            return True  # fail-open

    def check(self, tenant_id: str, rpm_limit: int, tpm_limit: int,
               tokens: int = 0) -> bool:
        if not self._check(f"rpm:{tenant_id}", rpm_limit, 1):
            return False
        if tokens > 0 and tpm_limit > 0:
            return self._check(f"tpm:{tenant_id}", tpm_limit, tokens)
        return True
