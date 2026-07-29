#!/usr/bin/env python3
"""Simulate an upstream AI application or Google ADK agent calling Model Router.

Supports:
  - Mock mode (default): Passes mock service account identities in the Authorization header.
  - Live mode: Fetches a live Google-signed OIDC ID token and passes it in the Authorization header.
  - Three format options: OpenAI, Anthropic, and Vertex AI formats.

Usage:
    # Run a mock simulation using an agent's mock service account
    python3 scripts/simulate_upstream.py \
        --url http://localhost:8080 \
        --mode mock \
        --identity agent-workflow@YOUR_PROJECT.iam.gserviceaccount.com

    # Run a live OIDC token verification simulation (requires GCP environment)
    python3 scripts/simulate_upstream.py \
        --url https://your-modelrouter-cloudrun-url \
        --mode live \
        --audience https://your-modelrouter-cloudrun-url
"""

import argparse
import json
import os
import sys
import requests

def get_live_id_token(audience: str) -> str:
    """Fetch a live Google OIDC ID token for the specified audience."""
    try:
        import google.auth
        from google.auth.transport.requests import Request
        from google.oauth2 import id_token as id_token_module

        print(f"Attempting to fetch Google OIDC token for audience: {audience}...")
        auth_request = Request()
        token = id_token_module.fetch_id_token(auth_request, audience)
        print("Successfully obtained Google OIDC token.")
        return token
    except ImportError:
        print("Error: google-auth library is missing. Install with: pip install google-auth", file=sys.stderr)
        sys.exit(1)
    except Exception as exc:
        print(f"Error fetching Application Default Credentials ID Token: {exc}", file=sys.stderr)
        print("Please ensure you have run: gcloud auth application-default login", file=sys.stderr)
        sys.exit(1)

def build_payload(fmt: str, prompt: str, model: str | None) -> tuple[str, dict]:
    """Construct request payload and return URL path suffix and request body."""
    if fmt == "anthropic":
        path = "/v1/messages"
        body = {
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": 1024
        }
        if model:
            body["model"] = model
    elif fmt == "vertex":
        # Simulate standard Vertex AI endpoint path format
        model_name = model or "gemini-3.6-flash"
        path = f"/v1/projects/simulated-project/locations/us-central1/publishers/google/models/{model_name}:generateContent"
        body = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}]
        }
    else: # openai / default
        path = "/v1/chat/completions"
        body = {
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": 1024
        }
        if model:
            body["model"] = model
    return path, body

def main():
    parser = argparse.ArgumentParser(
        description="Simulate an upstream AI app or Google ADK agent calling Model Router."
    )
    parser.add_argument("--url", default="http://localhost:8080", help="Model Router base endpoint URL")
    parser.add_argument("--mode", choices=["mock", "live"], default="mock", help="Authentication simulation mode")
    parser.add_argument("--identity", default="agent-workflow@YOUR_PROJECT.iam.gserviceaccount.com", help="Email of the service account to simulate (mock mode)")
    parser.add_argument("--audience", help="Target audience for the live Google ID Token (live mode)")
    parser.add_argument("--format", choices=["openai", "anthropic", "vertex"], default="openai", help="API request payload wire format")
    parser.add_argument("--model", help="Explicit model to request (optional, otherwise routed automatically)")
    parser.add_argument("--prompt", default="Explain quantum computing in one sentence.", help="The prompt to send")
    args = parser.parse_args()

    # Build Headers
    headers = {
        "Content-Type": "application/json"
    }

    if args.mode == "live":
        audience = args.audience or args.url
        token = get_live_id_token(audience)
        headers["Authorization"] = f"Bearer {token}"
    else:
        # Mock mode: set authorization header with mock identity email as token
        headers["Authorization"] = f"Bearer {args.identity}"
        # Set skip flag to bypass full signature checks in local testing/simulation
        os.environ["SKIP_IAP_VERIFICATION"] = "true"

    # Build payload
    path_suffix, body = build_payload(args.format, args.prompt, args.model)
    target_url = f"{args.url.rstrip('/')}{path_suffix}"

    print(f"\n--- Simulated Upstream Agent Request ---")
    print(f"Target URL: {target_url}")
    print(f"Wire Format: {args.format.upper()}")
    print(f"Using headers: { {k: v if k != 'Authorization' else 'Bearer [TOKEN]' for k, v in headers.items()} }")
    print(f"Request Body: {json.dumps(body, indent=2)}")

    try:
        response = requests.post(target_url, json=body, headers=headers)
        print(f"\n--- Simulated Response (Status: {response.status_code}) ---")
        try:
            print(json.dumps(response.json(), indent=2))
        except json.JSONDecodeError:
            print(response.text)
    except Exception as exc:
        print(f"Error calling Model Router: {exc}", file=sys.stderr)
        sys.exit(1)

if __name__ == "__main__":
    main()
