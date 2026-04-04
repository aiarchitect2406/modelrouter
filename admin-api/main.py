"""AI Gateway — Admin API (Cloud Function 2nd gen)

CRUD operations for the Firestore identity registry.
All endpoints require the x-admin-api-key header.

Routes:
    GET    /callers              List all callers (optional: ?tenant=acme&enabled=true)
    POST   /callers              Create a new caller
    GET    /callers/{id}         Get a specific caller
    PUT    /callers/{id}         Replace a caller's config completely
    PATCH  /callers/{id}         Update specific fields only
    DELETE /callers/{id}         Remove a caller

{id} = the IAP email, URL-encoded or in safe form (@ → _at_, . → _)
       Both forms are accepted.

Example usage:
    API_KEY=$(gcloud secrets versions access latest --secret ai-gateway-admin-api-key)
    URL=$(terraform -chdir=infra output -raw admin_api_url)

    # List all callers
    curl -H "x-admin-api-key: $API_KEY" $URL/callers

    # Onboard a new caller
    curl -X POST -H "x-admin-api-key: $API_KEY" -H "Content-Type: application/json" \\
      -d '{
        "identity": "app@my-project.iam.gserviceaccount.com",
        "tenant": "acme-corp",
        "display_name": "Acme Search App",
        "allowed_models": ["gemini-2.5-pro", "gemini-2.5-flash"],
        "rate_limit_rpm": 200,
        "rate_limit_tpm": 1000000,
        "labels": {"env": "prod", "cost_center": "CC-001"}
      }' $URL/callers

    # Disable a caller
    curl -X PATCH -H "x-admin-api-key: $API_KEY" -H "Content-Type: application/json" \\
      -d '{"enabled": false}' $URL/callers/app_at_my-project_iam_gserviceaccount_com

    # Delete a caller
    curl -X DELETE -H "x-admin-api-key: $API_KEY" $URL/callers/app_at_my-project_iam_gserviceaccount_com
"""

import json
import logging
import os
from datetime import datetime, timezone
from urllib.parse import unquote

import functions_framework
from google.cloud import firestore

logger = logging.getLogger(__name__)

ADMIN_API_KEY = os.environ.get("ADMIN_API_KEY", "")
PROJECT = os.environ.get("FIRESTORE_PROJECT", "")

# Singleton Firestore client — reused across warm invocations
_db = None


def _get_db():
    global _db
    if _db is None:
        _db = firestore.Client(project=PROJECT)
    return _db


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _safe_id(email: str) -> str:
    """Firestore document ID from an IAP email."""
    return email.replace("@", "_at_").replace(".", "_")


def _doc_id(raw: str) -> str:
    """Accept raw email (URL-decoded) or already-safe form. Returns safe ID."""
    decoded = unquote(raw)
    if "@" in decoded:
        return _safe_id(decoded)
    return decoded


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json_response(data, status=200):
    return (
        json.dumps(data, default=str, indent=2),
        status,
        {
            "Content-Type": "application/json",
            "Access-Control-Allow-Origin": "*",
        },
    )


def _error(message, status=400):
    return _json_response({"error": message}, status)


def _validate_key(request) -> bool:
    return bool(ADMIN_API_KEY) and request.headers.get("x-admin-api-key") == ADMIN_API_KEY


def _validate_body(body: dict) -> str | None:
    """Returns an error message, or None if the body is valid."""
    if not body.get("identity"):
        return "identity is required (IAP email or service account)"
    if not body.get("tenant"):
        return "tenant is required (billing group / team name)"
    if "allowed_models" in body and not isinstance(body["allowed_models"], list):
        return "allowed_models must be a list of model ID strings"
    if "rate_limit_rpm" in body and not isinstance(body["rate_limit_rpm"], int):
        return "rate_limit_rpm must be an integer"
    if "rate_limit_tpm" in body and not isinstance(body["rate_limit_tpm"], int):
        return "rate_limit_tpm must be an integer"
    return None


def _to_record(body: dict, existing: dict = None) -> dict:
    """Build a complete Firestore document from a request body."""
    now = _now()
    return {
        "identity":       body["identity"],
        "tenant_id":      body["tenant"],
        "display_name":   body.get("display_name", ""),
        "enabled":        body.get("enabled", True),
        "allowed_models": body.get("allowed_models", ["gemini-2.5-flash"]),
        "rate_limit_rpm": body.get("rate_limit_rpm", 20),
        "rate_limit_tpm": body.get("rate_limit_tpm", 100000),
        "custom_labels":  body.get("labels", body.get("custom_labels", {})),
        "created_at":     existing.get("created_at", now) if existing else now,
        "updated_at":     now,
    }


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

@functions_framework.http
def admin_api(request):
    # CORS preflight
    if request.method == "OPTIONS":
        return (
            "",
            204,
            {
                "Access-Control-Allow-Origin": "*",
                "Access-Control-Allow-Methods": "GET, POST, PUT, PATCH, DELETE, OPTIONS",
                "Access-Control-Allow-Headers": "x-admin-api-key, Content-Type",
            },
        )

    if not _validate_key(request):
        return _error("Unauthorized — provide x-admin-api-key header", 401)

    # Parse path: expect /callers or /callers/{id}
    parts = [p for p in request.path.strip("/").split("/") if p]

    if not parts or parts[0] != "callers":
        return _error(
            "Not found. Available routes: GET/POST /callers  |  GET/PUT/PATCH/DELETE /callers/{id}",
            404,
        )

    col = _get_db().collection("identities")

    # /callers
    if len(parts) == 1:
        if request.method == "GET":
            return _list_callers(request, col)
        if request.method == "POST":
            return _create_caller(request, col)
        return _error(f"Method {request.method} not allowed on /callers. Use GET or POST.", 405)

    # /callers/{id}
    if len(parts) == 2:
        doc_id = _doc_id(parts[1])
        if request.method == "GET":
            return _get_caller(col, doc_id)
        if request.method == "PUT":
            return _replace_caller(request, col, doc_id)
        if request.method == "PATCH":
            return _patch_caller(request, col, doc_id)
        if request.method == "DELETE":
            return _delete_caller(col, doc_id)
        return _error(
            f"Method {request.method} not allowed on /callers/{{id}}. Use GET, PUT, PATCH, or DELETE.",
            405,
        )

    return _error("Not found", 404)


# ---------------------------------------------------------------------------
# Handlers
# ---------------------------------------------------------------------------

def _list_callers(request, col):
    """GET /callers — list all callers with optional filters."""
    query = col

    tenant = request.args.get("tenant")
    if tenant:
        query = query.where("tenant_id", "==", tenant)

    enabled = request.args.get("enabled")
    if enabled is not None:
        query = query.where("enabled", "==", enabled.lower() == "true")

    docs = [doc.to_dict() for doc in query.stream()]
    docs.sort(key=lambda d: d.get("identity", ""))

    return _json_response({"callers": docs, "count": len(docs)})


def _create_caller(request, col):
    """POST /callers — create a new caller."""
    try:
        body = request.get_json(force=True) or {}
    except Exception:
        return _error("Request body must be valid JSON")

    err = _validate_body(body)
    if err:
        return _error(err)

    doc_id = _safe_id(body["identity"])
    existing = col.document(doc_id).get()
    if existing.exists:
        return _error(
            f"Caller already exists: {body['identity']}. Use PUT /callers/{doc_id} to update.",
            409,
        )

    record = _to_record(body)
    col.document(doc_id).set(record)
    logger.info("Caller created: %s (tenant: %s)", body["identity"], body["tenant"])

    return _json_response({"message": "Caller created", "id": doc_id, "caller": record}, 201)


def _get_caller(col, doc_id):
    """GET /callers/{id} — get a single caller."""
    doc = col.document(doc_id).get()
    if not doc.exists:
        return _error(f"Caller not found: {doc_id}", 404)
    return _json_response(doc.to_dict())


def _replace_caller(request, col, doc_id):
    """PUT /callers/{id} — full replace of a caller's config."""
    try:
        body = request.get_json(force=True) or {}
    except Exception:
        return _error("Request body must be valid JSON")

    err = _validate_body(body)
    if err:
        return _error(err)

    existing_doc = col.document(doc_id).get()
    existing = existing_doc.to_dict() if existing_doc.exists else None

    record = _to_record(body, existing)
    col.document(doc_id).set(record)

    action = "updated" if existing else "created"
    logger.info("Caller %s: %s", action, body["identity"])
    return _json_response({"message": f"Caller {action}", "id": doc_id, "caller": record})


def _patch_caller(request, col, doc_id):
    """PATCH /callers/{id} — partial update of specific fields."""
    try:
        body = request.get_json(force=True) or {}
    except Exception:
        return _error("Request body must be valid JSON")

    doc = col.document(doc_id).get()
    if not doc.exists:
        return _error(f"Caller not found: {doc_id}", 404)

    # Map request fields → Firestore field names
    field_map = {
        "tenant":         "tenant_id",
        "display_name":   "display_name",
        "enabled":        "enabled",
        "allowed_models": "allowed_models",
        "rate_limit_rpm": "rate_limit_rpm",
        "rate_limit_tpm": "rate_limit_tpm",
        "labels":         "custom_labels",
        "custom_labels":  "custom_labels",
    }

    updates = {"updated_at": _now()}
    for field, fs_field in field_map.items():
        if field in body:
            updates[fs_field] = body[field]

    if len(updates) == 1:  # only updated_at — nothing useful was sent
        return _error(
            "No recognised fields in body. "
            "Valid fields: tenant, display_name, enabled, allowed_models, "
            "rate_limit_rpm, rate_limit_tpm, labels"
        )

    col.document(doc_id).update(updates)
    updated = col.document(doc_id).get().to_dict()
    logger.info("Caller patched: %s fields=%s", doc_id, list(updates.keys()))
    return _json_response({"message": "Caller updated", "id": doc_id, "caller": updated})


def _delete_caller(col, doc_id):
    """DELETE /callers/{id} — remove a caller from the registry."""
    doc = col.document(doc_id).get()
    if not doc.exists:
        return _error(f"Caller not found: {doc_id}", 404)

    identity = doc.to_dict().get("identity", doc_id)
    col.document(doc_id).delete()
    logger.info("Caller deleted: %s", identity)
    return _json_response({"message": f"Caller removed: {identity}", "id": doc_id})
