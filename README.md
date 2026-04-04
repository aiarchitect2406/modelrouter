# Model Router

> A self-hosted, production-ready AI model gateway for Google Cloud.
> One endpoint. Any model. Full visibility.

---

## The Problem

Teams building AI applications on Google Cloud face the same set of problems repeatedly:

- **Every app manages its own credentials** — service account keys scattered across codebases, no central revocation
- **No control over which models teams use** — one team runs expensive Opus for simple Q&A; another can't access the model they need
- **Rate limiting is DIY** — nothing stops a runaway agentic workflow from exhausting quota and affecting other apps
- **Zero billing visibility** — finance asks "how much did AI cost last month?" and the answer is "we don't know, by project"
- **No content guardrails** — prompt injection, PII leakage, and harmful content depend on each team implementing their own checks
- **Changing models breaks apps** — swap Gemini for Claude and every caller has to update their code and credentials

---

## What Model Router Does

Model Router sits between your upstream AI applications and Vertex AI. It is a single **internal HTTPS endpoint** that:

1. **Authenticates every caller** using Google IAP — no credentials in app code, works for humans and service accounts
2. **Enforces per-caller policies** — which models each app can use, rate limits (RPM + TPM), enabled/disabled
3. **Routes to the right model automatically** — classifies the intent of each prompt and picks the best model from the caller's allowed list
4. **Calls Vertex AI on behalf of the caller** — Gemini, Claude, Llama, Mistral — callers use their existing SDK format (OpenAI, Anthropic, or Vertex AI) without changing a line of code
5. **Logs chargeback events** with custom labels (team, cost center, environment) — queryable in BigQuery for billing reports
6. **Optionally sanitizes prompts and responses** via Google Cloud Model Armor

---

## Architecture

```mermaid
flowchart TD
    subgraph apps["Your Applications"]
        A1["Internal AI App\n(service account)"]
        A2["Agentic Workflow\n(service account)"]
        A3["Customer-facing App\n(service account)"]
    end

    subgraph gateway["Model Router · Google Cloud VPC"]
        direction TB
        ALB["Internal Application Load Balancer\nPOST /v1/chat/completions  ← OpenAI SDK\nPOST /v1/messages  ← Anthropic SDK\nPOST /v1/projects/.../generateContent  ← Vertex AI SDK"]
        IAP["Identity-Aware Proxy\nAuthN via Okta / Microsoft Entra / Google Workspace"]
        EXT["Service Extension\nCloud Run · gRPC callout"]
        FS[("Firestore\nIdentity Registry")]
        CLS["Gemini 2.5 Flash Lite\nIntent Classifier"]
        MA["Model Armor\nContent Safety · optional"]
        LOG["Cloud Logging\nChargeback Events"]
        BQ[("BigQuery\nUsage & Billing")]
    end

    subgraph vertex["Vertex AI · Model Garden"]
        M1["Gemini 2.5 Pro / Flash"]
        M2["Claude Sonnet · Opus · Haiku"]
        M3["Llama 4 Maverick · Scout"]
        M4["Mistral Medium · Small"]
    end

    A1 -->|"IAP token + JSON"| ALB
    A2 --> ALB
    A3 --> ALB
    ALB --> IAP
    IAP -->|"Unauthenticated → 401"| apps
    IAP -->|"JWT injected"| EXT
    EXT <-->|"Lookup identity\nrate limits · models · labels"| FS
    EXT -->|"Classify prompt"| CLS
    EXT -->|"optional"| MA
    EXT -->|"GenAI SDK"| M1
    EXT --> M2
    EXT --> M3
    EXT --> M4
    EXT -->|"Response in caller's format\n(OpenAI / Anthropic / Vertex)"| ALB
    EXT --> LOG
    LOG -->|"Export"| BQ
```

### Request flow

```mermaid
sequenceDiagram
    participant App as Upstream App
    participant ALB as Internal ALB + IAP
    participant Ext as Service Extension
    participant FS as Firestore
    participant LLM as Vertex AI

    App->>ALB: POST /v1/chat/completions (OpenAI)<br/>or POST /v1/messages (Anthropic)<br/>or POST /v1/.../generateContent (Vertex AI)<br/>x-goog-iap-jwt-assertion: <token>
    ALB->>ALB: IAP verifies token<br/>rejects if unauthenticated
    ALB->>Ext: gRPC callout (ext_proc)<br/>REQUEST_HEADERS
    Ext->>FS: Lookup caller identity<br/>(60s cache)
    FS-->>Ext: policy: allowed models,<br/>rate limits, labels
    Ext->>Ext: Check rate limit (RPM + TPM)
    ALB->>Ext: gRPC callout (ext_proc)<br/>REQUEST_BODY
    Ext->>Ext: Classify intent →<br/>select model
    Ext->>LLM: GenAI SDK call
    LLM-->>Ext: Response + token counts
    Ext->>Ext: Log chargeback event<br/>with custom labels
    Ext->>Ext: Serialize response in<br/>caller's original format
    Ext-->>ALB: ImmediateResponse 200<br/>OpenAI / Anthropic / Vertex JSON
    ALB-->>App: Response
```

---

## Components

### Mandatory

| Component | What it does |
|---|---|
| **Internal ALB** | Single HTTPS entry point for all callers. Runs on your VPC — not publicly reachable. |
| **IAP (Identity-Aware Proxy)** | Authenticates every caller at the ALB before any request reaches the gateway. Zero credentials in application code. |
| **Service Extension** | Cloud Run gRPC service. Implements all gateway logic: identity lookup, rate limiting, model routing, LLM calls, logging. |
| **Firestore** | Serverless document store. Holds the identity registry (who can call what, at what rate) and rate limit counters. |
| **Artifact Registry** | Stores the Docker images for Service Extension and Health Backend. |
| **Health Backend** | Minimal Cloud Run service (FastAPI). Required by the ALB as a configured backend. Receives only ALB health probes — no real traffic. |
| **VPC** | Network boundary. Can be created by Terraform or you can bring your own. |

### Optional

| Component | Enable with | What it adds |
|---|---|---|
| **Model Armor** | `enable_model_armor = true` | Scans prompts and responses for dangerous content, PII, prompt injection, and malicious URIs before they reach the model or the caller. |
| **Memorystore Redis** | `enable_redis = true` | Replaces Firestore for rate limiting. Required for workloads above ~1,000 RPM. Sub-millisecond latency vs ~10ms Firestore. |
| **BigQuery export** | Provisioned by default | Exports every chargeback log entry to `ai_gateway.usage_events`. Query by cost center, team, or model for billing reports. |
| **Custom classifier config** | `classifier_config_gcs_uri` | Override the default routing rules (intents, few-shot examples, model mappings) at runtime from GCS without rebuilding the container. |
| **Auto-provisioning** | `identity_auto_provision = true` | Any IAP-authenticated caller gets default rate limits automatically. No pre-registration needed; override specific callers in Firestore. |

---

## Supported Models

All models are accessed via the **Google GenAI SDK** through Vertex AI.
Callers can use any of three supported wire formats — the gateway translates internally and routes to the right model.

| Provider | Model | Gateway ID | Best for |
|---|---|---|---|
| Google | Gemini 2.5 Pro | `gemini-2.5-pro` | Complex reasoning, code, multimodal |
| Google | Gemini 2.5 Flash | `gemini-2.5-flash` | High-throughput, cost-efficient |
| Google | Gemini 2.5 Flash Lite | `gemini-2.5-flash-lite` | Classification, simple tasks (used internally for routing) |
| Anthropic | Claude Sonnet 4.6 | `claude-sonnet-4-6` | Balanced reasoning and coding |
| Anthropic | Claude Opus 4.6 | `claude-opus-4-6` | Most capable, complex multi-step tasks |
| Anthropic | Claude Haiku 4.5 | `claude-haiku-4-5` | Fastest, extraction, Q&A |
| Meta | Llama 4 Maverick | `llama-4-maverick` | Large multimodal, strong open-model performance |
| Meta | Llama 4 Scout | `llama-4-scout` | Long context, cost-effective |
| Meta | Llama 3.3 70B | `llama-3.3-70b` | General-purpose open model |
| Mistral | Mistral Medium 3 | `mistral-medium-3` | Multilingual, code |
| Mistral | Mistral Small 3.1 | `mistral-small-3-1` | Fast inference, lower cost |

> All partner models (Claude, Llama, Mistral) are accessed via
> [Vertex AI Model Garden](https://cloud.google.com/vertex-ai/generative-ai/docs/partner-models/use-partner-models).
> No separate API keys or provider accounts are needed — billing goes through your GCP project.

### How model selection works

```mermaid
flowchart LR
    A["Incoming request"] --> B{Explicit model\nin request body?}
    B -->|"Yes:\n{model: claude-sonnet-4-6}"| C{Model in caller's\nallowed list?}
    C -->|No| D["403 Not allowed"]
    C -->|Yes| E["Call that model"]
    B -->|No| F["Gemini 2.5 Flash Lite\nclassifies intent"]
    F --> G{Intent}
    G -->|CODE / ANALYSIS| H["Preferred model\nfrom intent config\ne.g. gemini-2.5-pro"]
    G -->|CREATIVE / GENERAL| I["Preferred model\nfrom intent config\ne.g. gemini-2.5-flash"]
    H --> J{In caller's\nallowed list?}
    I --> J
    J -->|Yes| E
    J -->|No| K["First model in\ncaller's allowed list"]
    K --> E
```

**To use a specific model**, include it in the request body:
```json
{"model": "claude-sonnet-4-6", "messages": [...]}
```

**To let the gateway pick**, omit the `model` field. The gateway classifies the prompt
and picks the best model from the caller's `allowed_models` list in Firestore.

---

## User Guide

### Prerequisites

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

### Step 1 — Clone the repository

```bash
git clone https://github.com/aiarchitect2406/modelrouter.git
cd modelrouter
```

---

### Step 2 — Enable required APIs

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

### Step 3 — Configure IAP credentials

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

### Step 4 — Build and push container images

```bash
./scripts/build_and_push.sh YOUR_PROJECT_ID us-central1
```

This builds two Docker images and pushes them to Artifact Registry:
- `ai-gateway/service-extension:latest` — the core gateway
- `ai-gateway/health-backend:latest` — the ALB health probe target

---

### Step 5 — Configure Terraform

```bash
cp infra/terraform.tfvars.example infra/terraform.tfvars
```

Edit `infra/terraform.tfvars` with your values:

```hcl
project_id            = "your-gcp-project-id"
region                = "us-central1"
service_ext_image     = "us-central1-docker.pkg.dev/your-gcp-project-id/ai-gateway/service-extension:latest"
health_backend_image  = "us-central1-docker.pkg.dev/your-gcp-project-id/ai-gateway/health-backend:latest"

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

---

### Step 6 — Deploy

```bash
cd infra
terraform init
terraform plan   # review what will be created
terraform apply  # type "yes" to confirm
```

Terraform creates all resources in one pass (~5–8 minutes). At the end, it outputs:

```
gateway_url           = "https://10.100.0.5"    ← internal ALB IP
service_ext_url       = "https://ai-gateway-service-ext-xxx.run.app"
artifact_registry_url = "us-central1-docker.pkg.dev/your-project/ai-gateway"
bigquery_table        = "your-project.ai_gateway.usage_events"
seed_command_example  = "python scripts/seed_identities.py ..."
```

Note the `gateway_url` — this is what your upstream apps call.

---

### Step 7 — Provision caller access

Each caller (a service account for an AI app, or a user email) needs a record in the identity registry before it can use the gateway.

**Provision a service account (for an AI app or agentic workflow):**

```bash
python scripts/seed_identities.py \
    --project YOUR_PROJECT_ID \
    --identity my-ai-app@your-project.iam.gserviceaccount.com \
    --tenant search-team \
    --models "gemini-2.5-pro,gemini-2.5-flash,claude-sonnet-4-6" \
    --rpm 200 \
    --tpm 2000000 \
    --labels '{"env":"prod","cost_center":"CC-001","team":"search"}'
```

**Provision a human user (for interactive apps):**

```bash
python scripts/seed_identities.py \
    --project YOUR_PROJECT_ID \
    --identity alice@your-company.com \
    --tenant platform-team \
    --models "gemini-2.5-flash" \
    --rpm 50 \
    --labels '{"env":"dev","cost_center":"CC-002","team":"platform"}'
```

**Key fields:**

| Field | Description |
|---|---|
| `identity` | IAP email — service account or user email |
| `tenant` | Logical group name for billing grouping |
| `models` | Comma-separated list of model IDs this caller is allowed to use |
| `rpm` | Maximum requests per minute |
| `tpm` | Maximum tokens per minute |
| `labels` | Custom key-value pairs that appear in every chargeback log (use for cost center, team, product) |

> **Alternative — auto-provision mode:** Set `identity_auto_provision = true` in `terraform.tfvars`
> and re-apply. Any IAP-authenticated caller gets default limits on first request.
> You can then override individual callers in Firestore with higher limits or broader model access.

---

### Step 8 — Send your first request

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
    # model="gemini-2.5-pro"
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
    model="claude-sonnet-4-6",          # or any model in the caller's allowed list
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
  "model": "claude-sonnet-4-6",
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
REGION = "us-central1"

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
    model="gemini-2.5-pro",             # or any model in the caller's allowed list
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

### Step 9 — Customize model routing

Edit `service-extension/classifier_config.yaml` to define custom intents and
map them to models. This file controls how the gateway classifies prompts when
no explicit model is requested.

**Example: add a LEGAL_REVIEW intent**

```yaml
intents:
  CODE:
    description: "Code generation, debugging, APIs, scripts, SQL"
    model: gemini-2.5-pro
  ANALYSIS:
    description: "Data analysis, research, reasoning, reports"
    model: gemini-2.5-pro
  LEGAL_REVIEW:
    description: "Contract review, compliance checks, legal document analysis"
    model: claude-sonnet-4-6          # ← route legal tasks to Claude
  CREATIVE:
    description: "Writing, brainstorming, marketing copy"
    model: gemini-2.5-flash
  GENERAL:
    description: "Q&A, summarization, translation"
    model: gemini-2.5-flash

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

### Step 10 — View billing and usage

All requests produce a chargeback log entry in Cloud Logging. Terraform exports
these to BigQuery automatically.

**Query token usage by cost center:**

```sql
SELECT
    cost_center,
    team,
    model,
    SUM(total_tokens)  AS total_tokens,
    SUM(input_tokens)  AS input_tokens,
    SUM(output_tokens) AS output_tokens,
    COUNT(*)           AS request_count
FROM `YOUR_PROJECT.ai_gateway.usage_events`
WHERE DATE(timestamp) BETWEEN '2026-04-01' AND '2026-04-30'
GROUP BY cost_center, team, model
ORDER BY total_tokens DESC;
```

**Query per-app usage:**

```sql
SELECT
    identity,
    tenant_id,
    SUM(total_tokens) AS tokens,
    COUNT(*)          AS requests
FROM `YOUR_PROJECT.ai_gateway.usage_events`
WHERE DATE(timestamp) = CURRENT_DATE()
GROUP BY identity, tenant_id
ORDER BY tokens DESC;
```

---

## Managing Access

### Update a caller's allowed models or rate limits

Open [Firestore Console](https://console.cloud.google.com/firestore) → database `(default)` → collection `identities`.

Find the document for the caller (document ID is the email with `@` replaced by `_at_` and `.` by `_`).

Edit any field directly in the console. Changes take effect within 60 seconds (the identity cache TTL).

Or update via the CLI:

```bash
# Increase rate limit for a service account
python scripts/seed_identities.py \
    --project YOUR_PROJECT_ID \
    --identity my-ai-app@your-project.iam.gserviceaccount.com \
    --tenant search-team \
    --models "gemini-2.5-pro,gemini-2.5-flash,claude-sonnet-4-6,claude-opus-4-6" \
    --rpm 500 \
    --labels '{"env":"prod","cost_center":"CC-001","team":"search"}'
```

### Disable a caller temporarily

In Firestore, set `enabled = false` on the identity document. The caller receives
`403 Access disabled` immediately (no cache — disabled status is always live).

### Remove a caller

Delete the identity document from Firestore. The caller will receive `403 Not registered`
on their next request (after the 60-second cache TTL expires).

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
python scripts/seed_identities.py --project YOUR_PROJECT_ID \
    --identity CALLER_EMAIL --tenant TEAM_NAME \
    --models "gemini-2.5-flash" --rpm 50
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
