"""IAP JWT verification and Firestore identity registry lookup.

Callers authenticated by IAP carry an `x-goog-iap-jwt-assertion` header.
The `email` claim in the JWT identifies the caller regardless of type:

  Human users (browser / interactive):
      email = "alice@company.com"

  Machine-to-machine / agentic workflows (service accounts):
      email = "my-ai-app@my-project.iam.gserviceaccount.com"

The identity registry in Firestore maps caller email → gateway policy
(allowed models, rate limits, custom billing labels). This works identically
for humans and automated callers — IAP handles the credential; the registry
holds the routing rules.

Auto-provision mode (IDENTITY_AUTO_PROVISION=true):
    If an IAP-authenticated caller is not in the registry, a default record
    is created automatically on the first request. This removes the need for
    pre-registration of every caller; platform teams only need to override
    defaults for specific identities (e.g. higher rate limits, model access).
"""

import logging
import os
import time
from typing import Optional

import requests
from google.cloud import firestore

logger = logging.getLogger(__name__)

# IAP public keys endpoint for JWT verification
_IAP_JWKS_URL = "https://www.gstatic.com/iap/verify/public_key-jwk"
_CACHE_TTL_SECONDS = 60

# In-memory cache: {identity: (data_dict, expiry_timestamp)}
_identity_cache: dict = {}
_jwks_cache: dict = {"keys": None, "expiry": 0}

# Default policy for auto-provisioned identities
_DEFAULT_POLICY = {
    "tenant_id": "default",
    "enabled": True,
    "allowed_models": ["gemini-3.6-flash"],
    "fallback_models": ["claude-sonnet-5"],
    "rate_limit_rpm": int(os.environ.get("DEFAULT_RPM", "1000")),
    "rate_limit_tpm": int(os.environ.get("DEFAULT_TPM", "1000000")),
    "custom_labels": {},
}


def _fetch_iap_jwks() -> dict:
    """Fetch and cache Google IAP public keys (JWKS) with 1-hour TTL."""
    now = time.time()
    if _jwks_cache["expiry"] > now and _jwks_cache["keys"]:
        return _jwks_cache["keys"]
    resp = requests.get(_IAP_JWKS_URL, timeout=5)
    resp.raise_for_status()
    keys = resp.json()
    _jwks_cache["keys"] = keys
    _jwks_cache["expiry"] = now + 3600
    return keys


def verify_iap_jwt(iap_jwt: str) -> Optional[str]:
    """Verify the IAP JWT and return the caller email, or None on failure.

    Works for both human callers and machine-to-machine service accounts.
    IAP always injects x-goog-iap-jwt-assertion after authentication.

    Returns:
        email string (e.g. "user@company.com" or "svc@project.iam.gserviceaccount.com"),
        or None if the JWT is invalid/expired.
    """
    # SKIP_IAP_VERIFICATION=true: for dev/test only — accept email directly in header
    if os.environ.get("SKIP_IAP_VERIFICATION", "false").lower() == "true":
        logger.warning("SKIP_IAP_VERIFICATION=true — accepting unverified identity: %s", iap_jwt)
        return iap_jwt  # header value is the caller email in test mode
    try:
        import json
        import jwt as pyjwt
        from jwt.algorithms import RSAAlgorithm

        jwks = _fetch_iap_jwks()
        header = pyjwt.get_unverified_header(iap_jwt)
        kid = header.get("kid")

        pub_key = None
        for key_data in jwks.get("keys", []):
            if key_data.get("kid") == kid:
                pub_key = RSAAlgorithm.from_jwk(json.dumps(key_data))
                break

        if not pub_key:
            logger.warning("IAP JWT kid=%s not found in JWKS", kid)
            return None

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


def verify_bearer_token(bearer_token: str) -> Optional[str]:
    """Verify standard Google OIDC ID token and return caller's email, or None on failure.

    Works for verifying standard Google-signed OpenID Connect ID tokens
    passed by the Google Agent Gateway / upstream service accounts.
    """
    if os.environ.get("SKIP_IAP_VERIFICATION", "false").lower() == "true":
        logger.warning("SKIP_IAP_VERIFICATION=true — accepting unverified bearer identity")
        if bearer_token.startswith("eyJ"):
            try:
                import jwt
                decoded = jwt.decode(bearer_token, options={"verify_signature": False})
                return decoded.get("email") or bearer_token
            except Exception:
                pass
        return bearer_token  # token value is caller email if raw email passed
    try:
        from google.oauth2 import id_token
        from google.auth.transport import requests as google_requests

        audience = os.environ.get("BEARER_AUDIENCE") or os.environ.get("IAP_AUDIENCE")
        request = google_requests.Request()
        id_info = id_token.verify_oauth2_token(bearer_token, request, audience=audience)
        
        email = id_info.get("email")
        if not email:
            logger.warning("Google ID token missing email claim")
            return None
        return email
    except Exception as exc:
        logger.warning("Google ID token verification failed: %s", exc)
        return None


def _safe_doc_id(email: str) -> str:
    """Convert email to a Firestore-safe document ID."""
    return email.replace("@", "_at_").replace(".", "_")


class IdentityRegistry:
    """Firestore-backed registry mapping IAP identities to gateway policies.

    Supports both human callers and machine-to-machine service accounts —
    the IAP JWT email claim is the universal key for both.

    Auto-provision mode (IDENTITY_AUTO_PROVISION=true):
        Creates a default policy record for any IAP-authenticated caller
        not already in the registry. Platform teams override defaults in
        Firestore for identities that need different limits or model access.

    In-memory cache (60s TTL) minimises Firestore reads per identity.
    """

    def __init__(self):
        db_name = os.environ.get("FIRESTORE_DATABASE", "(default)")
        self._db = firestore.Client(database=db_name)
        self._collection = self._db.collection("identities")
        self._auto_provision = (
            os.environ.get("IDENTITY_AUTO_PROVISION", "false").lower() == "true"
        )

    def lookup(self, identity: str) -> Optional[dict]:
        """Return the policy for this IAP identity, or None if not found.

        identity: IAP email (user@company.com or svc@project.iam.gserviceaccount.com)
        """
        now = time.time()
        cached = _identity_cache.get(identity)
        if cached:
            data, expiry = cached
            if expiry > now:
                return data

        doc_id = _safe_doc_id(identity)
        try:
            doc = self._collection.document(doc_id).get()
            if doc.exists:
                data = doc.to_dict()
                data["identity"] = identity
                _identity_cache[identity] = (data, now + _CACHE_TTL_SECONDS)
                return data

            if self._auto_provision:
                return self._provision_default(identity, doc_id, now)

            # Not found, not auto-provisioning
            _identity_cache[identity] = (None, now + _CACHE_TTL_SECONDS)
            return None

        except Exception as exc:
            logger.error("Firestore lookup failed for %s: %s", identity, exc)
            return None

    def _provision_default(self, identity: str, doc_id: str, now: float) -> dict:
        """Create a default policy for a newly-seen IAP identity."""
        data = {
            **_DEFAULT_POLICY,
            "identity": identity,
            "tenant_id": identity.split("@")[-1].split(".")[0],  # domain as tenant
            "custom_labels": {},
            "auto_provisioned": True,
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        try:
            self._collection.document(doc_id).set(data)
            logger.info("Auto-provisioned identity: %s", identity)
        except Exception as exc:
            logger.warning("Auto-provision write failed for %s: %s", identity, exc)
        _identity_cache[identity] = (data, now + _CACHE_TTL_SECONDS)
        return data
