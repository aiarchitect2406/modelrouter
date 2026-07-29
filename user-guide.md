# Model Router — User Guide

This guide walks you through deploying and operating **Model Router**, an enterprise architecture that repurposes and reuses **Google Cloud Application Load Balancer (ALB) + Service Extensions + Identity-Aware Proxy (IAP)** to solve model routing, zero-trust security, and chargeback on Google Cloud.

---

## Table of Contents

**Deployment steps**
- [Prerequisites](#prerequisites)
- [Step 1 — Clone the repository](#step-1--clone-the-repository)
- [Step 2 — Enable required APIs](#step-2--enable-required-apis)
- [Step 3 — Configure IAP credentials](#step-3--configure-iap-credentials)
- [Step 4 — Build and push the container image](#step-4--build-and-push-the-container-image)
- [Step 5 — Configure Terraform](#step-5--configure-terraform)
- [Step 6 — Deploy](#step-6--deploy)
- [Step 7 — Provision caller access](#step-7--provision-caller-access)
- [Step 8 — Send your first request](#step-8--send-your-first-request)
- [Step 9 — Customize model routing](#step-9--customize-model-routing)
- [Step 10 — View billing and usage](#step-10--view-billing-and-usage)

**Day-to-day operations**
- [Managing Access](#managing-access)
- [Enabling Model Armor (Content Safety)](#enabling-model-armor-content-safety)
- [Enabling Redis for High-Scale Rate Limiting](#enabling-redis-for-high-scale-rate-limiting)
- [Troubleshooting](#troubleshooting)

---

## Prerequisites

Before you start, make sure you have:

- [ ] A GCP project with billing enabled
- [ ] The following tools installed locally:
  - `gcloud` CLI ([install](https://cloud.google.com/sdk/docs/install)) — authenticated with `gcloud auth login`
  - `terraform >= 1.5` ([install](https://developer.hashicorp.com/terraform/install))
  - `docker` ([install](https://docs.docker.com/get-docker/))
- [ ] Sufficient IAM permissions in your GCP project (Owner or the following roles):
  - `roles/compute.admin`
  - `roles/run.admin`
  - `roles/datastore.owner`
  - `roles/iam.serviceAccountAdmin`
  - `roles/iap.admin`
  - `roles/artifactregistry.admin`

---

## Step 1 — Clone the repository

```bash
git clone https://github.com/aiarchitect2406/modelrouter.git
cd modelrouter
```

---

## Step 2 — Enable required APIs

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
    --project=YOUR_PROJECT_ID
```

---

## Step 3 — Configure IAP credentials

IAP needs an OAuth 2.0 client to authenticate callers.

1. Open [APIs & Services → Credentials](https://console.cloud.google.com/apis/credentials) in Cloud Console
2. Click **Create Credentials → OAuth client ID**
3. Application type: **Web application**
4. Name: `model-router-iap`
5. Authorised redirect URIs: leave empty for now (IAP fills this in)
6. Click **Create** — copy the **Client ID** and **Client Secret**

**Configuring external identity providers (optional):**

If your callers authenticate via Okta or Microsoft Entra ID rather than Google Workspace:

1. Go to [Security → Identity-Aware Proxy](https://console.cloud.google.com/security/iap)
2. Select your backend service → **Edit OAuth client → External identities**
3. Add an OIDC provider:
   - **Okta**: issuer = `https://YOUR_ORG.okta.com`, client ID and secret from your Okta OIDC app
   - **Microsoft Entra ID**: issuer = `https://login.microsoftonline.com/YOUR_TENANT_ID/v2.0`, client ID and secret from your Entra app registration

---

## Step 4 — Build and push the container image

```bash
./scripts/build_and_push.sh YOUR_PROJECT_ID us-central1
```

This builds one Docker image and pushes it to Artifact Registry:
- `ai-gateway/service-extension:latest` — the gateway (serves the HTTP API and `/health`, behind the ALB or directly in dev mode)

---

## Step 5 — Configure Terraform

```bash
cp infra/terraform.tfvars.example infra/terraform.tfvars
```

Edit `infra/terraform.tfvars` with your values:

```hcl
project_id        = "your-gcp-project-id"
region            = "us-central1"
service_ext_image = "us-central1-docker.pkg.dev/your-gcp-project-id/ai-gateway/service-extension:latest"

# From Step 3
iap_oauth_client_id     = "123456789-abc.apps.googleusercontent.com"
iap_oauth_client_secret = "GOCSPX-..."

# Set to true to auto-create access records for any IAP-authenticated caller.
# Set to false if you want to explicitly approve each caller (recommended for production).
identity_auto_provision = false

# Optional features — all false by default
enable_redis       = false   # set true for workloads above 1,000 RPM
enable_model_armor = false   # set true to enable content safety filtering
```

**Using an existing VPC** (skip if using `create_vpc = true`):

```hcl
create_vpc = false
vpc_id     = "projects/YOUR_PROJECT/global/networks/YOUR_VPC"
subnet_id  = "projects/YOUR_PROJECT/regions/us-central1/subnetworks/YOUR_SUBNET"
```

**ALB scheme** — pick based on where your callers run:

```hcl
alb_scheme = "internal"   # default: private VIP, VPC-only callers, pair with IAP for SSO
# alb_scheme = "external" # reserved public IP — required for callers with no VPC route to
#                          # a private VIP, e.g. Vertex AI Agent Engine (public egress, no PSC).
#                          # Keep skip_iap_verification = false so the gateway enforces the
#                          # OIDC audience check on every request.
```

---

## Step 6 — Deploy

```bash
cd infra
terraform init
terraform plan   # review what will be created
terraform apply  # type "yes" to confirm
```

Terraform creates all resources in one pass (~5–8 minutes). At the end, it outputs:

```
gateway_ip             = "10.100.0.5"                                   ← internal ALB IP
                        = "34.8.x.x"                                    ← or public IP when alb_scheme=external
gateway_url             = "http://10.100.0.5"    (what your apps call)
gateway_audience        = "http://34.8.x.x"       (external only — mint OIDC tokens against this)
service_ext_url         = "https://ai-gateway-service-ext-xxx.run.app"
artifact_registry_url   = "us-central1-docker.pkg.dev/your-project/ai-gateway"
bigquery_table          = "your-project.ai_gateway.usage_events"   (schema reference — stays empty)
chargeback_view         = "your-project.ai_gateway.usage_events_view"  (query this)
```

Note the `gateway_url` — this is what your upstream apps call. Real chargeback
rows land in the BigQuery **log sink's** table, `ai_gateway.ai_gateway_chargeback`
(not `usage_events` — see Step 10), because a Cloud Logging → BigQuery sink always
creates its own table named after the log.

---

## Step 7 — Provision caller access

Each caller needs a record in the identity registry before it can use the gateway. Use `scripts/seed_identities.py` — a CLI that talks directly to Firestore.

**Prerequisites:**

```bash
pip install google-cloud-firestore
gcloud auth application-default login
export GOOGLE_CLOUD_PROJECT=YOUR_PROJECT_ID
```

### Onboard a service account (AI app or agentic workflow)

```bash
python scripts/seed_identities.py create \
  --identity my-ai-app@your-project.iam.gserviceaccount.com \
  --tenant search-team \
  --models gemini-3.6-flash,claude-sonnet-5,claude-opus-5,grok-4.20-reasoning \
  --rpm 200 --tpm 2000000 \
  --labels '{"env":"prod","cost_center":"CC-001","team":"search"}'
```

### Onboard a human user (developer or interactive app)

```bash
python scripts/seed_identities.py create \
  --identity alice@your-company.com \
  --tenant platform-team \
  --models gemini-3.6-flash \
  --rpm 50 --tpm 100000 \
  --labels '{"env":"dev","cost_center":"CC-002","team":"platform"}'
```

### Caller fields reference

| Field | Required | Description |
|---|---|---|
| `--identity` | yes | IAP email — service account or user email |
| `--tenant` | yes | Billing group / team name |
| `--models` | no | Comma-separated allowed model IDs (default: `gemini-3.6-flash`) |
| `--rpm` | no | Max requests per minute (default: 20) |
| `--tpm` | no | Max tokens per minute (default: 100000) |
| `--labels` | no | JSON labels added to every chargeback log entry |

### List, update, disable, and remove callers

```bash
# List all callers
python scripts/seed_identities.py list

# Filter by tenant
python scripts/seed_identities.py list --tenant search-team

# Show only disabled callers
python scripts/seed_identities.py list --disabled-only

# Get a specific caller's full config
python scripts/seed_identities.py get \
  --identity my-ai-app@your-project.iam.gserviceaccount.com

# Update rate limits and models
python scripts/seed_identities.py update \
  --identity my-ai-app@your-project.iam.gserviceaccount.com \
  --rpm 500 \
  --models gemini-3.1-pro-preview,gemini-3-flash-preview,claude-sonnet-4-6

# Disable a caller (takes effect immediately — no cache delay)
python scripts/seed_identities.py disable \
  --identity my-ai-app@your-project.iam.gserviceaccount.com

# Re-enable
python scripts/seed_identities.py enable \
  --identity my-ai-app@your-project.iam.gserviceaccount.com

# Remove a caller permanently
python scripts/seed_identities.py delete \
  --identity my-ai-app@your-project.iam.gserviceaccount.com
```

All changes take effect within 60 seconds (identity cache TTL). Disabled status takes effect immediately.

> **Preview before writing** — add `--dry-run` to any command to see what would happen without touching Firestore.

> **Auto-provision mode** — set `identity_auto_provision = true` in `terraform.tfvars` and re-apply.
> Any IAP-authenticated caller gets default limits automatically on their first request.
> Tune individual callers with `seed_identities.py update` afterward.

### Configuring per-caller fallback chains (PT & quota resilience)

When Vertex AI returns a 429 (quota exceeded), the gateway walks an ordered fallback chain of models before returning an error. You configure this at onboarding:

```bash
# Enterprise caller with PT primary and pay-as-you-go fallbacks
python scripts/seed_identities.py create \
  --identity enterprise-app@your-project.iam.gserviceaccount.com \
  --tenant acme-corp \
  --models claude-sonnet-5 \
  --fallback-models "gemini-3.6-flash,gemini-3.5-flash-lite" \
  --rpm 500 --tpm 5000000 \
  --labels '{"tier":"enterprise","cost_center":"CC-001"}'
```

The `--fallback-models` flag takes a comma-separated ordered list. The gateway tries:
1. Primary model (`--models`) first
2. Each `--fallback-models` entry in order
3. Any remaining `allowed_models` not already in the chain

**Two 429 types are handled differently:**
- **PT quota exhausted** — `"Exceeded the Provisioned Throughput"` — skipped immediately (retrying won't help)
- **Shared quota (pay-as-you-go) 429** — transient, gateway tries next in chain

Non-quota errors (auth failures, bad requests) fail fast — the gateway does not walk the fallback chain for these.

**Update fallback chains anytime without a restart:**
```bash
python scripts/seed_identities.py update \
  --identity enterprise-app@your-project.iam.gserviceaccount.com \
  --fallback-models "claude-sonnet-5,gemini-3.6-flash,grok-4.20-reasoning"
```
Changes take effect within 60 seconds (identity cache TTL).

**Provisioned Throughput tier allocation pattern:**

| Caller tier | `--models` (primary) | `--fallback-models` |
|---|---|---|
| Enterprise | `claude-sonnet-5` (PT) | `gemini-3.6-flash,grok-4.20-reasoning` |
| Standard | `gemini-3.6-flash` | `gemini-3.5-flash-lite` |
| Dev/test | `gemini-3.5-flash-lite` | *(none)* |

Enterprise callers consume your PT capacity first. When PT is exhausted, they fall automatically to pay-as-you-go — no interruption to the caller. Usage for each tier is tracked separately via `custom_labels` in BigQuery.

---

## Step 8 — Send your first request

Get an IAP token for your caller. For a service account:

```bash
# Authenticate as the service account
gcloud auth activate-service-account \
    my-ai-app@your-project.iam.gserviceaccount.com \
    --key-file=key.json

IAP_TOKEN=$(gcloud auth print-identity-token \
    --audiences=YOUR_IAP_CLIENT_ID \
    --include-email)
```

For a user account (development):
```bash
IAP_TOKEN=$(gcloud auth print-identity-token \
    --audiences=YOUR_IAP_CLIENT_ID \
    --include-email)
```

**Call the gateway (let it choose the model):**

```bash
curl -s -X POST https://GATEWAY_IP/v1/chat/completions \
    -H "x-goog-iap-jwt-assertion: ${IAP_TOKEN}" \
    -H "Content-Type: application/json" \
    -d '{
        "messages": [
            {"role": "user", "content": "Write a Python function to sort a list of dictionaries by a key"}
        ]
    }' | jq .
```

**Request a specific model:**

```bash
curl -s -X POST https://GATEWAY_IP/v1/chat/completions \
    -H "x-goog-iap-jwt-assertion: ${IAP_TOKEN}" \
    -H "Content-Type: application/json" \
    -d '{
        "model": "claude-sonnet-4-6",
        "messages": [
            {"role": "system", "content": "You are a helpful assistant."},
            {"role": "user", "content": "Explain transformer attention in simple terms"}
        ],
        "max_tokens": 1024
    }' | jq .
```

**Response format (OpenAI ChatCompletion — for curl / OpenAI SDK callers):**

```json
{
  "id": "chatcmpl-a1b2c3d4e5f6",
  "object": "chat.completion",
  "created": 1743724800,
  "model": "claude-sonnet-4-6",
  "choices": [{
    "index": 0,
    "message": {
      "role": "assistant",
      "content": "Transformer attention is..."
    },
    "finish_reason": "stop"
  }],
  "usage": {
    "prompt_tokens": 28,
    "completion_tokens": 312,
    "total_tokens": 340
  }
}
```

The gateway supports three wire formats. Pick the SDK your application already uses — no changes to your existing code needed beyond pointing at the gateway URL.

**Using the OpenAI Python SDK:**

```python
import google.auth
import google.auth.transport.requests
from openai import OpenAI

def get_iap_token(audience: str) -> str:
    credentials, _ = google.auth.default()
    credentials.refresh(google.auth.transport.requests.Request())
    return credentials.token

GATEWAY_IP = "10.100.0.5"       # from terraform output gateway_url
IAP_AUDIENCE = "YOUR_CLIENT_ID"  # from Step 3

client = OpenAI(
    base_url=f"https://{GATEWAY_IP}/v1",
    api_key="unused",            # auth is via the IAP token header
    default_headers={
        "x-goog-iap-jwt-assertion": get_iap_token(IAP_AUDIENCE)
    },
)

response = client.chat.completions.create(
    messages=[{"role": "user", "content": "Write a Python quicksort"}],
    # Omit model to let the gateway route automatically, or specify:
    # model="claude-sonnet-5"
)
print(response.choices[0].message.content)
```

**Using the Anthropic Python SDK (POST /v1/messages):**

Apps that already use the Anthropic Python SDK can point at the gateway with no code changes. The gateway accepts the native Anthropic Messages API format and returns a native Anthropic response.

```python
import anthropic
import google.auth
import google.auth.transport.requests

def get_iap_token(audience: str) -> str:
    credentials, _ = google.auth.default()
    credentials.refresh(google.auth.transport.requests.Request())
    return credentials.token

GATEWAY_IP = "10.100.0.5"
IAP_AUDIENCE = "YOUR_CLIENT_ID"

client = anthropic.Anthropic(
    base_url=f"https://{GATEWAY_IP}",
    api_key="unused",                   # auth is via the IAP token header
    default_headers={
        "x-goog-iap-jwt-assertion": get_iap_token(IAP_AUDIENCE)
    },
)

message = client.messages.create(
    model="claude-sonnet-5",          # or any model in the caller's allowed list
    max_tokens=1024,
    system="You are a helpful coding assistant.",
    messages=[{"role": "user", "content": "Explain Python generators"}],
)
print(message.content[0].text)
```

The gateway returns a response in the Anthropic Messages API format:

```json
{
  "id": "msg_a1b2c3d4e5f6g7h8i9j0k1l2",
  "type": "message",
  "role": "assistant",
  "model": "claude-sonnet-5",
  "content": [{"type": "text", "text": "Python generators are..."}],
  "stop_reason": "end_turn",
  "usage": {"input_tokens": 22, "output_tokens": 287}
}
```

**Using the Vertex AI Python SDK / google-genai (native Vertex format):**

Apps already using the Vertex AI SDK or `google-genai` can route through the gateway by setting a custom endpoint. The gateway accepts the native Vertex AI `generateContent` format and returns a native Vertex response.

```python
from google import genai
from google.genai import types
import google.auth
import google.auth.transport.requests

def get_iap_token(audience: str) -> str:
    credentials, _ = google.auth.default()
    credentials.refresh(google.auth.transport.requests.Request())
    return credentials.token

GATEWAY_IP = "10.100.0.5"
IAP_AUDIENCE = "YOUR_CLIENT_ID"
PROJECT_ID = "your-gcp-project"
REGION = "global"

# Point the GenAI client at the gateway instead of aiplatform.googleapis.com
client = genai.Client(
    vertexai=True,
    project=PROJECT_ID,
    location=REGION,
    http_options=types.HttpOptions(
        base_url=f"https://{GATEWAY_IP}",
        headers={"x-goog-iap-jwt-assertion": get_iap_token(IAP_AUDIENCE)},
    ),
)

response = client.models.generate_content(
    model="gemini-3.6-flash",             # or any model in the caller's allowed list
    contents="Write a SQL query to find the top 10 customers by revenue",
    config=types.GenerateContentConfig(
        system_instruction="You are a database expert.",
        max_output_tokens=2048,
    ),
)
print(response.text)
```

The gateway returns a native Vertex AI `generateContent` response:

```json
{
  "candidates": [{
    "content": {"role": "model", "parts": [{"text": "SELECT customer_id..."}]},
    "finishReason": "STOP"
  }],
  "usageMetadata": {
    "promptTokenCount": 18,
    "candidatesTokenCount": 142,
    "totalTokenCount": 160
  }
}
```

> **Which format should I use?**
> Use the format that matches your existing SDK. If you are writing a new application, OpenAI format gives the widest compatibility with tooling and libraries.

---

## Step 9 — Customize model routing

Edit `service-extension/classifier_config.yaml` to define custom intents and
map them to models. This file controls how the gateway classifies prompts when
no explicit model is requested.

**Example: add a LEGAL_REVIEW intent**

```yaml
intents:
  CODE:
    description: "Code generation, debugging, APIs, scripts, SQL"
    model: claude-sonnet-5
  ANALYSIS:
    description: "Data analysis, research, reasoning, reports"
    model: grok-4.20-reasoning
  LEGAL_REVIEW:
    description: "Contract review, compliance checks, legal document analysis"
    model: claude-opus-5          # ← route legal tasks to Claude
  CREATIVE:
    description: "Writing, brainstorming, marketing copy"
    model: gemini-3.6-flash
  GENERAL:
    description: "Q&A, summarization, translation"
    model: gemini-3.6-flash

few_shot_examples:
  - user: "Review this NDA for unfavourable indemnification clauses"
    intent: LEGAL_REVIEW
  - user: "Does this clause comply with GDPR Article 17?"
    intent: LEGAL_REVIEW
  - user: "Write a Python function to parse JSON"
    intent: CODE
```

**Update at runtime** (no rebuild, no restart):

```bash
# Upload your config to GCS
gsutil cp service-extension/classifier_config.yaml \
    gs://YOUR_BUCKET/classifier-config.yaml

# Set the env var on the Cloud Run service
gcloud run services update ai-gateway-service-ext \
    --region us-central1 \
    --set-env-vars CLASSIFIER_CONFIG_GCS_URI=gs://YOUR_BUCKET/classifier-config.yaml
```

The service reads the new config on the next request — no downtime.

---

## Step 10 — View billing and usage

All requests produce a chargeback log entry in Cloud Logging (`ai-gateway-chargeback`).
Terraform exports these to BigQuery via a log sink — sinks always create their
own table named after the log, so real traffic lands in
`ai_gateway.ai_gateway_chargeback` with the raw Cloud Logging shape
(`timestamp` + `jsonPayload.*`), not the `usage_events` table (that one is just
a schema reference and stays empty). The table appears a few minutes after the
first matching log entry.

> **Before a demo, prime the table.** `custom_labels` are flattened into the log
> entry, so the first time a caller with a new label key (say `cost_center`) sends
> traffic, BigQuery has to widen the sink table's schema. Entries that arrive
> during that widening are dropped — the log entry exists in Cloud Logging but
> never reaches BigQuery. Send a few requests as each identity well before you
> need the rows, then re-run the query; once the column exists, everything lands.
> If a row is in Cloud Logging but missing from BigQuery, check the table schema
> before suspecting the gateway.

**Query token usage by cost center:**

```sql
SELECT
    jsonPayload.cost_center AS cost_center,
    jsonPayload.team        AS team,
    jsonPayload.model       AS model,
    SUM(CAST(jsonPayload.total_tokens  AS INT64)) AS total_tokens,
    SUM(CAST(jsonPayload.input_tokens  AS INT64)) AS input_tokens,
    SUM(CAST(jsonPayload.output_tokens AS INT64)) AS output_tokens,
    COUNT(*) AS request_count
FROM `YOUR_PROJECT.ai_gateway.ai_gateway_chargeback`
WHERE DATE(timestamp) BETWEEN '2026-04-01' AND '2026-04-30'
GROUP BY cost_center, team, model
ORDER BY total_tokens DESC;
```

**Query per-app usage:**

```sql
SELECT
    jsonPayload.identity  AS identity,
    jsonPayload.tenant_id AS tenant_id,
    SUM(CAST(jsonPayload.total_tokens AS INT64)) AS tokens,
    COUNT(*) AS requests
FROM `YOUR_PROJECT.ai_gateway.ai_gateway_chargeback`
WHERE DATE(timestamp) = CURRENT_DATE()
GROUP BY identity, tenant_id
ORDER BY tokens DESC;
```

**Or skip the SQL.** Terraform creates `ai_gateway.usage_events_view`, which
flattens `jsonPayload.*` into flat column names, and `scripts/query_usage.py`
queries it by default:

```bash
python3 scripts/query_usage.py summary --project YOUR_PROJECT --by tenant
python3 scripts/query_usage.py top     --project YOUR_PROJECT --days 30
python3 scripts/query_usage.py tail    --project YOUR_PROJECT --limit 20
```

The view is created at `terraform apply` time, but the sink table underneath it
only exists after the first chargeback entry — until then a query returns
"table not found" rather than zero rows. Send one request through the gateway
first.

---

## Managing Access

Use `scripts/seed_identities.py` for all day-to-day caller management. See [Step 7](#step-7--provision-caller-access) for the full command reference.

You can also edit records directly in the [Firestore Console](https://console.cloud.google.com/firestore) → collection `identities`. The document ID is the IAP email with `@` → `_at_` and `.` → `_`.

### Query usage logs

```bash
pip install google-cloud-bigquery
export GOOGLE_CLOUD_PROJECT=YOUR_PROJECT_ID

# Today's token usage by caller
python scripts/query_usage.py summary

# This month's top spenders
python scripts/query_usage.py top --days 30

# Last 50 requests for a specific caller
python scripts/query_usage.py tail --limit 50 \
  --identity my-ai-app@your-project.iam.gserviceaccount.com

# Custom SQL (use {table} as a placeholder for the usage table)
python scripts/query_usage.py sql \
  --query "SELECT model, COUNT(*) as n, SUM(total_tokens) as tokens FROM {table} WHERE DATE(timestamp)=CURRENT_DATE() GROUP BY model ORDER BY tokens DESC"
```

---

## Enabling Model Armor (Content Safety)

Model Armor scans prompts before they reach the model and responses before they
reach the caller. Blocked prompts return `403`. Blocked responses are replaced
with a safe placeholder — the caller always gets a `200`.

**Step 1 — Enable in Terraform:**

```hcl
# infra/terraform.tfvars
enable_model_armor        = true
model_armor_template_id   = "my-gateway-policy"
```

**Step 2 — Re-apply:**

```bash
cd infra && terraform apply
```

This creates a Model Armor template with the following filters enabled:
- Dangerous content (HIGH and above)
- Hate speech (HIGH and above)
- Harassment (MEDIUM and above)
- Sexually explicit content (HIGH and above)
- PII / sensitive data detection
- Prompt injection and jailbreak detection
- Malicious URI detection

**To customise filters**, edit `infra/modules/model-armor/main.tf` before applying.

---

## Enabling Redis for High-Scale Rate Limiting

Firestore rate limiting works well up to ~1,000 RPM. For higher throughput:

```hcl
# infra/terraform.tfvars
enable_redis         = true
redis_memory_size_gb = 2   # adjust based on number of tenants
```

```bash
cd infra && terraform apply
```

Terraform provisions a Memorystore Redis instance and updates the Service Extension
environment variables automatically. No code changes needed.

---

## Troubleshooting

### 401 Unauthenticated

The request is missing the `x-goog-iap-jwt-assertion` header or the IAP token has expired.

```bash
# Refresh the token
IAP_TOKEN=$(gcloud auth print-identity-token \
    --audiences=YOUR_IAP_CLIENT_ID --include-email)
```

Check that IAP is enabled on the backend service in [Cloud Console → IAP](https://console.cloud.google.com/security/iap).

### 403 Not registered in gateway

The caller's identity is not in the Firestore `identities` collection.

```bash
# Check if the identity exists
gcloud firestore documents list \
    --collection-id identities \
    --project YOUR_PROJECT_ID

# Provision the caller
python3 scripts/seed_identities.py create --project YOUR_PROJECT_ID \
    --identity CALLER_EMAIL --tenant TEAM_NAME \
    --models "gemini-3.6-flash" --rpm 50
```

### 403 Model not in allowed list

The caller requested a model not in their `allowed_models`. Either update their
identity record to include the model, or remove the explicit `model` field from
the request and let the gateway route automatically.

### 429 Rate limit exceeded

The caller has exceeded their RPM or TPM limit. Options:
1. Increase `rate_limit_rpm` / `rate_limit_tpm` in the caller's Firestore document
2. Implement retry with exponential backoff in the calling application (`retry_after: 60`)

### Service Extension logs

```bash
gcloud logging read \
    'resource.type="cloud_run_revision" AND resource.labels.service_name="ai-gateway-service-ext"' \
    --project YOUR_PROJECT_ID \
    --limit 50 \
    --format json | jq '.[] | {time: .timestamp, msg: .textPayload}'
```

### Chargeback logs

```bash
gcloud logging read \
    'logName="projects/YOUR_PROJECT_ID/logs/ai-gateway-chargeback"' \
    --project YOUR_PROJECT_ID \
    --limit 10 \
    --format json | jq '.[] | .jsonPayload'
```
