#!/usr/bin/env python3
"""Seed the Firestore identity registry with IAP-authenticated caller records.

Usage:
    python scripts/seed_identities.py \
        --project my-gcp-project \
        --identity alice@acme-corp.com \
        --tenant acme-corp \
        --models "gemini-2.5-pro,claude-sonnet-4-6" \
        --rpm 200 \
        --tpm 1000000 \
        --labels '{"env":"prod","cost_center":"CC-001","team":"search"}'

For machine-to-machine SaaS apps, use the service account email as --identity:
    --identity my-saas-app@my-project.iam.gserviceaccount.com

Document ID in Firestore: URL-safe encoding of the IAP email.
"""

import argparse
import json
import sys
from datetime import datetime, timezone


def _safe_id(email: str) -> str:
    return email.replace("@", "_at_").replace(".", "_")


def main():
    parser = argparse.ArgumentParser(
        description="Provision IAP identities in the ISV Gateway Firestore registry"
    )
    parser.add_argument("--project", required=True, help="GCP project ID")
    parser.add_argument("--identity", required=True,
                        help="IAP email (user@domain.com or service-account@project.iam.gserviceaccount.com)")
    parser.add_argument("--tenant", required=True, help="Tenant/organisation identifier")
    parser.add_argument("--models", default="gemini-2.5-pro,gemini-2.5-flash",
                        help="Comma-separated list of allowed model IDs")
    parser.add_argument("--rpm", type=int, default=100, help="Requests per minute limit")
    parser.add_argument("--tpm", type=int, default=500000, help="Tokens per minute limit")
    parser.add_argument("--labels", default="{}",
                        help="JSON object of custom labels (env, cost_center, team, ...)")
    parser.add_argument("--enabled", default="true",
                        help="Whether the identity is active (true/false)")
    parser.add_argument("--database", default="(default)", help="Firestore database name")
    parser.add_argument("--dry-run", action="store_true",
                        help="Print the record without writing to Firestore")
    args = parser.parse_args()

    try:
        custom_labels = json.loads(args.labels)
    except json.JSONDecodeError as e:
        print(f"Error: --labels must be valid JSON: {e}", file=sys.stderr)
        sys.exit(1)

    allowed_models = [m.strip() for m in args.models.split(",") if m.strip()]

    record = {
        "identity": args.identity,
        "tenant_id": args.tenant,
        "enabled": args.enabled.lower() == "true",
        "allowed_models": allowed_models,
        "rate_limit_rpm": args.rpm,
        "rate_limit_tpm": args.tpm,
        "custom_labels": custom_labels,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }

    doc_id = _safe_id(args.identity)

    if args.dry_run:
        print(f"[DRY RUN] Would write to identities/{doc_id}:")
        print(json.dumps(record, indent=2))
        return

    try:
        from google.cloud import firestore
        db = firestore.Client(project=args.project, database=args.database)
        db.collection("identities").document(doc_id).set(record)
        print(f"✓ Identity provisioned: identities/{doc_id}")
        print(f"  Tenant:   {args.tenant}")
        print(f"  Models:   {', '.join(allowed_models)}")
        print(f"  RPM:      {args.rpm}")
        print(f"  TPM:      {args.tpm}")
        print(f"  Labels:   {custom_labels}")
    except ImportError:
        print("Error: google-cloud-firestore not installed. Run: pip install google-cloud-firestore",
              file=sys.stderr)
        sys.exit(1)
    except Exception as e:
        print(f"Error writing to Firestore: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
