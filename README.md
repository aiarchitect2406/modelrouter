# ISV AI Gateway

A production-ready, one-command-deployable AI gateway for ISVs built on Google Cloud.
Hooks into Application Load Balancer via a gRPC Service Extension to enforce authentication,
rate limiting, semantic model routing, content safety, and chargeback logging — all in one Cloud Run service.

---

## Architecture

```
ISV Employee App  ─┐
ISV SaaS App      ─┤──► [External or Internal ALB]
Customer App      ─┘              │
                                  ▼
                        IAP (Identity-Aware Proxy)
                        AuthN/AuthZ via:
                          • Google Workspace (built-in)
                          • Okta OIDC federation
                          • Microsoft Entra ID / Active Directory
                          • Google Service Accounts (machine-to-machine)
                        Unauthenticated → 401 (blocked at ALB, never reaches callout)
                                  │
                                  │  x-goog-iap-jwt-assertion header injected
                                  ▼
                        Service Extension (Cloud Run — gRPC)
                                  │
                        1.  Verify IAP JWT → extract caller email
                        2.  Lookup identity in Firestore registry
                             → tenant_id, allowed_models, rate limits, custom labels
                        3.  Check: identity enabled? model allowed?
                        4.  Rate limit: RPM + TPM per tenant
                        5.  [Optional] Model Armor: sanitize prompt
                             → Block dangerous/PII/jailbreak content
                        6.  Classify intent → Gemini 2.5 Flash Lite
                             → Select best model from allowed list
                        7.  Call model → Google GenAI SDK
                             → Gemini / Claude / Llama / Mistral on Vertex AI
                        8.  [Optional] Model Armor: sanitize response
                        9.  Chargeback log → Cloud Logging
                             → Custom labels: env, team, cost_center, ...
                        10. ImmediateResponse(200) → OpenAI ChatCompletion JSON
```

### Supported Models

| Provider | Model | Routing ID |
|---|---|---|
| Google | Gemini 2.5 Pro | `gemini-2.5-pro` |
| Google | Gemini 2.5 Flash | `gemini-2.5-flash` |
| Google | Gemini 2.5 Flash Lite | `gemini-2.5-flash-lite` |
| Anthropic | Claude Sonnet 4.6 | `claude-sonnet-4-6` |
| Anthropic | Claude Opus 4.6 | `claude-opus-4-6` |
| Anthropic | Claude Haiku 4.5 | `claude-haiku-4-5` |
| Meta | Llama 4 Maverick | `llama-4-maverick` |
| Meta | Llama 4 Scout | `llama-4-scout` |
| Meta | Llama 3.3 70B | `llama-3.3-70b` |
| Mistral | Mistral Medium 3 | `mistral-medium-3` |
| Mistral | Mistral Small 3.1 | `mistral-small-3-1` |

---

## Repository Structure

```
modelrouter/
├── service-extension/          # Core gateway (Cloud Run gRPC service)
│   ├── service_callout.py      # Main callout: auth → rate limit → route → LLM
│   ├── identity_registry.py    # IAP JWT verification + Firestore identity lookup
│   ├── rate_limiter.py         # Firestore (default) or Redis rate limiting
│   ├── classifier.py           # Gemini Flash Lite intent classifier
│   ├── classifier_config.yaml  # ISV-customisable: intents, few-shot, models
│   ├── llm_client.py           # GenAI SDK multi-provider wrapper
│   ├── model_armor_guard.py    # Content safety (optional)
│   ├── chargeback.py           # Structured billing logs with custom labels
│   └── tests/                  # Unit tests (mock-based, no GCP required)
├── health-backend/             # Minimal FastAPI app (ALB health probe target)
├── infra/                      # Terraform IaC — feature-flagged modules
│   ├── main.tf                 # Orchestration: VPC, Cloud Run, ALB, extensions
│   ├── variables.tf            # All knobs (alb_type, IAP, Redis, Model Armor, ...)
│   └── modules/
│       ├── vpc/                # VPC, subnets, proxy-only subnet, VPC connector
│       ├── firestore/          # Identity registry + rate counters
│       ├── memorystore/        # Redis (enable_redis=true)
│       ├── load-balancer/      # External or internal ALB + IAP
│       ├── cloud-armor/        # WAF (enable_cloud_armor=true)
│       ├── model-armor/        # Content safety (enable_model_armor=true)
│       └── service-extension/  # LB Traffic Extension resource
├── tests/e2e/                  # End-to-end tests (requires deployed gateway)
├── scripts/
│   ├── build_and_push.sh       # Build + push Docker images
│   └── seed_identities.py      # Provision IAP identities in Firestore
└── .github/workflows/          # CI (test + validate) and CD (build + deploy)
```

---

## Quick Start

### Prerequisites

- Google Cloud project with billing enabled
- `gcloud`, `terraform >= 1.5`, `docker`
- IAP OAuth2 credentials (create at Cloud Console → APIs & Services → Credentials)

### 1. Clone and configure

```bash
git clone https://github.com/aiarchitect2406/modelrouter.git
cd modelrouter
cp infra/terraform.tfvars.example infra/terraform.tfvars
# Edit infra/terraform.tfvars with your project_id, iap_oauth_client_id, etc.
```

### 2. Build and push images

```bash
./scripts/build_and_push.sh YOUR_PROJECT_ID us-central1
```

### 3. Deploy with Terraform

```bash
cd infra
terraform init
terraform apply
```

Terraform provisions: VPC, Firestore, Artifact Registry, two Cloud Run services (callout + health backend), ALB with IAP, and the LB Traffic Extension.

### 4. Provision identities

```bash
python scripts/seed_identities.py \
    --project YOUR_PROJECT_ID \
    --identity alice@your-company.com \
    --tenant acme-corp \
    --models "gemini-2.5-pro,gemini-2.5-flash,claude-sonnet-4-6" \
    --rpm 200 \
    --labels '{"env":"prod","cost_center":"CC-001","team":"search"}'
```

For machine-to-machine SaaS apps, use the Google service account email as `--identity`.

### 5. Send requests

```bash
# Get a valid IAP token
IAP_TOKEN=$(gcloud auth print-identity-token \
    --audiences=YOUR_IAP_CLIENT_ID \
    --include-email)

curl -X POST https://YOUR_GATEWAY_URL/v1/chat/completions \
    -H "x-goog-iap-jwt-assertion: ${IAP_TOKEN}" \
    -H "Content-Type: application/json" \
    -d '{
        "messages": [{"role": "user", "content": "Write a Python quicksort"}]
    }'
```

Response is OpenAI ChatCompletion format — drop-in compatible with existing OpenAI SDK clients.

---

## Configuration

### Feature Flags (Terraform variables)

| Variable | Default | Description |
|---|---|---|
| `alb_type` | `"external"` | `"external"` for internet-facing; `"internal"` for VPC-only |
| `iap_oauth_client_id` | `""` | OAuth2 client ID for IAP |
| `iap_oauth_client_secret` | `""` | OAuth2 client secret for IAP |
| `enable_cloud_armor` | `false` | Cloud Armor WAF (external ALB only) |
| `enable_redis` | `false` | Memorystore Redis rate limiting (vs Firestore) |
| `enable_model_armor` | `false` | Google Cloud Model Armor content safety |
| `model_armor_template_id` | `""` | Model Armor template name |
| `create_vpc` | `true` | Create VPC; set `false` + `vpc_id`/`subnet_id` to reuse existing |

### Customising the Classifier

Edit `service-extension/classifier_config.yaml` to:
- Add custom intents with descriptions and few-shot examples
- Map intents to specific models
- Change the system prompt template

Override at runtime without container rebuild:
```bash
# Upload custom config to GCS
gsutil cp my-config.yaml gs://my-bucket/classifier-config.yaml

# Set env var in Cloud Run (or Terraform variable)
CLASSIFIER_CONFIG_GCS_URI=gs://my-bucket/classifier-config.yaml
```

### Identity Registry Schema

Each document in Firestore `identities` collection (keyed by IAP email):

```json
{
  "identity": "alice@acme-corp.com",
  "tenant_id": "acme-corp",
  "enabled": true,
  "allowed_models": ["gemini-2.5-pro", "claude-sonnet-4-6"],
  "rate_limit_rpm": 200,
  "rate_limit_tpm": 1000000,
  "custom_labels": {
    "env": "production",
    "team": "search",
    "cost_center": "CC-1234",
    "product_line": "enterprise"
  }
}
```

`custom_labels` appear as first-class fields in every chargeback log entry, enabling per-cost-center and per-team billing queries in BigQuery.

### Configuring IAP Identity Providers

**Okta:**
1. In Okta: create an OIDC app with `https://iap.googleapis.com/v1/oauth/clientIds/...` as redirect URI
2. In Cloud Console → Security → Identity-Aware Proxy → External Identities → Add Provider → OIDC
3. Enter Okta issuer URL, client ID, and client secret

**Microsoft Entra ID (Active Directory):**
1. In Azure: register an app in Entra ID, note the tenant ID, client ID, and client secret
2. In Cloud Console → IAP → External Identities → Add Provider → Microsoft
3. Enter the Entra tenant ID, client ID, and client secret

---

## Observability

### Cloud Logging

Every request produces a structured log entry in `isv-gateway-chargeback`:

```json
{
  "tenant_id": "acme-corp",
  "identity": "alice@acme-corp.com",
  "model": "gemini-2.5-pro",
  "intent": "CODE",
  "input_tokens": 512,
  "output_tokens": 1024,
  "total_tokens": 1536,
  "request_id": "uuid",
  "timestamp": "2026-04-04T10:00:00Z",
  "env": "production",
  "team": "search",
  "cost_center": "CC-1234"
}
```

### Cloud Monitoring

Terraform provisions log-based metrics:
- `isv_gateway/request_count` — by `tenant_id`, `model`, `intent`
- `isv_gateway/input_tokens` — by `tenant_id`, `model`
- `isv_gateway/output_tokens` — by `tenant_id`, `model`

### BigQuery Billing Reports

```sql
-- Token usage by cost center for April 2026
SELECT
  cost_center,
  SUM(total_tokens) AS total_tokens,
  SUM(input_tokens) AS input_tokens,
  SUM(output_tokens) AS output_tokens,
  COUNT(*) AS request_count
FROM `my-project.isv_gateway.usage_events`
WHERE DATE(timestamp) BETWEEN '2026-04-01' AND '2026-04-30'
GROUP BY cost_center
ORDER BY total_tokens DESC;
```

---

## Model Armor (Content Safety)

Enable with `enable_model_armor = true` in `terraform.tfvars`.

Filters applied:
- **RAI**: Dangerous content, hate speech, harassment, sexually explicit content
- **SDP**: PII / sensitive data detection
- **Prompt injection / jailbreak**: Detects adversarial inputs
- **Malicious URIs**: Blocks links to known malicious sites

Behaviour:
- Harmful prompt → `403 {"error": "Prompt blocked by content policy"}`
- Harmful LLM response → `200` with `[Response blocked by content policy]` placeholder

---

## Running Tests

```bash
# Unit tests (no GCP required)
pip install -r service-extension/requirements.txt pytest fakeredis
pytest service-extension/tests/ -v

# End-to-end tests (requires deployed gateway)
export GATEWAY_URL=https://your-gateway-url
export TEST_IAP_TOKEN=$(gcloud auth print-identity-token --audiences=YOUR_IAP_CLIENT_ID --include-email)
export GCP_PROJECT=your-project-id
pytest tests/e2e/ -v --timeout=60
```

---

## Design Principles

| Principle | Decision |
|---|---|
| **Low operational overhead** | Firestore serverless (zero infra), Cloud Run serverless, `terraform apply` end-to-end |
| **Reliability** | `fail_open=true` on Service Extension — if callout is down, requests pass through; 60s in-memory identity cache |
| **Low latency** | 60s cache (sub-ms after first hit); Flash Lite classification (3s timeout); singleton GenAI client |
| **Scalability** | Cloud Run 0→1000 concurrent; Firestore auto-scales; Redis option for >10K RPM |
| **Cost efficiency** | Firestore pay-per-read (cache reduces reads 60×); Flash Lite for classification; Cloud Run pay-per-request |
| **Security** | IAP (Google-managed) for AuthN/AuthZ; VPC-private access; no raw credentials in Firestore; Cloud Run `--ingress=internal-and-cloud-load-balancing` |
