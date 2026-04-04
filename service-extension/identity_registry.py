"""IAP JWT verification and Firestore identity registry lookup.

Each IAP-authenticated caller maps to a document in Firestore `identities`
collection, keyed by the IAP email claim. No raw secrets are stored here —
IAP handles credential management; this registry holds per-identity controls.
"""

import hashlib
import json
import logging
import os
import time
from typing import Optional

import requests
from google.cloud import firestore
from google.auth.transport import requests as google_requests
import google.auth

logger = logging.getLogger(__name__)

# IAP public keys endpoint for JWT verification
_IAP_CERTS_URL = "https://www.gstatic.com/iap/verify/public_key-jwk"
_CACHE_TTL_SECONDS = 60

# In-memory cache: {identity: (data_dict, expiry_timestamp)}
_identity_cache: dict = {}
_jwks_cache: dict = {"keys": None, "expiry": 0}


def _fetch_iap_jwks() -> dict:
    """Fetch and cache Google IAP public keys (JWKS)."""
    now = time.time()
    if _jwks_cache["expiry"] > now and _jwks_cache["keys"]:
        return _jwks_cache["keys"]
    resp = requests.get(_IAP_CERTS_URL, timeout=5)
    resp.raise_for_status()
    keys = resp.json()
    _jwks_cache["keys"] = keys
    _jwks_cache["expiry"] = now + 3600  # cache JWKS for 1 hour
    return keys


def verify_iap_jwt(iap_jwt: str) -> Optional[str]:
    """Verify the IAP JWT and return the caller's email, or None on failure.

    IAP injects `x-goog-iap-jwt-assertion` after authenticating the caller.
    We verify the signature against Google's public keys and extract the email.
    """
    try:
        import jwt as pyjwt
        from jwt.algorithms import RSAAlgorithm

        jwks = _fetch_iap_jwks()
        header = pyjwt.get_unverified_header(iap_jwt)
        kid = header.get("kid")

        # Find the matching public key by key ID
        pub_key = None
        for key_data in jwks.get("keys", []):
            if key_data.get("kid") == kid:
                pub_key = RSAAlgorithm.from_jwk(json.dumps(key_data))
                break

        if not pub_key:
            logger.warning("IAP JWT kid %s not found in JWKS", kid)
            return None

        # Verify signature, expiry, and audience
        audience = os.environ.get("IAP_AUDIENCE", "")
        payload = pyjwt.decode(
            iap_jwt,
            pub_key,
            algorithms=["RS256"],
            audience=audience if audience else None,
            options={"verify_aud": bool(audience)},
        )
        email = payload.get("email")
        if not email:
            logger.warning("IAP JWT missing email claim")
            return None
        return email
    except Exception as exc:
        logger.warning("IAP JWT verification failed: %s", exc)
        return None


class IdentityRegistry:
    """Firestore-backed registry mapping IAP identities to gateway policies.

    Provides 60-second in-memory caching to minimise Firestore reads.
    Document ID is the URL-safe version of the IAP email address.
    """

    def __init__(self):
        db_name = os.environ.get("FIRESTORE_DATABASE", "(default)")
        self._db = firestore.Client(database=db_name)
        self._collection = self._db.collection("identities")

    @staticmethod
    def _safe_id(email: str) -> str:
        """Convert email to a Firestore-safe document ID."""
        return email.replace("@", "_at_").replace(".", "_")

    def lookup(self, identity: str) -> Optional[dict]:
        """Return the identity record for this IAP email, or None if not found.

        Uses a 60-second in-memory cache to avoid Firestore reads on every request.
        """
        now = time.time()
        cached = _identity_cache.get(identity)
        if cached:
            data, expiry = cached
            if expiry > now:
                return data

        doc_id = self._safe_id(identity)
        try:
            doc = self._collection.document(doc_id).get()
            if not doc.exists:
                _identity_cache[identity] = (None, now + _CACHE_TTL_SECONDS)
                return None
            data = doc.to_dict()
            data["identity"] = identity  # ensure identity field is set
            _identity_cache[identity] = (data, now + _CACHE_TTL_SECONDS)
            return data
        except Exception as exc:
            logger.error("Firestore lookup failed for %s: %s", identity, exc)
            return None
