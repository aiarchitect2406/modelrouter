#!/usr/bin/env python3
"""AI Gateway — Usage Log Query CLI

Query AI Gateway usage logs from BigQuery.

Commands:
    summary     Token and request totals grouped by caller or model
    top         Top N callers by token usage
    tail        Most recent requests (live tail-like view)
    sql         Run a custom SELECT query

Examples:
    # Today's usage summary by caller
    python scripts/query_usage.py summary --project my-project

    # Usage for a specific tenant this week
    python scripts/query_usage.py summary --project my-project \\
        --tenant search-team --days 7

    # Top 10 callers by token usage this month
    python scripts/query_usage.py top --project my-project --days 30 --limit 10

    # Last 20 requests
    python scripts/query_usage.py tail --project my-project --limit 20

    # Custom query (use {table} as placeholder)
    python scripts/query_usage.py sql --project my-project \\
        --query "SELECT model, COUNT(*) as requests FROM {table} WHERE DATE(timestamp) = CURRENT_DATE() GROUP BY model"

Authentication:
    Uses Application Default Credentials. Run:
        gcloud auth application-default login
"""

import argparse
import json
import os
import sys


# The view Terraform creates over the log sink's own table. NOT ai_gateway.usage_events
# — that one is a schema reference and stays permanently empty, because a BigQuery log
# sink always writes to a table it names after the log, in the raw jsonPayload shape.
# The view flattens that back into these column names.
DEFAULT_TABLE = "{project}.ai_gateway.usage_events_view"


def _get_client(project: str):
    try:
        from google.cloud import bigquery
        return bigquery.Client(project=project)
    except ImportError:
        print("Error: google-cloud-bigquery not installed.", file=sys.stderr)
        print("  Run: pip install google-cloud-bigquery", file=sys.stderr)
        sys.exit(1)


def _run_query(client, sql: str):
    try:
        results = list(client.query(sql).result())
        return [dict(r) for r in results]
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)


def _print_table(rows: list[dict]):
    if not rows:
        print("No results.")
        return
    keys = list(rows[0].keys())
    widths = {k: max(len(k), max(len(str(r.get(k, ""))) for r in rows)) for k in keys}
    header = "  ".join(k.upper().ljust(widths[k]) for k in keys)
    sep = "  ".join("-" * widths[k] for k in keys)
    print(header)
    print(sep)
    for r in rows:
        print("  ".join(str(r.get(k, "")).ljust(widths[k]) for k in keys))
    print(f"\n{len(rows)} row(s)")


def cmd_summary(args):
    table = args.table.format(project=args.project)
    group_by = "tenant_id" if args.by == "tenant" else ("model" if args.by == "model" else "identity")

    where = [f"DATE(timestamp) >= DATE_SUB(CURRENT_DATE(), INTERVAL {args.days} DAY)"]
    if args.tenant:
        where.append(f"tenant_id = '{args.tenant}'")
    if args.model:
        where.append(f"model = '{args.model}'")
    where_clause = "WHERE " + " AND ".join(where)

    sql = f"""
SELECT
    {group_by},
    COUNT(*) AS requests,
    SUM(total_tokens) AS total_tokens,
    SUM(input_tokens) AS input_tokens,
    SUM(output_tokens) AS output_tokens
FROM `{table}`
{where_clause}
GROUP BY {group_by}
ORDER BY total_tokens DESC
LIMIT {args.limit}
"""
    client = _get_client(args.project)
    rows = _run_query(client, sql)

    if args.json:
        print(json.dumps(rows, indent=2, default=str))
    else:
        period = f"last {args.days} day(s)"
        print(f"\nUsage summary — {period} — grouped by {group_by}\n")
        _print_table(rows)


def cmd_top(args):
    table = args.table.format(project=args.project)
    where = [f"DATE(timestamp) >= DATE_SUB(CURRENT_DATE(), INTERVAL {args.days} DAY)"]
    if args.tenant:
        where.append(f"tenant_id = '{args.tenant}'")
    where_clause = "WHERE " + " AND ".join(where)

    sql = f"""
SELECT
    identity,
    tenant_id,
    COUNT(*) AS requests,
    SUM(total_tokens) AS total_tokens,
    ROUND(SUM(total_tokens) / COUNT(*), 0) AS avg_tokens_per_req
FROM `{table}`
{where_clause}
GROUP BY identity, tenant_id
ORDER BY total_tokens DESC
LIMIT {args.limit}
"""
    client = _get_client(args.project)
    rows = _run_query(client, sql)

    if args.json:
        print(json.dumps(rows, indent=2, default=str))
    else:
        print(f"\nTop {args.limit} callers by token usage — last {args.days} day(s)\n")
        _print_table(rows)


def cmd_tail(args):
    table = args.table.format(project=args.project)
    where = []
    if args.tenant:
        where.append(f"tenant_id = '{args.tenant}'")
    if args.identity:
        where.append(f"identity = '{args.identity}'")
    where_clause = ("WHERE " + " AND ".join(where)) if where else ""

    sql = f"""
SELECT
    FORMAT_TIMESTAMP('%Y-%m-%d %H:%M:%S', timestamp) AS time,
    identity,
    model,
    intent,
    total_tokens,
    input_tokens,
    output_tokens
FROM `{table}`
{where_clause}
ORDER BY timestamp DESC
LIMIT {args.limit}
"""
    client = _get_client(args.project)
    rows = _run_query(client, sql)

    if args.json:
        print(json.dumps(rows, indent=2, default=str))
    else:
        print(f"\nLast {args.limit} requests\n")
        _print_table(rows)


def cmd_sql(args):
    table = args.table.format(project=args.project)
    sql = args.query.replace("{table}", f"`{table}`").replace("{TABLE}", f"`{table}`")

    if not sql.strip().upper().startswith("SELECT"):
        print("Error: only SELECT queries are allowed.", file=sys.stderr)
        sys.exit(1)

    client = _get_client(args.project)
    rows = _run_query(client, sql)

    if args.json:
        print(json.dumps(rows, indent=2, default=str))
    else:
        _print_table(rows)


# ── Argument parser ───────────────────────────────────────────────────────────

def build_parser():
    parser = argparse.ArgumentParser(
        prog="query_usage.py",
        description="AI Gateway — query usage logs from BigQuery",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )

    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument("--project", default=os.environ.get("GOOGLE_CLOUD_PROJECT", ""),
                        required=not os.environ.get("GOOGLE_CLOUD_PROJECT"),
                        help="GCP project ID (or set GOOGLE_CLOUD_PROJECT env var)")
    shared.add_argument("--table", default=DEFAULT_TABLE,
                        help="BigQuery table (default: PROJECT.ai_gateway.usage_events)")
    shared.add_argument("--json", action="store_true", help="Output raw JSON")

    sub = parser.add_subparsers(dest="command", metavar="COMMAND")
    sub.required = True

    # summary
    p = sub.add_parser("summary", parents=[shared],
                       help="Token and request totals grouped by caller, tenant, or model")
    p.add_argument("--by", choices=["caller", "tenant", "model"], default="caller",
                   help="Group results by (default: caller)")
    p.add_argument("--days", type=int, default=1, help="Number of days to look back (default: 1)")
    p.add_argument("--tenant", default="", help="Filter by tenant")
    p.add_argument("--model", default="", help="Filter by model ID")
    p.add_argument("--limit", type=int, default=50, help="Max rows to return (default: 50)")

    # top
    p = sub.add_parser("top", parents=[shared],
                       help="Top N callers by token usage")
    p.add_argument("--days", type=int, default=30, help="Number of days to look back (default: 30)")
    p.add_argument("--limit", type=int, default=10, help="Number of callers to show (default: 10)")
    p.add_argument("--tenant", default="", help="Filter by tenant")

    # tail
    p = sub.add_parser("tail", parents=[shared],
                       help="Most recent requests")
    p.add_argument("--limit", type=int, default=20, help="Number of rows to show (default: 20)")
    p.add_argument("--tenant", default="", help="Filter by tenant")
    p.add_argument("--identity", default="", help="Filter by specific caller identity")

    # sql
    p = sub.add_parser("sql", parents=[shared],
                       help="Run a custom SELECT query (use {table} as placeholder)")
    p.add_argument("--query", required=True, help="SQL SELECT query")

    return parser


def main():
    parser = build_parser()
    args = parser.parse_args()
    args.table = args.table.replace("{project}", args.project)

    commands = {
        "summary": cmd_summary,
        "top":     cmd_top,
        "tail":    cmd_tail,
        "sql":     cmd_sql,
    }
    commands[args.command](args)


if __name__ == "__main__":
    main()
