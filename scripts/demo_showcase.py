#!/usr/bin/env python3
"""Model Router governance + routing showcase — terminal demo against a deployed gateway.

Walks through the features an ADK agent conversation can't naturally surface:
explicit vs. auto model routing, wire-format compatibility, and the
governance guardrails (model allow-lists, rate limits, quota fallback) that
make this a multi-tenant gateway rather than a single-app proxy.

Usage:
    python3 scripts/demo_showcase.py --gateway-url http://GATEWAY_IP \\
        --audience http://GATEWAY_IP \\
        --impersonate-service-account showcase-user@PROJECT.iam.gserviceaccount.com

The caller identity must already be seeded in gateway-config.yaml / Firestore
(see the "Governance showcase caller" entry) — this script authenticates as
that identity via OIDC ID token, impersonating the service account if given.
"""

import argparse
import concurrent.futures
import json
import sys
import time

import requests


def _section(title: str) -> None:
    print(f"\n{'=' * 78}\n  {_section.index}. {title}\n{'=' * 78}")
    _section.index += 1


_section.index = 1


def _get_id_token(audience: str, impersonate_sa: str | None) -> str:
    from google.auth.transport.requests import Request

    auth_request = Request()
    if impersonate_sa:
        from google.auth import impersonated_credentials, default as google_auth_default
        from google.auth.impersonated_credentials import IDTokenCredentials

        source_creds, _ = google_auth_default()
        target_creds = impersonated_credentials.Credentials(
            source_credentials=source_creds,
            target_principal=impersonate_sa,
            target_scopes=["https://www.googleapis.com/auth/cloud-platform"],
            lifetime=3600,
        )
        id_creds = IDTokenCredentials(target_creds, target_audience=audience, include_email=True)
        id_creds.refresh(auth_request)
        return id_creds.token

    from google.oauth2 import id_token as id_token_module

    return id_token_module.fetch_id_token(auth_request, audience)


class Client:
    def __init__(self, gateway_url: str, token: str):
        self.gateway_url = gateway_url.rstrip("/")
        self.headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    def post(self, path: str, payload: dict, timeout: int = 45) -> requests.Response:
        return requests.post(f"{self.gateway_url}{path}", json=payload, headers=self.headers, timeout=timeout)


def _print_openai_result(resp: requests.Response) -> None:
    if resp.status_code != 200:
        print(f"  status={resp.status_code}  body={resp.text[:300]}")
        return
    data = resp.json()
    telemetry = data.get("telemetry", {})
    usage = data.get("usage", {})
    content = data["choices"][0]["message"]["content"]
    print(f"  status=200")
    print(f"  intent={telemetry.get('intent')}  selected_model={telemetry.get('selected_model')}"
          f"  fallback_triggered={telemetry.get('fallback_triggered')}")
    print(f"  tokens={usage.get('total_tokens')}  cost_est_usd={telemetry.get('cost_est_usd')}")
    print(f"  response: {content[:160]!r}")


def demo_auto_routing(client: Client) -> None:
    _section("Auto-routing — intent classification picks the model")

    print("\n-> CODE prompt (expect claude-sonnet-5)")
    resp = client.post("/v1/chat/completions", {
        "messages": [{"role": "user", "content": "Write a Python function to reverse a linked list."}],
    })
    _print_openai_result(resp)

    print("\n-> GENERAL prompt (expect gemini-3.6-flash)")
    resp = client.post("/v1/chat/completions", {
        "messages": [{"role": "user", "content": "What is the capital of Japan?"}],
    })
    _print_openai_result(resp)


def demo_explicit_override(client: Client) -> None:
    _section("Explicit model override — caller names the model")
    resp = client.post("/v1/chat/completions", {
        "model": "gemini-3.6-flash",
        "messages": [{"role": "user", "content": "Say hello in one sentence."}],
    })
    _print_openai_result(resp)


def demo_model_not_allowed(client: Client) -> None:
    _section("Governance — model not in this identity's allow-list -> 403")
    resp = client.post("/v1/chat/completions", {
        "model": "claude-opus-5",
        "messages": [{"role": "user", "content": "Say hello."}],
    })
    print(f"  status={resp.status_code}  body={resp.text[:200]}")
    if resp.status_code == 403:
        print("  Denied as expected — claude-opus-5 is not in this identity's allow-list.")


def demo_rate_limit(client: Client, burst: int) -> None:
    _section(f"Governance — rate limit enforcement (burst of {burst} concurrent requests)")

    # Fired concurrently, not in sequence: the limiter counts requests per tenant
    # per calendar minute, and a sequential burst takes ~2s per call, so it spreads
    # across two windows and a burst larger than the rpm can still never trip it.
    #
    # The requests name a model explicitly (skipping the classifier round-trip) and
    # cap max_tokens, so each call is fast — only the status code matters here.
    # Concurrency is bounded well below the burst size: firing all 30 at once
    # saturates the Cloud Run instance and the calls time out before the limiter
    # can answer, which looks like an outage rather than a governance decision.
    def _fire(i: int):
        try:
            return i, client.post("/v1/chat/completions", {
                "model": "gemini-3.6-flash",
                "messages": [{"role": "user", "content": "ping"}],
                "max_tokens": 16,
            }, timeout=60).status_code
        except requests.RequestException as exc:
            return i, f"error: {type(exc).__name__}"

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        results = sorted(pool.map(_fire, range(burst)))

    allowed = sum(1 for _, s in results if s == 200)
    limited = sum(1 for _, s in results if s == 429)
    for i, status in results:
        print(f"  request {i + 1}/{burst}: {'429 RATE LIMITED' if status == 429 else status}")

    print(f"\n  {allowed} allowed, {limited} rate limited.")
    if limited:
        print("  The gateway enforced this tenant's per-minute budget — excess callers get a"
              " 429 instead of an uncontrolled Vertex AI bill.")
    else:
        print("  (rate limit not hit — identity's rpm may be higher than this burst)")


def demo_wire_formats(client: Client) -> None:
    _section("Wire-format compatibility — same gateway, two SDK formats")

    print("\n-> OpenAI format (/v1/chat/completions)")
    resp = client.post("/v1/chat/completions", {
        "messages": [{"role": "user", "content": "Say hi in exactly three words."}],
    })
    _print_openai_result(resp)

    print("\n-> Anthropic format (/v1/messages)")
    resp = client.post("/v1/messages", {
        "model": "gemini-3.6-flash",
        "messages": [{"role": "user", "content": "Say hi in exactly three words."}],
        # Generous on purpose: current Gemini and Claude models spend part of the
        # budget on thinking tokens before emitting any answer, so a tight
        # max_tokens truncates (or empties) the visible reply.
        "max_tokens": 1024,
    })
    if resp.status_code != 200:
        print(f"  status={resp.status_code}  body={resp.text[:300]}")
    else:
        data = resp.json()
        text = data["content"][0]["text"]
        print(f"  status=200  type={data.get('type')}  stop_reason={data.get('stop_reason')}"
              f"  usage={data.get('usage')}")
        print(f"  response={text[:160]!r}")


def demo_quota_fallback(client: Client) -> None:
    _section("Transparent quota fallback — simulated 429 walks the fallback chain")
    resp = client.post("/v1/chat/completions", {
        "model": "gemini-3.6-flash-quota-sim",
        "messages": [{"role": "user", "content": "Summarize why fallback chains matter for reliability."}],
    })
    _print_openai_result(resp)
    if resp.status_code == 200:
        telemetry = resp.json().get("telemetry", {})
        if telemetry.get("fallback_triggered"):
            print("  Caller requested a model hitting simulated quota exhaustion;"
                  f" gateway transparently served {telemetry.get('selected_model')} instead.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--gateway-url", required=True, help="Gateway ALB URL, e.g. http://GATEWAY_IP")
    parser.add_argument("--audience", default=None, help="OIDC audience (defaults to --gateway-url)")
    parser.add_argument("--impersonate-service-account", default=None,
                         help="Service account email to impersonate for the OIDC token (requires "
                              "roles/iam.serviceAccountTokenCreator on your ADC principal)")
    parser.add_argument("--rate-limit-burst", type=int, default=30,
                         help="Number of requests to fire concurrently in the rate-limit demo. Must "
                              "exceed the identity's remaining rpm budget for the current minute "
                              "(default: 30)")
    parser.add_argument("--sections", default="all",
                         help="Comma-separated subset to run: auto,override,denied,ratelimit,formats,fallback")
    args = parser.parse_args()

    audience = args.audience or args.gateway_url
    print(f"Model Router — Governance & Routing Showcase")
    print(f"  Gateway:  {args.gateway_url}")
    print(f"  Audience: {audience}")
    print(f"  Identity: {args.impersonate_service_account or '(ambient ADC)'}")

    try:
        token = _get_id_token(audience, args.impersonate_service_account)
    except Exception as exc:
        print(f"\nERROR: failed to obtain OIDC ID token: {exc}", file=sys.stderr)
        return 1

    client = Client(args.gateway_url, token)

    # "ratelimit" runs last on purpose: the burst exhausts the identity's
    # per-minute budget, so any section after it would only ever see 429s.
    sections = args.sections.split(",") if args.sections != "all" else [
        "auto", "override", "denied", "formats", "fallback", "ratelimit",
    ]

    dispatch = {
        "auto": lambda: demo_auto_routing(client),
        "override": lambda: demo_explicit_override(client),
        "denied": lambda: demo_model_not_allowed(client),
        "ratelimit": lambda: demo_rate_limit(client, args.rate_limit_burst),
        "formats": lambda: demo_wire_formats(client),
        "fallback": lambda: demo_quota_fallback(client),
    }

    for name in sections:
        fn = dispatch.get(name.strip())
        if not fn:
            print(f"Unknown section: {name}", file=sys.stderr)
            continue
        fn()
        time.sleep(1)

    print(f"\n{'=' * 78}")
    print("Done. Query BigQuery for the chargeback trail:")
    print("  SELECT timestamp, jsonPayload.identity, jsonPayload.tenant_id, jsonPayload.intent,")
    print("         jsonPayload.model, jsonPayload.total_tokens, jsonPayload.cost_center")
    print("  FROM `PROJECT.ai_gateway.ai_gateway_chargeback`")
    print("  WHERE DATE(timestamp) = CURRENT_DATE() ORDER BY timestamp DESC")
    return 0


if __name__ == "__main__":
    sys.exit(main())
