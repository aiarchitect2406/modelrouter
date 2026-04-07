#!/usr/bin/env python3
"""AI Gateway — Caller Management CLI

Manage caller registrations in the Firestore identity registry.

Commands:
    create    Register a new caller
    update    Update an existing caller's config
    get       Show a caller's full configuration
    list      List all callers (with optional filters)
    delete    Remove a caller from the registry
    enable    Re-enable a disabled caller
    disable   Disable a caller (blocks all requests)

Examples:
    # Register a new caller
    python scripts/seed_identities.py create \\
        --project my-project \\
        --identity app@my-project.iam.gserviceaccount.com \\
        --tenant search-team \\
        --models gemini-3-flash-preview,claude-sonnet-4-6 \\
        --rpm 100 --tpm 500000 \\
        --labels '{"env":"prod","cost_center":"CC-001"}'

    # List all callers
    python scripts/seed_identities.py list --project my-project

    # List callers for a specific tenant
    python scripts/seed_identities.py list --project my-project --tenant search-team

    # Update rate limits
    python scripts/seed_identities.py update \\
        --project my-project \\
        --identity app@my-project.iam.gserviceaccount.com \\
        --rpm 200 --tpm 1000000

    # Update allowed models
    python scripts/seed_identities.py update \\
        --project my-project \\
        --identity app@my-project.iam.gserviceaccount.com \\
        --models gemini-3.1-pro-preview,gemini-3-flash-preview,claude-sonnet-4-6

    # Disable a caller
    python scripts/seed_identities.py disable \\
        --project my-project \\
        --identity app@my-project.iam.gserviceaccount.com

    # Delete a caller
    python scripts/seed_identities.py delete \\
        --project my-project \\
        --identity app@my-project.iam.gserviceaccount.com

Authentication:
    Uses Application Default Credentials. Run one of:
        gcloud auth application-default login          # local dev
        gcloud auth activate-service-account ...      # CI/CD
    Or set GOOGLE_APPLICATION_CREDENTIALS to a service account key file.
"""

import argparse
import json
import os
import sys
from datetime import datetime, timezone


DEFAULT_MODELS = "gemini-3-flash-preview"


def _safe_id(email: str) -> str:
    return email.replace("@", "_at_").replace(".", "_")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _get_db(project: str, database: str = "(default)"):
    try:
        from google.cloud import firestore
        return firestore.Client(project=project or None, database=database)
    except ImportError:
        print("Error: google-cloud-firestore not installed.", file=sys.stderr)
        print("  Run: pip install google-cloud-firestore", file=sys.stderr)
        sys.exit(1)


def _get_doc(col, identity: str):
    doc = col.document(_safe_id(identity)).get()
    return doc.to_dict() if doc.exists else None


def _print_caller(data: dict):
    status = "enabled" if data.get("enabled", True) else "DISABLED"
    models = ", ".join(data.get("allowed_models", []))
    labels = data.get("custom_labels", {})
    print(f"  Identity : {data.get('identity')}")
    print(f"  Tenant   : {data.get('tenant_id')}")
    print(f"  Status   : {status}")
    print(f"  Models   : {models}")
    print(f"  RPM      : {data.get('rate_limit_rpm')}  TPM: {data.get('rate_limit_tpm')}")
    if labels:
        print(f"  Labels   : {json.dumps(labels)}")
    print(f"  Created  : {data.get('created_at', '?')}")
    if data.get("updated_at"):
        print(f"  Updated  : {data.get('updated_at')}")


# ── Commands ──────────────────────────────────────────────────────────────────

def cmd_create(args):
    db = _get_db(args.project, args.database)
    col = db.collection("identities")
    doc_id = _safe_id(args.identity)

    if not args.dry_run and col.document(doc_id).get().exists:
        print(f"Error: caller already exists: {args.identity}", file=sys.stderr)
        print(f"  Use 'update' to modify an existing caller.", file=sys.stderr)
        sys.exit(1)

    try:
        labels = json.loads(args.labels)
    except json.JSONDecodeError as e:
        print(f"Error: --labels must be valid JSON: {e}", file=sys.stderr)
        sys.exit(1)

    models = [m.strip() for m in args.models.split(",") if m.strip()]
    fallback_models = [m.strip() for m in args.fallback_models.split(",") if m.strip()] \
        if getattr(args, "fallback_models", "") else []
    record = {
        "identity":       args.identity,
        "tenant_id":      args.tenant,
        "display_name":   getattr(args, "display_name", "") or "",
        "enabled":        True,
        "allowed_models": models,
        "fallback_models": fallback_models,
        "rate_limit_rpm": args.rpm,
        "rate_limit_tpm": args.tpm,
        "custom_labels":  labels,
        "created_at":     _now(),
    }

    if args.dry_run:
        print(f"[DRY RUN] Would create identities/{doc_id}:")
        print(json.dumps(record, indent=2))
        return

    col.document(doc_id).set(record)
    print(f"✓ Created: {args.identity}")
    _print_caller(record)


def cmd_update(args):
    db = _get_db(args.project, args.database)
    col = db.collection("identities")
    existing = _get_doc(col, args.identity)

    if not existing:
        print(f"Error: caller not found: {args.identity}", file=sys.stderr)
        print(f"  Use 'create' to register a new caller.", file=sys.stderr)
        sys.exit(1)

    updates = {"updated_at": _now()}

    if args.models:
        updates["allowed_models"] = [m.strip() for m in args.models.split(",") if m.strip()]
    if getattr(args, "fallback_models", ""):
        updates["fallback_models"] = [m.strip() for m in args.fallback_models.split(",") if m.strip()]
    if args.rpm is not None:
        updates["rate_limit_rpm"] = args.rpm
    if args.tpm is not None:
        updates["rate_limit_tpm"] = args.tpm
    if args.tenant:
        updates["tenant_id"] = args.tenant
    if getattr(args, "display_name", None):
        updates["display_name"] = args.display_name
    if args.labels:
        try:
            updates["custom_labels"] = json.loads(args.labels)
        except json.JSONDecodeError as e:
            print(f"Error: --labels must be valid JSON: {e}", file=sys.stderr)
            sys.exit(1)

    if len(updates) == 1:  # only updated_at
        print("Error: no fields to update. Provide --models, --rpm, --tpm, --tenant, or --labels.",
              file=sys.stderr)
        sys.exit(1)

    if args.dry_run:
        print(f"[DRY RUN] Would update identities/{_safe_id(args.identity)}:")
        print(json.dumps(updates, indent=2))
        return

    col.document(_safe_id(args.identity)).update(updates)
    updated = _get_doc(col, args.identity)
    print(f"✓ Updated: {args.identity}")
    _print_caller(updated)


def cmd_get(args):
    db = _get_db(args.project, args.database)
    col = db.collection("identities")
    data = _get_doc(col, args.identity)

    if not data:
        print(f"Not found: {args.identity}", file=sys.stderr)
        sys.exit(1)

    if args.json:
        print(json.dumps(data, indent=2, default=str))
    else:
        print(f"\nCaller: {args.identity}")
        _print_caller(data)


def cmd_list(args):
    db = _get_db(args.project, args.database)
    col = db.collection("identities")
    query = col

    if args.tenant:
        query = query.where("tenant_id", "==", args.tenant)
    if args.enabled_only:
        query = query.where("enabled", "==", True)
    if args.disabled_only:
        query = query.where("enabled", "==", False)

    docs = [d.to_dict() for d in query.stream()]
    docs.sort(key=lambda d: d.get("identity", ""))

    if not docs:
        print("No callers found.")
        return

    if args.json:
        print(json.dumps(docs, indent=2, default=str))
        return

    print(f"\n{'IDENTITY':<45} {'TENANT':<20} {'STATUS':<10} {'RPM':<6} {'MODELS'}")
    print("-" * 110)
    for d in docs:
        status = "enabled" if d.get("enabled", True) else "DISABLED"
        models = ", ".join(d.get("allowed_models", []))
        print(f"{d.get('identity',''):<45} {d.get('tenant_id',''):<20} {status:<10} "
              f"{d.get('rate_limit_rpm',''):<6} {models}")
    print(f"\n{len(docs)} caller(s) total.")


def cmd_delete(args):
    db = _get_db(args.project, args.database)
    col = db.collection("identities")
    existing = _get_doc(col, args.identity)

    if not existing:
        print(f"Not found: {args.identity}", file=sys.stderr)
        sys.exit(1)

    if not args.yes:
        confirm = input(f"Delete caller '{args.identity}'? This cannot be undone. [y/N] ").strip()
        if confirm.lower() not in ("y", "yes"):
            print("Aborted.")
            return

    if args.dry_run:
        print(f"[DRY RUN] Would delete identities/{_safe_id(args.identity)}")
        return

    col.document(_safe_id(args.identity)).delete()
    print(f"✓ Deleted: {args.identity}")


def cmd_enable(args):
    _set_enabled(args, True)


def cmd_disable(args):
    _set_enabled(args, False)


def _set_enabled(args, enabled: bool):
    db = _get_db(args.project, args.database)
    col = db.collection("identities")

    if not _get_doc(col, args.identity):
        print(f"Not found: {args.identity}", file=sys.stderr)
        sys.exit(1)

    action = "enable" if enabled else "disable"

    if args.dry_run:
        print(f"[DRY RUN] Would {action} identities/{_safe_id(args.identity)}")
        return

    col.document(_safe_id(args.identity)).update({
        "enabled": enabled,
        "updated_at": _now(),
    })
    print(f"✓ {'Enabled' if enabled else 'Disabled'}: {args.identity}")


# ── Argument parser ───────────────────────────────────────────────────────────

def build_parser():
    parser = argparse.ArgumentParser(
        prog="seed_identities.py",
        description="AI Gateway — manage caller registrations in Firestore",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )

    # Shared args added to every subcommand
    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument("--project", default=os.environ.get("GOOGLE_CLOUD_PROJECT", ""),
                        help="GCP project ID (or set GOOGLE_CLOUD_PROJECT env var)")
    shared.add_argument("--database", default="(default)", help="Firestore database name")
    shared.add_argument("--dry-run", action="store_true",
                        help="Print what would happen without writing to Firestore")

    identity_arg = argparse.ArgumentParser(add_help=False)
    identity_arg.add_argument("--identity", required=True,
                              help="IAP email or service account")

    sub = parser.add_subparsers(dest="command", metavar="COMMAND")
    sub.required = True

    # create
    p = sub.add_parser("create", parents=[shared, identity_arg],
                       help="Register a new caller")
    p.add_argument("--tenant", required=True, help="Team or billing group name")
    p.add_argument("--display-name", default="", help="Friendly display name")
    p.add_argument("--models", default=DEFAULT_MODELS,
                   help=f"Comma-separated allowed model IDs (default: {DEFAULT_MODELS})")
    p.add_argument("--fallback-models", default="",
                   help="Comma-separated ordered fallback model IDs tried on quota/429 errors "
                        "(e.g. 'gemini-3-flash-preview,gemini-2.5-flash')")
    p.add_argument("--rpm", type=int, default=20, help="Requests per minute (default: 20)")
    p.add_argument("--tpm", type=int, default=100_000, help="Tokens per minute (default: 100000)")
    p.add_argument("--labels", default="{}", help='JSON labels e.g. \'{"env":"prod"}\'')

    # update
    p = sub.add_parser("update", parents=[shared, identity_arg],
                       help="Update an existing caller's configuration")
    p.add_argument("--tenant", default="", help="New tenant name")
    p.add_argument("--display-name", default="", help="New display name")
    p.add_argument("--models", default="",
                   help="New comma-separated allowed model IDs (replaces existing list)")
    p.add_argument("--fallback-models", default="",
                   help="New comma-separated ordered fallback model IDs on quota/429 errors")
    p.add_argument("--rpm", type=int, default=None, help="New requests per minute limit")
    p.add_argument("--tpm", type=int, default=None, help="New tokens per minute limit")
    p.add_argument("--labels", default="", help='New JSON labels (replaces existing)')

    # get
    p = sub.add_parser("get", parents=[shared, identity_arg],
                       help="Show a caller's full configuration")
    p.add_argument("--json", action="store_true", help="Output raw JSON")

    # list
    p = sub.add_parser("list", parents=[shared],
                       help="List all registered callers")
    p.add_argument("--tenant", default="", help="Filter by tenant name")
    p.add_argument("--enabled-only", action="store_true", help="Show only enabled callers")
    p.add_argument("--disabled-only", action="store_true", help="Show only disabled callers")
    p.add_argument("--json", action="store_true", help="Output raw JSON")

    # delete
    p = sub.add_parser("delete", parents=[shared, identity_arg],
                       help="Remove a caller from the registry")
    p.add_argument("--yes", "-y", action="store_true", help="Skip confirmation prompt")

    # enable / disable
    sub.add_parser("enable", parents=[shared, identity_arg],
                   help="Re-enable a disabled caller")
    sub.add_parser("disable", parents=[shared, identity_arg],
                   help="Disable a caller (all requests will be rejected)")

    return parser


def main():
    parser = build_parser()
    args = parser.parse_args()

    if not args.project:
        print("Error: --project is required (or set GOOGLE_CLOUD_PROJECT env var)", file=sys.stderr)
        sys.exit(1)

    commands = {
        "create":  cmd_create,
        "update":  cmd_update,
        "get":     cmd_get,
        "list":    cmd_list,
        "delete":  cmd_delete,
        "enable":  cmd_enable,
        "disable": cmd_disable,
    }
    commands[args.command](args)


if __name__ == "__main__":
    main()
