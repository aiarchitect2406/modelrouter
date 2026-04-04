# CLAUDE.md — Model Router

## What this repo is

**Model Router** is a production-ready AI model gateway for Google Cloud, built as a "Gateway in a Box" for ISVs.
It sits between upstream AI applications and Vertex AI, providing:

- Caller authentication via Google IAP (federated with Okta, Microsoft Entra ID, Google Workspace)
- Per-identity policy enforcement (allowed models, rate limits RPM+TPM, enabled/disabled)
- Automatic intent classification and model routing via Gemini 2.5 Flash Lite
- Multi-provider LLM calls (Gemini, Claude, Llama, Mistral) via the Google GenAI SDK
- OpenAI / Anthropic / Vertex AI wire format support — callers use their existing SDK unchanged
- Structured chargeback logging (Cloud Logging → BigQuery) with ISV-configurable custom labels
- Optional Model Armor content safety (RAI, PII, prompt injection, jailbreak filtering)

GitHub: https://github.com/aiarchitect2406/modelrouter

---

## Repository layout

```
service-extension/          # The only Docker image — runs all gateway logic
  http_gateway.py           # GATEWAY_MODE=http: plain HTTP server (dev/test/CI)
  service_callout.py        # GATEWAY_MODE=grpc: gRPC ext_proc server (production via ALB)
  identity_registry.py      # IAP JWT verification + Firestore identity lookup + 60s cache
  rate_limiter.py           # Abstract RateLimiter; Firestore (default) + Redis backends
  classifier.py             # Config-driven Gemini Flash Lite intent classifier
  classifier_config.yaml    # Default intents, few-shot examples, model catalog
  llm_client.py             # GenAI SDK wrapper; multi-format (OpenAI/Anthropic/Vertex) translation
  model_armor_guard.py      # Model Armor prompt+response sanitization (optional)
  chargeback.py             # Structured Cloud Logging billing events with custom labels
  requirements.txt
  Dockerfile                # Multi-stage; ENTRYPOINT switches on GATEWAY_MODE env var
  tests/                    # pytest unit tests for every module

infra/                      # Terraform — all GCP infrastructure
  main.tf                   # Root module — wires together all submodules
  variables.tf              # All input variables with descriptions
  outputs.tf
  terraform.tfvars.example  # Template — copy to terraform.tfvars, never commit real values
  modules/
    vpc/                    # VPC, subnets, proxy-only subnet, VPC connector, firewall rules
    firestore/              # Firestore native-mode DB, indexes
    memorystore/            # Redis (enable_redis=true only)
    artifact-registry/      # Docker image registry
    cloud-run/              # Reusable Cloud Run service module
    load-balancer/          # Internal ALB — NEG → service extension
    cloud-armor/            # WAF policy (external ALB + enable_cloud_armor=true only)
    model-armor/            # Model Armor template + PSC endpoint (enable_model_armor=true only)
    service-extension/      # LB Traffic Extension resource (ext_proc callout config)

tests/e2e/
  run_tests.py              # Standalone e2e test runner (no pytest dependency)
  Dockerfile

scripts/
  build_and_push.sh         # Build + push service-extension image to Artifact Registry
  seed_identities.py        # CLI to provision/update caller identities in Firestore

user-guide.md               # Full deployment and operational guide (linked from README)
README.md                   # Architecture, components, supported models, quick overview
```

---

## Architecture — two-layer auth model

```
Caller (service account / user)
  │  HTTP POST /v1/chat/completions  (or /v1/messages or /v1/.../generateContent)
  │  x-goog-iap-jwt-assertion: <IAP JWT>
  ▼
Internal ALB + IAP
  │  IAP validates identity; injects JWT; rejects unauthenticated with 401
  ▼
Service Extension (Cloud Run — gRPC ext_proc)
  │  One gRPC bidirectional stream per client request; two messages:
  │  Msg 1: REQUEST_HEADERS → identity lookup, IAP JWT verification, rate limit header check
  │  Msg 2: REQUEST_BODY   → model routing, LLM call, chargeback, ImmediateResponse(200)
  ▼
Vertex AI (Gemini / Claude / Llama / Mistral via Model Garden)
```

**Key concept — ImmediateResponse:** the service extension always short-circuits the ALB backend by returning an `ImmediateResponse`. The ALB's configured backend NEG (also the service extension, serving `GET /health`) only handles health probes. No real LLM traffic flows through the backend.

**Two gateway modes (single Docker image):**
- `GATEWAY_MODE=http` — `http_gateway.py` runs a plain HTTP server. Used for dev, CI, and e2e testing without the full ALB stack.
- `GATEWAY_MODE=grpc` — `service_callout.py` runs the gRPC ext_proc server. Used in production with the ALB Traffic Extension.

---

## Key design decisions

| Decision | Rationale |
|---|---|
| Single Docker image | `http_gateway.py` and `service_callout.py` share all business logic modules. `GATEWAY_MODE` env var switches entry point. Eliminates a separate health-backend service. |
| IAP for auth, not API keys | Enterprise-grade; federates with Okta / Microsoft Entra ID. No credentials in application code. Covers both humans and service accounts with the same mechanism. |
| IAP email as Firestore document ID | URL-safe encoded (`@` → `_at_`, `.` → `_`). Firestore lookup by the same email claim from the JWT. |
| Firestore for rate limiting (default) | Zero infra, auto-scales, ~10ms latency. Suitable for <1,000 RPM. Redis (`enable_redis=true`) for higher scale. |
| 60s in-memory identity cache | Reduces Firestore reads on hot paths. `enabled=false` check bypasses cache (always live). |
| `fail_open=true` on Traffic Extension | If the callout service is down, requests pass through. Prevents gateway outage from blocking all AI traffic. |
| `ImmediateResponse` for all real traffic | ALB backend is never reached for LLM traffic — the callout returns the full response directly. |
| Three wire formats, one internal format | OpenAI, Anthropic, Vertex AI requests are normalised to `[{"role": ..., "content": ...}]` internally, then serialised back into the caller's original format. Callers use their existing SDK with no code changes. |
| `classifier_config.yaml` GCS override | ISVs customise routing (intents, few-shot, model mappings) at runtime without a container rebuild. |

---

## Terraform feature flags

| Variable | Default | Effect |
|---|---|---|
| `iap_oauth_client_id` / `iap_oauth_client_secret` | `""` | Enable IAP on the ALB backend service |
| `identity_auto_provision` | `false` | Auto-register unknown IAP-authenticated callers with default limits |
| `enable_redis` | `false` | Use Memorystore Redis instead of Firestore for rate limiting |
| `enable_model_armor` | `false` | Enable Model Armor prompt + response sanitization |
| `model_armor_template_id` | `""` | Required when `enable_model_armor=true` |
| `create_vpc` | `true` | Create a dedicated VPC; set `false` + provide `vpc_id`/`subnet_id` to reuse |
| `direct_http_mode` | `false` | Dev/test: run as plain HTTP with public Cloud Run ingress |
| `skip_iap_verification` | `false` | Dev/test: accept plain email in IAP header, skip JWT crypto |
| `extension_timeout_seconds` | `15` | Max time for classification + LLM call in the callout |
| `classifier_config_gcs_uri` | `""` | GCS URI to override bundled `classifier_config.yaml` at runtime |

---

## Firestore identity document schema

Collection: `identities`
Document ID: IAP email (URL-safe encoded — `@` → `_at_`, `.` → `_dot_`)

```json
{
  "identity": "user@acme-corp.com",
  "tenant_id": "acme-corp",
  "enabled": true,
  "allowed_models": ["gemini-2.5-pro", "claude-sonnet-4-6"],
  "rate_limit_rpm": 100,
  "rate_limit_tpm": 500000,
  "custom_labels": { "env": "production", "team": "search", "cost_center": "CC-1234" },
  "created_at": "2026-04-04T00:00:00Z"
}
```

- `enabled=false` is always checked live (no cache bypass needed from client perspective — gateway checks on every request)
- `custom_labels` appear in every chargeback log entry and are fully ISV-defined
- Update via `scripts/seed_identities.py` or directly in Firestore Console; changes live within 60s (cache TTL)

---

## Supported models

All accessed via GenAI SDK through Vertex AI. No separate provider API keys needed.

| Provider | Gateway model ID | Vertex model ID |
|---|---|---|
| Google | `gemini-2.5-pro` | `gemini-2.5-pro` |
| Google | `gemini-2.5-flash` | `gemini-2.5-flash` |
| Google | `gemini-2.5-flash-lite` | `gemini-2.5-flash-lite` (used internally for routing) |
| Anthropic | `claude-sonnet-4-6` | `claude-sonnet-4@20250514` |
| Anthropic | `claude-opus-4-6` | `claude-opus-4@20250514` |
| Anthropic | `claude-haiku-4-5` | `claude-haiku-4-5@20251001` |
| Meta | `llama-4-maverick` | `llama-4-maverick-instruct-maas` |
| Meta | `llama-4-scout` | `llama-4-scout-instruct-maas` |
| Meta | `llama-3.3-70b` | `llama-3.3-70b-instruct-maas` |
| Mistral | `mistral-medium-3` | `mistral-medium-2505` |
| Mistral | `mistral-small-3-1` | `mistral-small-2503` |

---

## Dev / test workflow

```bash
# Run unit tests
cd service-extension
pip install -r requirements.txt
pytest tests/ -v

# Build and push image
./scripts/build_and_push.sh YOUR_PROJECT_ID us-central1

# Deploy all infra
cd infra && terraform init && terraform apply

# Provision a test caller
python scripts/seed_identities.py \
    --project YOUR_PROJECT_ID \
    --identity user@example.com \
    --tenant test-team \
    --models "gemini-2.5-flash" \
    --rpm 50

# Run e2e tests directly against Cloud Run (GATEWAY_MODE=http)
GATEWAY_URL=https://ai-gateway-service-ext-xxx.run.app \
CLOUD_RUN_AUTH=true \
python tests/e2e/run_tests.py
```

**Dev mode** (`direct_http_mode=true` in tfvars):
- Cloud Run service runs `http_gateway.py` with public ingress
- Set `skip_iap_verification=true` to pass a plain email as identity (no IAP JWT needed)
- Use `x-test-identity: user@example.com` header; Cloud Run strips `x-goog-*` headers from direct requests

---

## Important constraints

- `terraform.tfvars` is gitignored — never commit real project IDs or secrets
- `docs/` directory is gitignored — keep operational docs at repo root (e.g. `user-guide.md`)
- `GATEWAY_MODE=http` and `skip_iap_verification=true` are **dev/test only** — never use in production
- `fail_open=true` on the Traffic Extension means a crashed callout lets requests through — monitor Cloud Run health
- Partner models (Claude, Llama, Mistral) must be enabled in Vertex AI Model Garden before use
- IAP org policies can block ALB traffic even with `iap.enabled=false` on the backend service — use direct Cloud Run testing when IAP org policy is enforced at the project level
