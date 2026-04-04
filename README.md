# AI Gateway

A production-ready, one-command-deployable AI gateway built on Google Cloud.

Hooks into an internal Application Load Balancer via a gRPC Service Extension.
Upstream AI apps, agentic workflows, and customer-facing AI applications call
the gateway's HTTPS endpoint — the gateway handles authentication, routing,
rate limiting, content safety, and chargeback logging transparently.

---

## How It Is Called

**Callers use a single OpenAI-compatible HTTPS endpoint** on the internal ALB.
There is no SDK, no new protocol, and no provider-specific URL to learn:

```
POST https://<INTERNAL_ALB_IP>/v1/chat/completions
x-goog-iap-jwt-assertion: <IAP token>
Content-Type: application/json

{
  "messages": [{"role": "user", "content": "Write a Python quicksort"}]
}
```

The gateway returns an **OpenAI ChatCompletion** response regardless of which
underlying model (Gemini, Claude, Llama, Mistral) handled the request.
Existing code using the OpenAI Python SDK works without modification — just
point `base_url` at the gateway and include the IAP token as a header.

### What happens under the hood

```
Upstream AI App / Agentic Workflow
        │  HTTPS POST /v1/chat/completions
        ▼
Internal Application Load Balancer
        │
        ├─ IAP: authenticate caller (human or service account)
        │       unauthenticated → 401 (never reaches gateway)
        │
        │  x-goog-iap-jwt-assertion header injected ↓
        ▼
Service Extension (gRPC, Envoy ext_proc protocol)
  ← The ALB calls this; callers never interact with it directly →
        │
  1.  Verify IAP JWT → extract caller email
  2.  Lookup identity in Firestore registry
       (allowed models, rate limits, custom billing labels)
       Auto-provision with defaults if enabled
  3.  Identity enabled? Model allowed?
  4.  Rate limit: RPM + TPM per tenant
  5.  [Optional] Model Armor: sanitize prompt
  6.  Classify intent → Gemini 2.5 Flash Lite
       → select best model from caller's allowed list
  7.  Call model → Google GenAI SDK
       → Gemini / Claude / Llama / Mistral on Vertex AI
  8.  [Optional] Model Armor: sanitize response
  9.  Chargeback log → Cloud Logging (custom billing labels)
  10. ImmediateResponse(200) → OpenAI ChatCompletion JSON
        │
        ▼
Caller receives response ← ALB forwards ImmediateResponse
```

The **Service Extension is a gRPC server** using the Envoy External Processor
(ext_proc) protocol. It is not a REST API and is never called directly. The
ALB makes the gRPC callout internally on every request.

### Supported API formats

| Caller sends | Gateway response |
|---|---|
| `POST /v1/chat/completions` (OpenAI format) | OpenAI ChatCompletion JSON |

All callers use this one endpoint. The gateway translates internally to each
provider's native format (Gemini `contents`, Anthropic Messages API, MaaS
OpenAI-compatible) before calling Vertex AI. Callers do not need to know
which model is being used.

---

## Architecture

```
Internal AI Apps           ─┐
Agentic Workflows           ─┤──► Internal Application Load Balancer
Customer-facing AI Apps     ─┘              │
(all originate from within                  │
 the organization's network)                │
                                            ▼
                              IAP (Identity-Aware Proxy)
                              Authenticates every caller before the gateway:
                               • Human users  → Okta / Microsoft Entra ID OIDC
                               • Service accounts (M2M) → Google Service Account
                              Unauthenticated → 401 (never reaches gateway)
                                            │
                                            ▼
                              Service Extension (Cloud Run — gRPC)
                              ← ALB calls this via gRPC ext_proc protocol →
```

### Caller identity

IAP always provides an `email` claim in the JWT, regardless of caller type:

| Caller type | IAP email claim |
|---|---|
| Human user (interactive app) | `alice@company.com` |
| Internal AI app / agentic workflow (service account) | `my-ai-app@my-project.iam.gserviceaccount.com` |
| Customer-facing app (service account) | `customer-app@my-project.iam.gserviceaccount.com` |

Both are looked up identically in the Firestore identity registry. No special
handling is needed for machine-to-machine callers — IAP handles the credential;
the registry holds the policy.

### Supported Models

| Provider | Model | Gateway ID |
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
├── service-extension/          # Core gateway (Cloud Run — gRPC service)
│   ├── service_callout.py      # Callout: IAP auth → rate limit → route → LLM
│   ├── identity_registry.py    # IAP JWT verification + Firestore identity lookup
│   ├── rate_limiter.py         # Firestore (default) or Redis rate limiting
│   ├── classifier.py           # Intent classifier (Gemini 2.5 Flash Lite)
│   ├── classifier_config.yaml  # Customisable: intents, few-shot, model mappings
│   ├── llm_client.py           # GenAI SDK multi-provider wrapper
│   ├── model_armor_guard.py    # Content safety (optional)
│   ├── chargeback.py           # Billing logs with custom labels → BigQuery
│   └── tests/                  # Unit tests (mock-based, no GCP required)
├── health-backend/             # Minimal FastAPI (ALB health probe target only)
├── infra/                      # Terraform IaC — feature-flagged modules
│   ├── main.tf                 # Orchestration
│   ├── variables.tf            # All configuration knobs
│   └── modules/
│       ├── vpc/                # VPC, subnets, proxy-only subnet, VPC connector
│       ├── firestore/          # Identity registry + rate counters
│       ├── memorystore/        # Redis (enable_redis=true)
│       ├── load-balancer/      # Internal ALB + IAP
│       ├── model-armor/        # Content safety (enable_model_armor=true)
│       └── service-extension/  # LB Traffic Extension resource
├── tests/e2e/                  # End-to-end tests (requires deployed gateway)
├── scripts/
│   ├── build_and_push.sh       # Build + push Docker images
│   └── seed_identities.py      # Provision identities in Firestore
└── .github/workflows/          # CI (test + validate) and CD (build + deploy)
```

---

## Quick Start

### Prerequisites

- GCP project with billing enabled
- `gcloud`, `terraform >= 1.5`, `docker`
- IAP OAuth2 credentials (create at Cloud Console → APIs → Credentials)

### 1. Clone and configure

```bash
git clone https://github.com/aiarchitect2406/modelrouter.git
cd modelrouter
cp infra/terraform.tfvars.example infra/terraform.tfvars
# Edit infra/terraform.tfvars — fill in project_id and IAP client credentials
```

### 2. Build and push images

```bash
./scripts/build_and_push.sh YOUR_PROJECT_ID us-central1
```

### 3. Deploy

```bash
cd infra
terraform init
terraform apply
# Outputs: gateway_url (internal ALB IP), registry_url, bigquery_table
```

### 4. Provision callers

**Option A — Explicit provisioning (full control):**

```bash
python scripts/seed_identities.py \
    --project YOUR_PROJECT_ID \
    --identity alice@company.com \           # human user
    --tenant platform-team \
    --models "gemini-2.5-pro,gemini-2.5-flash" \
    --rpm 200 \
    --labels '{"env":"prod","cost_center":"CC-001","team":"search"}'

# For a machine-to-machine agentic workflow:
python scripts/seed_identities.py \
    --project YOUR_PROJECT_ID \
    --identity my-ai-app@my-project.iam.gserviceaccount.com \
    --tenant platform-team \
    --models "gemini-2.5-pro,claude-sonnet-4-6" \
    --rpm 500 \
    --labels '{"env":"prod","cost_center":"CC-002","team":"ml-platform"}'
```

**Option B — Auto-provision (frictionless onboarding):**

Set `identity_auto_provision = true` in `terraform.tfvars`. Any IAP-authenticated
caller gets default limits (`DEFAULT_RPM=20`, `DEFAULT_TPM=100000`, model=`gemini-2.5-flash`)
on first request. Override in Firestore for callers that need higher limits or
access to additional models.

### 5. Send requests

```bash
# Get IAP token (for service accounts, use Workload Identity or key file)
IAP_TOKEN=$(gcloud auth print-identity-token \
    --audiences=YOUR_IAP_CLIENT_ID \
    --include-email)

# OpenAI-compatible request — the gateway picks the best model automatically
curl -X POST https://GATEWAY_IP/v1/chat/completions \
    -H "x-goog-iap-jwt-assertion: ${IAP_TOKEN}" \
    -H "Content-Type: application/json" \
    -d '{"messages": [{"role": "user", "content": "Write a Python quicksort"}]}'

# Request a specific model explicitly
curl -X POST https://GATEWAY_IP/v1/chat/completions \
    -H "x-goog-iap-jwt-assertion: ${IAP_TOKEN}" \
    -H "Content-Type: application/json" \
    -d '{"model": "claude-sonnet-4-6", "messages": [{"role": "user", "content": "Hello"}]}'
```

**OpenAI Python SDK (no code changes needed):**

```python
from openai import OpenAI
import google.auth
import google.auth.transport.requests

def get_iap_token(audience: str) -> str:
    credentials, _ = google.auth.default()
    auth_request = google.auth.transport.requests.Request()
    credentials.refresh(auth_request)
    return credentials.token

client = OpenAI(
    base_url="https://GATEWAY_IP/v1",
    api_key="unused",  # auth is via the IAP token header
    default_headers={"x-goog-iap-jwt-assertion": get_iap_token("YOUR_IAP_CLIENT_ID")},
)

response = client.chat.completions.create(
    model="gemini-2.5-pro",  # or omit to let the gateway classify and pick
    messages=[{"role": "user", "content": "Write a Python quicksort"}],
)
print(response.choices[0].message.content)
```

---

## Identity Registry and Onboarding

The Firestore `identities` collection maps IAP caller email → gateway policy.

```json
{
  "identity": "my-ai-app@my-project.iam.gserviceaccount.com",
  "tenant_id": "ml-platform",
  "enabled": true,
  "allowed_models": ["gemini-2.5-pro", "gemini-2.5-flash", "claude-sonnet-4-6"],
  "rate_limit_rpm": 500,
  "rate_limit_tpm": 2000000,
  "custom_labels": {
    "env": "production",
    "team": "ml-platform",
    "cost_center": "CC-002",
    "product_line": "search"
  }
}
```

**`custom_labels` are the GCP billing integration:**
Every chargeback log entry includes these labels as top-level fields. The BigQuery
export table `ai_gateway.usage_events` lets platform teams query token usage by
`cost_center`, `team`, or any other label — no additional billing infrastructure needed.

```sql
-- Monthly token usage by cost center
SELECT cost_center, SUM(total_tokens) AS tokens, COUNT(*) AS requests
FROM `my-project.ai_gateway.usage_events`
WHERE DATE(timestamp) BETWEEN '2026-04-01' AND '2026-04-30'
GROUP BY cost_center ORDER BY tokens DESC;
```

---

## Customising the Classifier

Edit `service-extension/classifier_config.yaml` to add custom intents,
few-shot examples, and model mappings for your domain:

```yaml
intents:
  LEGAL_REVIEW:
    description: "Contract analysis, legal document review, compliance checks"
    model: gemini-2.5-pro
  CUSTOMER_SUPPORT:
    description: "Customer Q&A, ticket summarisation, support responses"
    model: gemini-2.5-flash
  CODE:
    description: "Code generation, debugging, API design"
    model: claude-sonnet-4-6

few_shot_examples:
  - user: "Review this NDA for unfavourable terms"
    intent: LEGAL_REVIEW
  - user: "Summarise this support ticket and suggest a response"
    intent: CUSTOMER_SUPPORT
```

**Override at runtime** (no container rebuild):

```bash
gsutil cp my-config.yaml gs://my-bucket/classifier-config.yaml
# Set CLASSIFIER_CONFIG_GCS_URI env var in Cloud Run or terraform.tfvars
```

---

## Configuration Reference

### Terraform Feature Flags

| Variable | Default | Description |
|---|---|---|
| `iap_oauth_client_id` | `""` | IAP OAuth2 client ID |
| `iap_oauth_client_secret` | `""` | IAP OAuth2 client secret |
| `identity_auto_provision` | `false` | Auto-create default records for new callers |
| `enable_redis` | `false` | Memorystore Redis rate limiting (vs Firestore) |
| `enable_model_armor` | `false` | Model Armor content safety |
| `model_armor_template_id` | `""` | Model Armor template name |
| `create_vpc` | `true` | Create VPC; `false` + `vpc_id`/`subnet_id` to reuse |
| `default_rate_limit_rpm` | `20` | Default RPM for auto-provisioned callers |
| `default_rate_limit_tpm` | `100000` | Default TPM for auto-provisioned callers |

### IAP Identity Providers

| Provider | Setup |
|---|---|
| Google Workspace | Built-in — no external IDP configuration needed |
| Okta | IAP External Identities → OIDC federation with Okta OIDC app |
| Microsoft Entra ID | IAP External Identities → OIDC/OAuth2 with Entra app registration |
| Service Accounts (M2M) | No additional setup — GCP service accounts work natively with IAP |

---

## Observability

### Cloud Logging

Every request produces a structured entry in `ai-gateway-chargeback`:

```json
{
  "tenant_id": "ml-platform",
  "identity": "my-ai-app@my-project.iam.gserviceaccount.com",
  "model": "gemini-2.5-pro",
  "intent": "CODE",
  "input_tokens": 512,
  "output_tokens": 1024,
  "total_tokens": 1536,
  "timestamp": "2026-04-04T10:00:00Z",
  "cost_center": "CC-002",
  "team": "ml-platform",
  "env": "production"
}
```

### Cloud Monitoring

Log-based metrics provisioned by Terraform:
- `ai_gateway/request_count` — by `tenant_id`, `model`, `intent`

### BigQuery

Terraform exports `ai-gateway-chargeback` logs to `ai_gateway.usage_events`
(partitioned by day). Query by any `custom_labels` field for billing analytics.

---

## Model Armor (Content Safety)

Enable with `enable_model_armor = true` in `terraform.tfvars`.

Filters:
- **RAI**: Dangerous content, hate speech, harassment, sexually explicit
- **SDP**: PII / sensitive data detection
- **Prompt injection / jailbreak**: Adversarial input detection
- **Malicious URIs**: Known malicious link detection

Behaviour:
- Flagged prompt → `403 {"error": "Prompt blocked by content policy"}`
- Flagged response → `200` with `[Response blocked by content policy]` placeholder (no 500)

---

## Running Tests

```bash
# Unit tests — no GCP required
pip install -r service-extension/requirements.txt pytest fakeredis
pytest service-extension/tests/ -v

# End-to-end tests — requires deployed gateway
export GATEWAY_URL=https://GATEWAY_IP
export TEST_IAP_TOKEN=$(gcloud auth print-identity-token \
    --audiences=YOUR_IAP_CLIENT_ID --include-email)
export GCP_PROJECT=your-project-id
pytest tests/e2e/ -v --timeout=60
```

---

## Design Principles

| Principle | Decision |
|---|---|
| **Low operational overhead** | Firestore serverless, Cloud Run serverless, `terraform apply` end-to-end; auto-provision mode removes manual onboarding friction |
| **Reliability** | `fail_open=true` — callout down → requests pass through; 60s in-memory identity cache; Firestore multi-region |
| **Low latency** | 60s identity cache (sub-ms after first hit); Flash Lite classification (3s timeout); singleton GenAI client |
| **Scalability** | Cloud Run 0→1000 concurrent; Firestore auto-scales; Redis option for >10K RPM |
| **Cost efficiency** | Cache reduces Firestore reads 60×; Flash Lite for classification; pay-per-request Cloud Run |
| **Security** | IAP (Google-managed) at the ALB; JWT verified in callout; no credentials in Firestore; internal ALB — no public internet exposure |
