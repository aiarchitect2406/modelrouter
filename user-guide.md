# Model Router — Enterprise User Guide

Welcome to **Model Router**. This guide provides a simple, practical walkthrough to deploy the gateway, connect your applications, configure access policies, customize model routing, and track token spend.

---

## Table of Contents

1. [Quick Start (Deploy in 5 Minutes)](#1-quick-start-deploy-in-5-minutes)
2. [Connecting Your Applications](#2-connecting-your-applications)
   - [OpenAI SDK (Python & TypeScript)](#openai-sdk-python--typescript)
   - [Anthropic Messages SDK](#anthropic-messages-sdk)
   - [Vertex AI GenAI SDK](#vertex-ai-genai-sdk-google-genai)
   - [cURL](#curl)
3. [Managing Callers & Policies](#3-managing-callers--policies)
   - [Option A: Edit gateway-config.yaml (Declarative)](#option-a-edit-gateway-configyaml-declarative)
   - [Option B: Use the CLI (seed_identities.py)](#option-b-use-the-cli-seed_identitiespy)
   - [Setting Up Quota Fallback Chains](#setting-up-quota-fallback-chains)
   - [Auto-Provisioning Mode](#auto-provisioning-mode-rapid-onboarding)
4. [Customizing Model Routing & Adding Your Own Models](#4-customizing-model-routing--adding-your-own-models)
   - [How Auto-Routing Works](#how-auto-routing-works)
   - [Adding Custom Intents](#adding-custom-intents)
   - [Connecting Your Own Models (GKE / vLLM / Vertex Endpoints)](#connecting-your-own-models-gke--vllm--vertex-endpoints)
   - [Updating Config Without Redeploying](#updating-config-without-redeploying)
5. [Tracking Usage & Chargeback](#5-tracking-usage--chargeback)
   - [Quick CLI Reports](#quick-cli-reports)
   - [BigQuery SQL Queries](#bigquery-sql-queries)
6. [Optional Enterprise Features](#6-optional-enterprise-features)
   - [Content Safety with Model Armor](#content-safety-with-model-armor)
   - [Rate Limiting: Firestore (Default) vs. Redis (Optional)](#rate-limiting-firestore-default-vs-redis-optional)
   - [Semantic Caching](#semantic-caching)
   - [Choosing Ingress: Internal vs External ALB](#choosing-ingress-internal-vs-external-alb)
7. [Troubleshooting](#7-troubleshooting)

---

## 1. Quick Start (Deploy in 5 Minutes)

### Prerequisites

- A Google Cloud project with billing enabled.
- `gcloud`, `terraform >= 1.5`, and `docker` installed locally.
- Authenticated with: `gcloud auth application-default login`.

### Step 1: Enable Google Cloud APIs

```bash
gcloud services enable \
    compute.googleapis.com \
    run.googleapis.com \
    firestore.googleapis.com \
    logging.googleapis.com \
    monitoring.googleapis.com \
    bigquery.googleapis.com \
    artifactregistry.googleapis.com \
    networkservices.googleapis.com \
    iap.googleapis.com \
    vpcaccess.googleapis.com \
    aiplatform.googleapis.com \
    --project="YOUR_PROJECT_ID"
```

### Step 2: Build and Push Gateway Image

```bash
./scripts/build_and_push.sh YOUR_PROJECT_ID us-central1
```

### Step 3: Deploy with Terraform

```bash
cp infra/terraform.tfvars.example infra/terraform.tfvars
```

Edit `infra/terraform.tfvars` with your project ID:
```hcl
project_id        = "YOUR_PROJECT_ID"
region            = "us-central1"
service_ext_image = "us-central1-docker.pkg.dev/YOUR_PROJECT_ID/ai-gateway/service-extension:latest"
alb_scheme        = "internal"   # "internal" for private VPC, or "external" for public IP
```

Apply Terraform:
```bash
cd infra
terraform init
terraform apply
```

When finished, note the output values:
- `gateway_url` — the URL your applications call (e.g. `http://10.100.0.5`).
- `gateway_audience` — the audience to use when minting identity tokens.

### Step 4: Register a Caller

```bash
cd ..
python3 scripts/seed_identities.py create \
  --project YOUR_PROJECT_ID \
  --identity my-app@YOUR_PROJECT_ID.iam.gserviceaccount.com \
  --tenant my-team \
  --models gemini-3.6-flash,claude-sonnet-5 \
  --fallback-models gemini-3.5-flash-lite \
  --rpm 100 \
  --labels '{"cost_center":"CC-001"}'
```

---

## 2. Connecting Your Applications

The gateway supports **OpenAI**, **Anthropic**, and **Vertex AI** wire formats out of the box. Simply point your existing SDK at the gateway URL.

### OpenAI SDK (Python & TypeScript)

```python
import google.auth
import google.auth.transport.requests
from openai import OpenAI

def get_token(audience: str) -> str:
    creds, _ = google.auth.default()
    creds.refresh(google.auth.transport.requests.Request())
    return creds.token

GATEWAY_URL = "http://10.100.0.5/v1"   # from terraform output gateway_url
AUDIENCE    = "http://10.100.0.5"      # from terraform output gateway_audience

client = OpenAI(
    base_url=GATEWAY_URL,
    api_key="unused",
    default_headers={"Authorization": f"Bearer {get_token(AUDIENCE)}"}
)

# Specify a model, or use "auto" to let the gateway pick based on prompt intent:
response = client.chat.completions.create(
    model="auto",
    messages=[{"role": "user", "content": "Write a Python script to parse a CSV file."}]
)

print(response.choices[0].message.content)
```

**TypeScript:**
```typescript
import OpenAI from "openai";

const client = new OpenAI({
  baseURL: "http://10.100.0.5/v1",
  apiKey: "unused",
  defaultHeaders: {
    Authorization: `Bearer ${process.env.GCP_OIDC_TOKEN}`,
  },
});

const response = await client.chat.completions.create({
  model: "gemini-3.6-flash",
  messages: [{ role: "user", content: "Hello!" }],
});
```

---

### Anthropic Messages SDK

```python
import anthropic
import google.auth
import google.auth.transport.requests

def get_token(audience: str) -> str:
    creds, _ = google.auth.default()
    creds.refresh(google.auth.transport.requests.Request())
    return creds.token

client = anthropic.Anthropic(
    base_url="http://10.100.0.5",
    api_key="unused",
    default_headers={"Authorization": f"Bearer {get_token('http://10.100.0.5')}"}
)

message = client.messages.create(
    model="claude-sonnet-5",
    max_tokens=1024,
    messages=[{"role": "user", "content": "Explain vector embeddings in simple terms."}]
)

print(message.content[0].text)
```

---

### Vertex AI GenAI SDK (`google-genai`)

```python
from google import genai
from google.genai import types
import google.auth
import google.auth.transport.requests

def get_token(audience: str) -> str:
    creds, _ = google.auth.default()
    creds.refresh(google.auth.transport.requests.Request())
    return creds.token

client = genai.Client(
    vertexai=True,
    project="YOUR_PROJECT_ID",
    location="us-central1",
    http_options=types.HttpOptions(
        base_url="http://10.100.0.5",
        headers={"Authorization": f"Bearer {get_token('http://10.100.0.5')}"}
    )
)

response = client.models.generate_content(
    model="gemini-3.6-flash",
    contents="Explain serverless architectures."
)

print(response.text)
```

---

### cURL

```bash
TOKEN=$(gcloud auth print-identity-token --audiences="http://10.100.0.5" --include-email)

curl -X POST http://10.100.0.5/v1/chat/completions \
  -H "Authorization: Bearer ${TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "auto",
    "messages": [{"role": "user", "content": "What is the capital of France?"}]
  }'
```

---

## 3. Managing Callers & Policies

Model Router enforces policy per caller identity (Google Service Account email, Workspace user, or Okta/Entra ID).

### Option A: Edit `gateway-config.yaml` (Declarative)

Edit `gateway-config.yaml` to define your teams, allowed models, and rate limits:

```yaml
defaults:
  rate_limit_rpm: 20
  rate_limit_tpm: 100000
  allowed_models:
    - gemini-3.6-flash

callers:
  - identity: search-service@my-project.iam.gserviceaccount.com
    tenant: search-team
    display_name: "Search Backend"
    enabled: true
    allowed_models:
      - gemini-3.6-flash
      - claude-sonnet-5
    fallback_models:
      - gemini-3.5-flash-lite
    rate_limit_rpm: 200
    rate_limit_tpm: 1000000
    labels:
      team: search
      cost_center: CC-SEARCH-01
```

Sync changes to Firestore:
```bash
python3 scripts/apply_config.py --project YOUR_PROJECT_ID
```
*(Running `terraform apply` also syncs this file automatically).*

---

### Option B: Use the CLI (`seed_identities.py`)

For quick changes or onboarding via scripts:

```bash
# Add a new caller
python3 scripts/seed_identities.py create \
  --project YOUR_PROJECT_ID \
  --identity app@customer.iam.gserviceaccount.com \
  --tenant acme-corp \
  --models gemini-3.6-flash,claude-sonnet-5 \
  --rpm 100 --tpm 500000 \
  --labels '{"cost_center":"CC-123"}'

# List callers
python3 scripts/seed_identities.py list --project YOUR_PROJECT_ID

# Update rate limits or models
python3 scripts/seed_identities.py update \
  --project YOUR_PROJECT_ID \
  --identity app@customer.iam.gserviceaccount.com \
  --rpm 300

# Disable access immediately (kill switch)
python3 scripts/seed_identities.py disable \
  --project YOUR_PROJECT_ID \
  --identity app@customer.iam.gserviceaccount.com
```

> **Propagation Timing:** `disable` takes effect immediately. Other updates take effect across all gateway instances within **60 seconds** (identity cache TTL).

---

### Setting Up Quota Fallback Chains

When Vertex AI returns a `429 RESOURCE_EXHAUSTED` error, the gateway automatically tries the next model in that caller's fallback chain:

```bash
python3 scripts/seed_identities.py create \
  --project YOUR_PROJECT_ID \
  --identity app@customer.iam.gserviceaccount.com \
  --tenant acme-corp \
  --models claude-sonnet-5 \
  --fallback-models "gemini-3.6-flash,gemini-3.5-flash-lite"
```

**Testing Fallback Without Burning Quota:**
Send a request specifying a model ending in `-quota-sim` (e.g. `gemini-3.6-flash-quota-sim`). The gateway triggers an instant synthetic 429 and transparently serves the next model in the fallback chain with a `200 OK`.

---

### Auto-Provisioning Mode (Rapid Onboarding)

To automatically give default quotas to any valid authenticated user without pre-registering them:
1. Set `identity_auto_provision = true` in `infra/terraform.tfvars`.
2. Run `cd infra && terraform apply`.

---

## 4. Customizing Model Routing & Adding Your Own Models

### How Auto-Routing Works

When a caller sets `model: "auto"` (or omits the model name), the gateway uses `gemini-3.5-flash-lite` to classify the prompt intent:
- **`CODE`** $\rightarrow$ `claude-sonnet-5`
- **`ANALYSIS`** $\rightarrow$ `grok-4.20-reasoning`
- **`CREATIVE`** $\rightarrow$ `gemini-3.6-flash`
- **`GENERAL`** $\rightarrow$ `gemini-3.6-flash`

If the caller's policy does not permit the target model, the gateway picks the first allowed model.

---

### Adding Custom Intents

Edit `gateway/classifier_config.yaml` to add custom business intents:

```yaml
intents:
  LEGAL_REVIEW:
    description: "Contract analysis, compliance checks, terms of service"
    model: claude-opus-5
  CODE:
    description: "Code generation, debugging, SQL, scripting"
    model: claude-sonnet-5
  GENERAL:
    description: "General Q&A, summarization"
    model: gemini-3.6-flash

few_shot_examples:
  - user: "Review this NDA for unfavorable liability terms"
    intent: LEGAL_REVIEW
```

---

### Connecting Your Own Models (GKE / vLLM / Vertex Endpoints)

Add custom model endpoints to `gateway/classifier_config.yaml`:

```yaml
custom_models:
  llama-3.1-70b-gke:
    publisher: openai_compatible
    endpoint_url: "http://llama70b.ai-workloads.svc.cluster.local:8000/v1/chat/completions"
    model_name: "meta-llama/Llama-3.1-70B-Instruct"
```

Callers can now use `"model": "llama-3.1-70b-gke"` just like a Vertex AI model.

---

### Updating Config Without Redeploying

Upload your updated config to Google Cloud Storage to apply changes instantly with zero downtime:

```bash
# 1. Upload config
gsutil cp gateway/classifier_config.yaml gs://YOUR_BUCKET/classifier_config.yaml

# 2. Update Cloud Run service
gcloud run services update ai-gateway-service-ext \
    --region us-central1 \
    --set-env-vars CLASSIFIER_CONFIG_GCS_URI=gs://YOUR_BUCKET/classifier_config.yaml
```

---

## 5. Tracking Usage & Chargeback

Every request logs structured telemetry to Cloud Logging (`ai-gateway-chargeback`), which is exported automatically to BigQuery dataset `ai_gateway`.

### Quick CLI Reports

```bash
# Token usage summary by tenant today
python3 scripts/query_usage.py summary --project YOUR_PROJECT_ID --by tenant

# Top spenders over the last 30 days
python3 scripts/query_usage.py top --project YOUR_PROJECT_ID --days 30

# Tail the last 20 requests
python3 scripts/query_usage.py tail --project YOUR_PROJECT_ID --limit 20
```

---

### BigQuery SQL Queries

Query `ai_gateway.usage_events_view`:

```sql
SELECT
    DATE(timestamp) AS request_date,
    cost_center,
    team,
    model,
    SUM(total_tokens) AS total_tokens,
    COUNT(*) AS total_requests
FROM `YOUR_PROJECT_ID.ai_gateway.usage_events_view`
WHERE DATE(timestamp) >= DATE_SUB(CURRENT_DATE(), INTERVAL 30 DAY)
GROUP BY 1, 2, 3, 4
ORDER BY total_tokens DESC;
```

> **First-Time BigQuery Tip:** Send 1 request per identity before generating reports to ensure BigQuery initializes all custom label columns.

---

## 6. Optional Enterprise Features

All optional features are controlled via `infra/terraform.tfvars`:

### Content Safety with Model Armor

Scans prompts for PII, hate speech, harassment, and prompt injection, and sanitizes model responses.
```hcl
enable_model_armor      = true
model_armor_template_id = "ai-gateway-guardrails"
```

### Rate Limiting: Firestore (Default) vs. Redis (Optional)

Model Router includes **two pluggable backends** for RPM/TPM rate limiting:

1. **Firestore (Default — `enable_redis = false`):**
   - **Zero additional infrastructure or cost** — uses the existing Firestore database.
   - 100% serverless with **$0 idle cost**.
   - Handles standard enterprise workloads up to **~1,000 requests per minute (RPM) per tenant**.
   - **Recommended for 95% of deployments.**

2. **Memorystore Redis (Optional — `enable_redis = true`):**
   - Only needed for extreme high-throughput workloads where a single tenant exceeds **1,000+ RPM** continuously or requires sub-millisecond rate check latency.
   - Terraform automatically provisions Memorystore Redis and wires the environment variables when enabled:
     ```hcl
     enable_redis         = true
     redis_memory_size_gb = 2
     ```

### Semantic Caching

Serves semantically identical prompts from cache using Vertex AI embeddings (`text-embedding-004`) and Firestore Vector Search:
- Set `ENABLE_SEMANTIC_CACHE = "true"` on the Cloud Run service.

### Choosing Ingress: Internal vs External ALB

- **`alb_scheme = "internal"` (Default):** Private VIP inside your VPC. Best for internal microservices and corporate networks.
- **`alb_scheme = "external"`:** Reserved public IP. Required when callers egress from public IPs, such as **Vertex AI Agent Engine**.

---

## 7. Troubleshooting

| Issue | Cause | Fix |
|---|---|---|
| **401 Unauthenticated** | Missing or expired Bearer token. | Refresh token: `gcloud auth print-identity-token --audiences="http://GATEWAY_IP" --include-email`. |
| **403 Caller not registered** | Caller identity is not in Firestore. | Add identity: `python3 scripts/seed_identities.py create --project PROJECT_ID --identity CALLER_EMAIL --tenant TEAM`. |
| **403 Model not allowed** | Requested model is not in caller's `allowed_models`. | Update caller: `python3 scripts/seed_identities.py update --identity CALLER_EMAIL --models gemini-3.6-flash,claude-sonnet-5`. |
| **429 Rate limit exceeded** | Caller exceeded RPM or TPM quota. | Increase limit: `python3 scripts/seed_identities.py update --identity CALLER_EMAIL --rpm 500`. |
| **429 Quota exhausted** | Vertex AI backend quota reached. | Add fallback models: `python3 scripts/seed_identities.py update --identity ... --fallback-models gemini-3.6-flash,gemini-3.5-flash-lite`. |
| **BigQuery table empty** | Table created on first matching log. | Send a test request through the gateway; rows appear within 1–2 minutes. |

---

## Additional Documentation

- **[README.md](README.md)** — Architecture overview and features
- **[demo-guide.md](demo-guide.md)** — Step-by-step governance demo scenarios
- **[observability.md](observability.md)** — Signals, logs, and monitoring metrics
- **[scripts/README.md](scripts/README.md)** — Script tooling reference
- **[cyber_guardian_agent/README.md](cyber_guardian_agent/README.md)** — Google ADK SOC demo agent
