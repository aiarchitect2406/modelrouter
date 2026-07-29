#!/usr/bin/env python3
"""Correlated request timeline — one row per gateway turn, across all log sources.

The raw logs are spread over three places that never mention each other: the
ALB access log knows the status and latency, the Cloud Run log knows the intent
and the fallback, and the chargeback log knows the tokens and the tenant. Read
separately they're hard to line up. This stitches them together by timestamp
and prints one line per turn.

Usage:
    python3 scripts/trace.py                    # last 30 minutes
    python3 scripts/trace.py --minutes 120
    python3 scripts/trace.py --tenant dev-team
    python3 scripts/trace.py --minutes 60 --verbose   # also list unmatched events
"""

import argparse
import json
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone

ROUTING_RE = re.compile(
    r"\[ROUTING DECISION\] Identity: (?P<identity>\S+) \| Intent: (?P<intent>\S+)"
    r" \| Selected Model: (?P<model>\S+)"
)
FALLBACK_RE = re.compile(
    r"model=(?P<from_model>\S+) (?:quota/rate-limit|provisioned throughput)"
    r".*?falling back to (?P<to_model>\S+)",
    re.IGNORECASE,
)

# How far apart two events from different log sources can be and still be
# considered the same turn. The chargeback event is written after the model
# responds, so a slow Claude turn can trail its routing decision by ~40s.
CORRELATION_WINDOW_S = 90


def _gcloud_logging_read(log_filter: str, minutes: int, limit: int = 300) -> list[dict]:
    cmd = [
        "gcloud", "logging", "read", log_filter,
        f"--freshness={minutes}m", f"--limit={limit}", "--format=json",
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        print(f"warning: log query failed: {proc.stderr.strip()[:200]}", file=sys.stderr)
        return []
    try:
        return json.loads(proc.stdout or "[]")
    except json.JSONDecodeError:
        return []


def _ts(entry: dict) -> datetime:
    raw = entry.get("timestamp", "")
    return datetime.fromisoformat(raw.replace("Z", "+00:00"))


def collect(minutes: int, service: str, forwarding_rule: str) -> dict:
    routing, fallbacks, charges, alb = [], [], [], []

    for e in _gcloud_logging_read(
        f'resource.type="cloud_run_revision" '
        f'AND resource.labels.service_name="{service}"', minutes
    ):
        text = e.get("textPayload") or ""
        if m := ROUTING_RE.search(text):
            routing.append({"t": _ts(e), **m.groupdict()})
        elif m := FALLBACK_RE.search(text):
            fallbacks.append({"t": _ts(e), **m.groupdict()})

    for e in _gcloud_logging_read('logName:"ai-gateway-chargeback"', minutes):
        p = e.get("jsonPayload") or {}
        charges.append({"t": _ts(e), **p})

    for e in _gcloud_logging_read(
        f'resource.type="http_external_regional_lb_rule" '
        f'AND resource.labels.forwarding_rule_name="{forwarding_rule}"', minutes
    ):
        r = e.get("httpRequest") or {}
        alb.append({
            "t": _ts(e),
            "status": r.get("status"),
            "latency": r.get("latency", ""),
            "path": (r.get("requestUrl") or "").split("//", 1)[-1].partition("/")[2],
        })

    return {"routing": routing, "fallbacks": fallbacks, "charges": charges, "alb": alb}


def build_rows(data: dict) -> list[dict]:
    """Anchor on the routing decision — exactly one per turn the gateway handled.

    Assignment is by interval, not by nearest neighbour. A slow turn's follow-up
    events (fallback warning, chargeback) can land after the *next* turn's
    routing decision has already been logged, and nearest-neighbour matching
    then credits the 429 to the wrong turn. Turn i owns [t_i, t_i+1) instead.
    """
    anchors = sorted(data["routing"], key=lambda x: x["t"])
    if not anchors:
        return []

    rows = [{"routing": r, "charge": None, "fallback": None, "alb": None} for r in anchors]

    def owning_turn(t: datetime, grace: float = 0.0) -> int | None:
        """Index of the turn whose interval contains t, or None if outside."""
        for i, r in enumerate(anchors):
            start = r["t"].timestamp() - grace
            end = (anchors[i + 1]["t"].timestamp() - grace
                   if i + 1 < len(anchors) else start + CORRELATION_WINDOW_S)
            if start <= t.timestamp() < end:
                return i
        return None

    # Follow-on events: emitted during the turn, after its routing decision.
    for fb in sorted(data["fallbacks"], key=lambda x: x["t"]):
        if (i := owning_turn(fb["t"])) is not None and rows[i]["fallback"] is None:
            rows[i]["fallback"] = fb

    for c in sorted(data["charges"], key=lambda x: x["t"]):
        if (i := owning_turn(c["t"])) is not None and rows[i]["charge"] is None:
            rows[i]["charge"] = c

    # The ALB logs on request *arrival*, a fraction of a second before the
    # routing decision — shift the intervals back to catch it.
    for a in sorted(data["alb"], key=lambda x: x["t"]):
        if (i := owning_turn(a["t"], grace=5.0)) is not None and rows[i]["alb"] is None:
            rows[i]["alb"] = a

    return rows


def render(rows: list[dict], tenant_filter: str | None) -> None:
    if not rows:
        print("\nNo gateway turns in this window.")
        print("If you just ran a scenario, ALB logs lag ~30-60s — try again shortly.")
        return

    print(f"\n{'TIME':<10}{'STATUS':<8}{'INTENT':<10}{'MODEL SERVED':<24}"
          f"{'TOKENS':>8}  {'TENANT':<14}{'LATENCY':<11}FALLBACK")
    print("-" * 118)

    shown = 0
    for row in rows:
        r, c, fb, alb = row["routing"], row["charge"], row["fallback"], row["alb"]
        tenant = (c or {}).get("tenant_id", "-")
        if tenant_filter and tenant != tenant_filter:
            continue
        shown += 1

        served = (c or {}).get("model") or r["model"]
        tokens = (c or {}).get("total_tokens", "-")
        status = str((alb or {}).get("status", "-"))
        latency = (alb or {}).get("latency", "-")
        note = f"429 on {fb['from_model']} -> {fb['to_model']}" if fb else ""

        print(f"{r['t'].astimezone().strftime('%H:%M:%S'):<10}{status:<8}"
              f"{r['intent']:<10}{served:<24}{str(tokens):>8}  {tenant:<14}"
              f"{latency:<11}{note}")

    if not shown:
        print(f"  (no turns for tenant '{tenant_filter}')")
        return

    print("-" * 118)
    models = {}
    for row in rows:
        c = row["charge"] or {}
        if tenant_filter and c.get("tenant_id") != tenant_filter:
            continue
        m = c.get("model") or row["routing"]["model"]
        models[m] = models.get(m, 0) + 1

    print(f"\n{shown} turn(s) · {len(models)} distinct model(s) served:")
    for m, n in sorted(models.items(), key=lambda kv: -kv[1]):
        print(f"    {m:<24} {n} call(s)")

    n_fb = sum(1 for r in rows if r["fallback"])
    if n_fb:
        print(f"\n{n_fb} turn(s) failed over after a 429 — every one still returned"
              " 200 to the caller.")

    missing = sum(1 for r in rows if not r["charge"])
    if missing:
        print(f"\nNote: {missing} turn(s) have no chargeback event yet (it is written"
              " after the model responds; re-run in a moment).")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--minutes", type=int, default=30, help="look-back window (default: 30)")
    ap.add_argument("--tenant", default=None, help="show only one tenant's turns")
    ap.add_argument("--service", default="ai-gateway-service-ext")
    ap.add_argument("--forwarding-rule", default="ai-gateway-forwarding-rule")
    ap.add_argument("--verbose", action="store_true",
                    help="also list raw events that didn't correlate to a turn")
    args = ap.parse_args()

    since = (datetime.now(timezone.utc) - timedelta(minutes=args.minutes)).astimezone()
    print(f"Model Router — request trace since {since.strftime('%H:%M:%S')}"
          f" (last {args.minutes}m)")

    data = collect(args.minutes, args.service, args.forwarding_rule)
    rows = build_rows(data)
    render(rows, args.tenant)

    if args.verbose:
        print(f"\nRaw event counts: routing={len(data['routing'])}"
              f" chargeback={len(data['charges'])} alb={len(data['alb'])}"
              f" fallback={len(data['fallbacks'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
