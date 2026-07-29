#!/usr/bin/env python3
"""Sync gateway-config.yaml to the Firestore identity registry.

Reads the YAML config file and upserts every caller record to Firestore.
Prints a clear summary of what was added, updated, or unchanged.

Usage:
    # Sync all callers from the default config file
    python scripts/apply_config.py --project YOUR_PROJECT_ID

    # Use a different config file
    python scripts/apply_config.py --project YOUR_PROJECT_ID --config path/to/config.yaml

    # Preview changes without writing anything
    python scripts/apply_config.py --project YOUR_PROJECT_ID --dry-run

    # Also remove callers in Firestore that are no longer in the config
    python scripts/apply_config.py --project YOUR_PROJECT_ID --prune

This script is idempotent — safe to run multiple times.
It is called automatically by terraform apply when gateway-config.yaml changes.
"""

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path


def _safe_id(email: str) -> str:
    """URL-safe Firestore document ID from an IAP email."""
    return email.replace("@", "_at_").replace(".", "_")


def _load_config(config_path: str) -> dict:
    try:
        import yaml
    except ImportError:
        print("Error: PyYAML not installed. Run: pip install pyyaml", file=sys.stderr)
        sys.exit(1)

    path = Path(config_path)
    if not path.exists():
        print(f"Error: config file not found: {config_path}", file=sys.stderr)
        sys.exit(1)

    with open(path) as f:
        config = yaml.safe_load(f)

    if not config:
        print(f"Error: config file is empty: {config_path}", file=sys.stderr)
        sys.exit(1)

    return config


def _build_record(caller: dict, defaults: dict) -> dict:
    """Merge caller config with defaults to produce a Firestore document."""
    return {
        "identity":        caller["identity"],
        "tenant_id":       caller["tenant"],
        "display_name":    caller.get("display_name", ""),
        "enabled":         caller.get("enabled", True),
        "allowed_models":  caller.get("allowed_models", defaults.get("allowed_models", ["gemini-3.6-flash"])),
        "fallback_models": caller.get("fallback_models", defaults.get("fallback_models", [])),
        "rate_limit_rpm":  caller.get("rate_limit_rpm", defaults.get("rate_limit_rpm", 20)),
        "rate_limit_tpm":  caller.get("rate_limit_tpm", defaults.get("rate_limit_tpm", 100000)),
        "custom_labels":   caller.get("labels", {}),
    }


def _records_equal(existing: dict, new: dict) -> bool:
    """Compare only the fields we manage — ignore created_at."""
    fields = ["identity", "tenant_id", "display_name", "enabled",
              "allowed_models", "fallback_models", "rate_limit_rpm", "rate_limit_tpm",
              "custom_labels"]
    for f in fields:
        if existing.get(f) != new.get(f):
            return False
    return True


def main():
    # Default config path: repo root / gateway-config.yaml
    # When called from infra/ via terraform local-exec, __file__ is scripts/apply_config.py
    script_dir = Path(__file__).parent
    default_config = script_dir.parent / "gateway-config.yaml"

    parser = argparse.ArgumentParser(
        description="Sync gateway-config.yaml to the Firestore identity registry"
    )
    parser.add_argument("--project",  required=True, help="GCP project ID")
    parser.add_argument("--config",   default=str(default_config), help="Path to gateway-config.yaml")
    parser.add_argument("--database", default="(default)",         help="Firestore database name")
    parser.add_argument("--dry-run",  action="store_true",         help="Preview changes, do not write")
    parser.add_argument("--prune",    action="store_true",         help="Remove callers not in config")
    args = parser.parse_args()

    config  = _load_config(args.config)
    defaults = config.get("defaults", {})
    callers  = config.get("callers", [])

    if not callers:
        print("No callers defined in config. Nothing to do.")
        return

    # Validate required fields
    for i, c in enumerate(callers):
        if not c.get("identity"):
            print(f"Error: caller[{i}] is missing required field 'identity'", file=sys.stderr)
            sys.exit(1)
        if not c.get("tenant"):
            print(f"Error: caller '{c['identity']}' is missing required field 'tenant'", file=sys.stderr)
            sys.exit(1)

    try:
        from google.cloud import firestore
    except ImportError:
        print("Error: google-cloud-firestore not installed.\n"
              "Run: pip install google-cloud-firestore", file=sys.stderr)
        sys.exit(1)

    db = firestore.Client(project=args.project, database=args.database)
    col = db.collection("identities")

    # Build desired state
    desired: dict[str, dict] = {}
    for caller in callers:
        doc_id = _safe_id(caller["identity"])
        desired[doc_id] = _build_record(caller, defaults)

    # Read existing state
    existing: dict[str, dict] = {}
    for doc in col.stream():
        existing[doc.id] = doc.to_dict()

    # Compute diff
    added    = []
    updated  = []
    unchanged = []

    now = datetime.now(timezone.utc).isoformat()

    for doc_id, record in desired.items():
        if doc_id not in existing:
            added.append((doc_id, record))
        elif not _records_equal(existing[doc_id], record):
            updated.append((doc_id, record))
        else:
            unchanged.append(doc_id)

    pruned = []
    if args.prune:
        for doc_id in existing:
            if doc_id not in desired:
                pruned.append(doc_id)

    # Print plan
    mode = "[DRY RUN] " if args.dry_run else ""
    print(f"\n{mode}Gateway config sync — {args.config}")
    print(f"  Callers in config : {len(desired)}")
    print(f"  Already in sync   : {len(unchanged)}")
    print(f"  To add            : {len(added)}")
    print(f"  To update         : {len(updated)}")
    if args.prune:
        print(f"  To prune          : {len(pruned)}")
    print()

    for doc_id, record in added:
        print(f"  + {record['identity']}  (tenant: {record['tenant_id']})")
        if not args.dry_run:
            record["created_at"] = now
            col.document(doc_id).set(record)

    for doc_id, record in updated:
        print(f"  ~ {record['identity']}  (tenant: {record['tenant_id']})")
        if not args.dry_run:
            record["updated_at"] = now
            col.document(doc_id).set(record)

    for doc_id in pruned:
        identity = existing[doc_id].get("identity", doc_id)
        print(f"  - {identity}  (pruned — not in config)")
        if not args.dry_run:
            col.document(doc_id).delete()

    if args.dry_run:
        print("\nDry run complete. No changes written.")
    else:
        total = len(added) + len(updated) + len(pruned)
        if total == 0:
            print("  Everything already in sync.")
        else:
            print(f"\nDone. {len(added)} added, {len(updated)} updated, {len(pruned)} pruned.")
        print("Changes take effect within 60 seconds (identity cache TTL).\n")


if __name__ == "__main__":
    main()
