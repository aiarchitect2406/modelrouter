# Model Router

> Repurposing and reusing **Google Cloud Application Load Balancer (ALB) + Service Extensions** to solve enterprise model routing, zero-trust governance, and chargeback.
> One private endpoint. Every model on Gemini Enterprise Agent Platform. Per-customer billing data. Zero custom proxy maintenance.

```mermaid
flowchart LR
    classDef caller fill:#f8f9fa,stroke:#5f6368,stroke-width:2px,color:#202124;
    classDef ingress fill:#e8f0fe,stroke:#4285f4,stroke-width:2px,color:#1a73e8;
    classDef control fill:#feefc3,stroke:#fbbc04,stroke-width:2px,color:#b06000;
    classDef models fill:#f3e8fd,stroke:#a142f4,stroke-width:2px,color:#7627bb;

    APP["ISV SaaS Apps / Callers\n(OpenAI / Anthropic / Vertex SDKs)"]:::caller
    ALB["Google Cloud ALB\n(L7 Load Balancer Ingress)"]:::ingress
    EXT["Service Extensions\n(Cloud Run Callout)"]:::control
    MODELS["Gemini Enterprise Agent Platform & Model Garden\n(Google Models · Partner MaaS · Open Weight)"]:::models

    APP --> ALB --> EXT --> MODELS
```

---

## Table of Contents

- [Quick Start](#quick-start--3-steps-to-your-first-llm-call)
- [Problem Solved Using The Solution](#problem-solved-using-the-solution)
- [Why Model Router?](#why-model-router)
- [Architecture & GCP Native Integration](#architecture)
- [Who this is for](#who-this-is-for)
- [What you get](#what-you-get)
- [Deployment model](#deployment-model)
- [How callers authenticate](#how-callers-authenticate)
- [What app developers do](#what-app-developers-do)
- [Supported models](#supported-models)
- [Provisioned Throughput & Smart Fallback](#provisioned-throughput--smart-fallback)
- [Semantic Caching](#semantic-caching)
- [Custom Models and Fine-tuned Endpoints](#custom-models-and-fine-tuned-endpoints)
- [How model routing works](#how-model-routing-works)
- [Billing and chargeback](#billing-and-chargeback)
- [Managing callers](#managing-callers)
- [Deployment topologies](#deployment-topologies)
- [What Terraform deploys](#what-terraform-deploys)
- [Optional capabilities](#optional-capabilities)
- [Performance characteristics](#performance-characteristics)
- [Multi-tenancy and isolation](#multi-tenancy-and-isolation)
- [Limitations and known constraints](#limitations-and-known-constraints)
- [Deployment guide](#deployment-guide)

---

## Quick Start — 3 steps to your first LLM call

```bash
# 1. Deploy (one-time, ~6 minutes)
./scripts/build_and_push.sh YOUR_PROJECT_ID us-central1
cd infra && terraform init && terraform apply

# 2. Register your first caller
python scripts/seed_identities.py create \
  --project YOUR_PROJECT_ID \
  --identity app@your-project.iam.gserviceaccount.com \
  --tenant my-team \
  --models gemini-3.6-flash \
  --rpm 100

# 3. Call from your app — works with any SDK (OpenAI, Anthropic, Vertex AI, or plain HTTP)
# Example using the OpenAI SDK pointing at the gateway instead of OpenAI:
from openai import OpenAI
client = OpenAI(base_url="https://GATEWAY_IP/v1", api_key="unused",
                default_headers={"x-goog-iap-jwt-assertion": iap_token})
client.chat.completions.create(model="gemini-3.6-flash",
                               messages=[{"role":"user","content":"Hello"}])
```

→ **[Full deployment guide](user-guide.md)**

---

## Problem Solved Using The Solution

When SaaS providers (ISVs) integrate Agentic or Generative AI into their applications, they act as a gateway for their enterprise customers (tenants). Model Router delivers a simple, scalable, click-to-deploy solution leveraging existing **Google Cloud ALB + Service Extensions** directly inside the ISV's Google Cloud VPC—providing real-time traffic routing, token tracking, and local failover across Google models, partner Model-as-a-Service (MaaS), open-weight models, and custom endpoints with virtually zero added latency.

| Core ISV Problem | How Cloud ALB Gateway Solves It |
|---|---|
| **1. Tenant Chargebacks & Metering** | Injects tenant headers and counts tokens locally at the data plane with zero latency overhead. |
| **2. Multi-Region Resilience** | Automatically splits, rate-limits, and fails over traffic across multiple regions natively inside their VPC. |
| **3. Zero-Trust Data Governance** | Deploys completely inside the ISV’s secure Google Cloud boundary—data never leaves their VPC. |
| **4. Vendor Lock-In & Margin Control** | Serves as a single, unified endpoint that routes to any model backend based on cost and performance rules. |
| **5. Migrations from OpenAI & Anthropic models** | Provides a transient layer to easily point at Gemini Enterprise Agent Platform models for AI apps developed with OpenAI or Anthropic SDKs without application refactoring. |

---

## Why Model Router?

Model Router is **not a proprietary custom proxy**. It is an architectural design pattern that **repurposes Google Cloud's enterprise infrastructure**:

1. **Google Cloud Application Load Balancer (ALB)**: Native GCP L7 ingress handling global/regional traffic, SSL termination, DDoS protection, and 99.99% availability SLA out of the box.
2. **Identity-Aware Proxy (IAP)**: Edge authentication that federates with Okta, Microsoft Entra ID, and Google Workspace. Unauthenticated requests are rejected at the network boundary before reaching compute.
3. **Service Extensions / Cloud Run Callout**: Intercepts requests directly at the ALB layer to execute model selection, rate limiting, semantic caching, fallback chain walking, Model Armor safety checks, and BigQuery chargeback logging.

Managed gateways like OpenRouter and Vercel AI Gateway run as third-party SaaS. Model Router keeps **100% of your data, traffic, and credentials inside your GCP project and VPC**.

| | Model Router | LiteLLM Proxy | OpenRouter | Vercel AI Gateway |
|---|---|---|---|---|
| Deployment | Self-hosted on GCP (VPC, Cloud Run) | Self-hosted (any) | Managed cloud | Managed cloud |
| Auth model | **Google IAP — enterprise identity federation (Okta, Entra ID, Google Workspace), no API keys** | Virtual keys | Credit-based API key | Account API key |
| Scalability & reliability | **Google Cloud ALB — auto-scales, 99.99% SLA, DDoS protection included** | App-level, manual scale | Managed (shared) | Managed (shared) |
| SDK compatibility | **OpenAI, Anthropic, Vertex AI SDKs — zero code changes, format auto-detected** | OpenAI-compatible | OpenAI-compatible | OpenAI-compatible |
| Per-caller policies | Allowed models, RPM, TPM, enable/disable per identity | Per-key budgets | Account-level limits | None |
| Model coverage | **Gemini Enterprise Agent Platform + Model Garden + open-weight GKE + custom endpoints** | 100+ providers | 300+ models | 100+ models |
| Chargeback billing | BigQuery export with ISV-defined custom labels per caller | Tag-based cost tracking | Credit ledger | Unified billing |
| Data stays in your GCP | Yes — VPC-native, no data leaves your project | Yes (self-hosted) | No | No |
| Content safety | Google Model Armor (RAI, PII, prompt injection, jailbreak) | Guardrails plugin | Built-in guardrails | None |
| Custom/fine-tuned models | Vertex AI prediction endpoints + GKE-hosted vLLM/TGI | Via config | No | No |
| Streaming | Yes | Yes | Yes | Yes |
| Semantic caching | **Yes — Firestore Vector Search, no Redis needed, configurable similarity threshold** | External cache required | No | No |
| PT / quota-aware fallback | **Yes — per-caller ordered chains; PT 429 skipped immediately, shared quota retried** | Router with fallbacks | Provider fallback only | Provider failover only |


---

## Who this is for

You are a **platform or infrastructure engineer at an ISV** who needs to give your internal engineering teams and/or your SaaS customers access to large language models — in a controlled, auditable, cost-tracked way.

You don't want every team managing their own Vertex AI credentials, building their own rate limiters, or figuring out which model to use for which task. You want one central gateway that you control, and a simple way to onboard each caller with their own policies.

---

## What you get

| Feature | What it means for your platform |
|---|---|
| **Single HTTPS endpoint** | Every internal team and customer app calls one URL. No per-team infrastructure. No model-specific endpoints to manage. |
| **Zero credential management** | IAP handles authentication. Callers carry a Google identity token — no API keys to rotate, no service account JSON files to distribute or secure. |
| **Per-caller access control** | Each caller gets their own policy: which models they can use, RPM and TPM rate limits, and an enabled/disabled toggle that takes effect within 60 seconds. Manage it all via the Admin API — no console access needed. |
| **Automatic model routing** | Callers can omit the model name. The gateway classifies the prompt intent (CODE, ANALYSIS, CREATIVE, GENERAL) and picks the best model from their allowed list. Explicit model selection also supported. |
| **Automatic model fallback** | If the selected model returns an error, the gateway automatically retries with the next model in the caller's `allowed_models` list. No client-side retry logic needed. |
| **Semantic caching** | Semantically similar requests are served from cache using Firestore Vector Search. Reduces cost and latency for repetitive queries — no Redis required. |
| **Streaming responses** | Full SSE streaming support (`stream: true`) for OpenAI-format requests. Responses arrive token-by-token with no gateway buffering. |
| **OpenAI, Anthropic & Vertex AI SDK compatible** | Apps using any of the three major SDK wire formats work **without code changes**. Point the base URL at the gateway and set the IAP token — the gateway auto-detects the format and responds in kind. OpenAI apps, Anthropic apps, Vertex AI apps, and custom HTTP clients all work against the same endpoint. |
| **Chargeback data out of the box** | Every request is logged to Cloud Logging and exported to BigQuery with caller identity, model, token counts, and your custom labels (`customer_id`, `cost_center`, `team`). Query it directly for billing or cost allocation. |
| **All Vertex AI models via one GCP bill** | Gemini, Claude, Llama, Mistral, Codestral, Jamba — all through your Vertex AI quota. No separate provider agreements, no separate API keys, no separate bills. |
| **Custom and fine-tuned models** | Route traffic to your own Vertex AI prediction endpoints (fine-tuned models) or models deployed on GKE via the same gateway. Callers use the same API — they never know where the model runs. |
| **Content safety (optional)** | Enable Google Cloud Model Armor to scan every prompt and response for PII, harmful content, and prompt injection — without any changes to caller code. |
| **Scales to zero** | Cloud Run and Cloud Functions are pay-per-request. No idle compute cost. Scales up automatically under load. |

---

## Deployment model

You deploy **one instance of Model Router per environment** (e.g. one for production, one for staging). It runs entirely inside your GCP VPC. All callers — whether internal engineering teams or your SaaS customers — point their apps at the same gateway URL.

```
Your GCP VPC
┌─────────────────────────────────────────────────────────┐
│                                                         │
│   Internal App A  ──┐                                   │
│   Internal App B  ──┤──→  Model Router  ──→  Vertex AI  │
│   Customer App X  ──┤         (one endpoint)            │
│   Customer App Y  ──┘                                   │
│                                                         │
└─────────────────────────────────────────────────────────┘
```

Each caller is registered in the gateway with its own policy:
- Which models it can use
- How many requests per minute (RPM) and tokens per minute (TPM) it's allowed
- Custom labels for billing (e.g. `customer_id`, `team`, `cost_center`, `environment`)

---

## How callers authenticate

Model Router uses **Google Identity-Aware Proxy (IAP)** as the authentication layer. IAP sits in front of the gateway at the load balancer — unauthenticated requests never reach the gateway at all.

IAP supports three identity types out of the box:

| Caller type | Identity | Typical use case |
|---|---|---|
| **Service account** | `my-app@my-project.iam.gserviceaccount.com` | Internal AI apps, agentic workflows, SaaS customer integrations |
| **Google Workspace user** | `alice@your-company.com` | Developer tools, internal chatbots, admin consoles |
| **Federated identity** | Any email via Okta or Microsoft Entra ID | ISV employees or customers using an existing enterprise IDP |

The caller attaches an IAP identity token to each request. The gateway reads the token, looks up the caller's policy in Firestore, and enforces it. No API keys. No credentials in application code.

**Federated identity providers:** IAP can be configured to accept tokens from Okta, Microsoft Entra ID (Active Directory), or any OIDC-compliant provider. This means your customers' service accounts — even if they live outside GCP — can authenticate through their existing identity infrastructure.

---

## What app developers do

From a developer's perspective, using Model Router is three steps:

**1. Get an IAP identity token** (once, at app startup):
```python
import google.auth
import google.auth.transport.requests

credentials, _ = google.auth.default()
credentials.refresh(google.auth.transport.requests.Request())
iap_token = credentials.token
```

**2. Point your existing SDK at the gateway URL:**
```python
# OpenAI SDK — no other code changes needed
from openai import OpenAI

client = OpenAI(
    base_url="https://GATEWAY_IP/v1",
    api_key="unused",
    default_headers={"x-goog-iap-jwt-assertion": iap_token},
)
```

**3. Call as normal:**
```python
response = client.chat.completions.create(
    messages=[{"role": "user", "content": "Summarize this document..."}],
    # Omit model — gateway picks the best one for this prompt type
    # Or specify: model="gemini-2.5-pro"
    # Stream token by token:
    # stream=True
)
print(response.choices[0].message.content)
```

The same pattern works for the **Anthropic SDK** (`POST /v1/messages`) and the **Vertex AI / google-genai SDK** (`POST /v1/projects/.../generateContent`). The gateway detects the format from the request path and returns a response in the same format — the app never knows a gateway is in the path.

---

## Supported models

All models are accessed through **Vertex AI** — one GCP billing account, no separate provider agreements needed. Partner models (Claude, Llama, Mistral, etc.) must be enabled in Vertex AI Model Garden for your GCP project before use.

### Approved Vertex AI Model Garden Catalog (Global Endpoints)

> Model Router strictly routes global endpoint traffic to the following verified models from Vertex AI Model Garden (`VERTEX_REGION=global`):

| Gateway model ID | Publisher | Best for |
|---|---|---|
| `gemini-3.6-flash` | Google | Frontier multimodal, agentic reasoning, fast creative & general Q&A |
| `gemini-3.5-flash-lite` | Google | Ultra-fast, cost-efficient; internal intent classification & routing |
| `claude-opus-5` | Anthropic | Frontier reasoning, complex multi-step tasks, agentic workflows |
| `claude-sonnet-5` | Anthropic | Enterprise agentic coding, tools, software engineering |
| `grok-4.20-reasoning` | xAI | Deep mathematical reasoning, complex data analysis & research |

### Adding new models

Every model in Vertex AI Model Garden can be added to the gateway by editing `gateway/classifier_config.yaml` — no container rebuild required when you use the GCS override (`CLASSIFIER_CONFIG_GCS_URI`).

---

## Provisioned Throughput & Smart Fallback

### The problem
When a model hits a quota limit (Vertex AI returns `429 RESOURCE_EXHAUSTED`), your caller's app fails — bad UX, retries storm the system. This is worse with Provisioned Throughput (PT): when you exhaust your purchased GSUs, Vertex AI sends `"Too many requests. Exceeded the Provisioned Throughput"` immediately, with no point in retrying.

### What the gateway does
The gateway catches 429 errors from Vertex AI and **automatically walks a per-caller fallback chain** — trying each model in order until one succeeds. Callers never see a 429; they get a response from the best available model. Fallback events are logged to BigQuery for observability.

```
Primary model (PT tier)
    ↓ 429: PT quota exhausted (immediate)
Fallback 1 (pay-as-you-go, same capability tier)
    ↓ 429: shared quota temporarily full
For more languages (Go, Java, cURL, LangChain), see [user-guide.md](user-guide.md).

---

## Key features

### Fallback chains (never fail on a 429)

When a caller's primary model hits a `429 Too Many Requests` rate limit, the gateway transparently retries down their ordered fallback list before returning an error:

```bash
# Enterprise caller: PT-tier primary, pay-as-you-go fallbacks
python scripts/seed_identities.py create \
  --identity enterprise-app@project.iam.gserviceaccount.com \
  --tenant acme-corp \
  --models claude-sonnet-5 \
  --fallback-models "gemini-3.6-flash,grok-4.20-reasoning" \
  --labels '{"tier":"enterprise","cost_center":"CC-001"}'

# Standard caller: flash primary, lite fallback
python scripts/seed_identities.py create \
  --identity standard-app@project.iam.gserviceaccount.com \
  --tenant acme-corp \
  --models gemini-3.6-flash \
  --fallback-models "gemini-3.5-flash-lite" \
  --labels '{"tier":"standard","cost_center":"CC-002"}'
```

Update an existing caller's fallback chain any time:
```bash
python scripts/seed_identities.py update \
  --identity enterprise-app@project.iam.gserviceaccount.com \
  --fallback-models "claude-sonnet-5,gemini-3.6-flash,grok-4.20-reasoning"
```

### Provisioned Throughput tier routing

ISVs buy PT for specific models (e.g. 50 GSUs for `claude-sonnet-5`). Allocate that capacity to callers by tier:

| Caller tier | `allowed_models` (primary) | `fallback_models` |
|---|---|---|
| Enterprise | `claude-sonnet-5` (PT) | `gemini-3.6-flash`, `grok-4.20-reasoning` |
| Standard | `gemini-3.6-flash` | `gemini-3.5-flash-lite` |
| Dev/test | `gemini-3.5-flash-lite` | *(none)* |

Enterprise callers get PT capacity first. When PT is exhausted, they automatically fall to pay-as-you-go at the same capability tier — no interruption. Standard callers never touch PT. Each tier's usage is tracked separately via `custom_labels` in BigQuery.

All models with `pt_eligible: true` in `classifier_config.yaml` support PT ordering via the [Vertex AI console](https://console.cloud.google.com/vertex-ai/provisioned-throughput).

---

## Semantic Caching

The gateway includes **built-in semantic caching** backed by Firestore Vector Search — no Redis or external cache needed. Semantically similar prompts (within a configurable similarity threshold) are served from cache, skipping the model call entirely.

**How it works:**
1. On each request, the gateway embeds the prompt using `text-embedding-004` (Vertex AI)
2. Firestore vector search finds the nearest cached prompt using cosine similarity
3. If similarity ≥ threshold (default: 0.95), the cached response is returned immediately
4. On a miss, the LLM is called and the response is stored in Firestore for future hits

**Enabling (it's on by default):**

Semantic caching requires the Firestore vector index created by Terraform. After `terraform apply`, it's active automatically. Set in Cloud Run environment variables:

```bash
ENABLE_SEMANTIC_CACHE=true   # default — enable semantic cache
ENABLE_SEMANTIC_CACHE=false  # disable (e.g. for dev/test or latency-sensitive paths)
```

**What gets cached:** The full LLM response text, keyed by the embedding of the user prompt. System messages are not included in the cache key — only the user-facing prompt.

**When it helps most:** High-repetition workloads — customer support bots, FAQ systems, document Q&A, coding assistants with common patterns. Latency drops from ~800ms to ~50ms on cache hits.

**Tuning the threshold:** The default 0.95 cosine similarity is conservative (very similar prompts only). Lower it to cache more aggressively; raise it toward 1.0 to require near-exact matches. This is set in `gateway/semantic_cache.py:36`.

---

## Custom Models and Fine-tuned Endpoints

Model Router supports routing to models outside the standard MaaS catalog:

### Vertex AI Prediction Endpoints

Route to any model deployed to a Vertex AI prediction endpoint — fine-tuned Gemini models, OSS models from Model Garden, or custom training jobs. These endpoints are accessed with automatic Google auth from the gateway's service account.

Add to `classifier_config.yaml`:
```yaml
my-finetuned-gemini:
  publisher: vertex_endpoint
  endpoint_url: "https://us-central1-aiplatform.googleapis.com/v1/projects/MY_PROJECT/locations/us-central1/endpoints/MY_ENDPOINT_ID/chat/completions"
  model_name: "my-finetuned-gemini"
  description: "Fine-tuned Gemini for customer support classification"
```

The endpoint must support the [Vertex AI OpenAI-compatible API](https://cloud.google.com/vertex-ai/generative-ai/docs/model-reference/openai-api). This is available for vLLM-based deployments from Model Garden.

### GKE-Hosted Models (vLLM, TGI, or any OpenAI-compatible server)

Route to models running on GKE inside your VPC — reachable via Serverless VPC Access from Cloud Run. Supports vLLM, Text Generation Inference (TGI), SGLang, or any server implementing `POST /v1/chat/completions`.

Add to `classifier_config.yaml`:
```yaml
llama-3.1-8b-gke:
  publisher: openai_compatible
  endpoint_url: "http://llama-service.ai-models.svc.cluster.local:8000/v1/chat/completions"
  model_name: "meta-llama/Llama-3.1-8B-Instruct"
  description: "Llama 3.1 8B on GKE with vLLM"
  auth_token_env: ""  # optional: name of env var containing a bearer token
```

Then register the model ID with any caller's `allowed_models`:
```bash
curl -X PATCH $ADMIN_URL/callers/app_at_customer_iam_gserviceaccount_com \
  -H "x-admin-api-key: $ADMIN_KEY" \
  -H "Content-Type: application/json" \
  -d '{"allowed_models": ["gemini-2.5-flash", "llama-3.1-8b-gke"]}'
```

Callers use the same OpenAI SDK API — they never know whether the model runs on Vertex AI MaaS, a Vertex AI prediction endpoint, or on GKE. The gateway handles routing, authentication, and response normalization transparently.

**Serving frameworks supported on GKE:**
- [vLLM](https://docs.vllm.ai/) — best throughput, supports continuous batching
- [Text Generation Inference (TGI)](https://huggingface.co/docs/text-generation-inference) — HuggingFace's optimized server
- [SGLang](https://github.com/sgl-project/sglang) — structured generation, high performance
- [Triton Inference Server + TensorRT-LLM](https://github.com/NVIDIA/TensorRT-LLM) — maximum GPU utilization

> For deploying OSS models on GKE, see [Google's GKE AI/ML tutorials](https://cloud.google.com/kubernetes-engine/docs/tutorials/serve-gemma-gpu-vllm) for serving options including Spot VMs and GPU reservations.

---

## How model routing works

When a caller omits the `model` field, the gateway classifies the prompt using **Gemini 3.5 Flash-Lite** (global endpoint) and routes to the best available model from the caller's allowed list:

| Intent | Example prompts | Default model |
|---|---|---|
| `CODE` | "Write a function to...", "Debug this error..." | `claude-sonnet-5` |
| `ANALYSIS` | "Analyze this data...", "Compare these options..." | `grok-4.20-reasoning` |
| `CREATIVE` | "Write a blog post...", "Brainstorm names for..." | `gemini-3.6-flash` |
| `GENERAL` | "Summarize this...", "Translate to French..." | `gemini-3.6-flash` |

If the intent's preferred model is not in the caller's `allowed_models`, the gateway falls back to the first model in their allowed list. If the LLM call itself fails, the gateway automatically retries with the next model in the caller's list before returning an error.

When a caller specifies a model explicitly, the gateway checks it against their allowed list and calls it directly — no classification needed.

You can customise the intents, add your own (e.g. `LEGAL_REVIEW`, `CUSTOMER_SUPPORT`), and map them to specific models — all without rebuilding the container. See [user-guide.md](user-guide.md) for details.

---

## Billing and chargeback

Every request produces a structured log entry in Cloud Logging, automatically exported to BigQuery. The log includes:

- Caller identity and tenant
- Model used and intent classified
- Input tokens, output tokens, total tokens
- Your custom labels — whatever fields matter for your billing model (e.g. `customer_id`, `cost_center`, `team`, `environment`, `product_line`)

You define the custom labels per caller when you register them. They appear on every log entry for that caller.

**Example BigQuery query — monthly usage by customer:**

```sql
SELECT
    JSON_VALUE(json_payload, '$.customer_id')   AS customer,
    JSON_VALUE(json_payload, '$.model')          AS model,
    SUM(CAST(JSON_VALUE(json_payload, '$.total_tokens') AS INT64)) AS total_tokens,
    COUNT(*)                                     AS requests
FROM `YOUR_PROJECT.ai_gateway.usage_events`
WHERE DATE(timestamp) BETWEEN '2026-04-01' AND '2026-04-30'
GROUP BY customer, model
ORDER BY total_tokens DESC;
```

This gives you the data to bill your customers for their AI usage, or to do internal cost allocation across teams.

---

## Managing callers

All caller management is done with two Python scripts that talk directly to Firestore. No API server, no web UI needed.

```bash
# Authenticate once
gcloud auth application-default login
export GOOGLE_CLOUD_PROJECT=YOUR_PROJECT_ID
```

### Onboard a new caller

```bash
python scripts/seed_identities.py create \
  --identity app@customer-project.iam.gserviceaccount.com \
  --tenant customer-acme \
  --models gemini-3.1-pro-preview,gemini-3-flash-preview,claude-sonnet-4-6 \
  --rpm 200 --tpm 1000000 \
  --labels '{"env":"prod","cost_center":"CC-001"}'
```

### List all callers

```bash
python scripts/seed_identities.py list

# Filter by tenant
python scripts/seed_identities.py list --tenant customer-acme

# Show only disabled callers
python scripts/seed_identities.py list --disabled-only
```

### Update models or rate limits

```bash
python scripts/seed_identities.py update \
  --identity app@customer-project.iam.gserviceaccount.com \
  --models gemini-3.1-pro-preview,claude-sonnet-4-6 \
  --rpm 500
```

### Disable / enable a caller instantly

```bash
python scripts/seed_identities.py disable \
  --identity app@customer-project.iam.gserviceaccount.com

python scripts/seed_identities.py enable \
  --identity app@customer-project.iam.gserviceaccount.com
```

Disabled status is checked live on every request — no cache delay, takes effect immediately.

### Remove a caller

```bash
python scripts/seed_identities.py delete \
  --identity app@customer-project.iam.gserviceaccount.com
```

All other changes (models, rate limits) take effect within 60 seconds (identity cache TTL). No gateway restart needed.

### Query usage logs

```bash
# Today's usage by caller
python scripts/query_usage.py summary

# Top 10 callers by token usage this month
python scripts/query_usage.py top --days 30 --limit 10

# Last 20 requests
python scripts/query_usage.py tail

# Custom query
python scripts/query_usage.py sql \
  --query "SELECT model, COUNT(*) as n FROM {table} WHERE DATE(timestamp)=CURRENT_DATE() GROUP BY model"
```

**Auto-provisioning** — set `identity_auto_provision = true` in `terraform.tfvars` to give any IAP-authenticated caller default limits on their first request without pre-registering. Useful for open internal developer platforms.

---

## Architecture

Model Router **repurposes native Google Cloud infrastructure primitives** into a unified model routing control plane:

- **Google Cloud ALB (L7 Ingress)**: Manages TLS termination, network isolation, high availability, and forwarding rules.
- **Identity-Aware Proxy (IAP)**: Edge identity verification (OIDC/OAuth tokens) before requests enter compute.
- **Service Extension / Cloud Run Callout**: Programmable control plane interceptor attached to the ALB target backend. Executes intent classification, quota fallback chains, semantic caching, Model Armor safety, and BigQuery usage logging.

```mermaid
flowchart TD
    classDef caller fill:#f8f9fa,stroke:#5f6368,stroke-width:2px,color:#202124;
    classDef ingress fill:#e8f0fe,stroke:#4285f4,stroke-width:2px,color:#1a73e8;
    classDef auth fill:#fce8e6,stroke:#ea4335,stroke-width:2px,color:#c5221f;
    classDef control fill:#feefc3,stroke:#fbbc04,stroke-width:2px,color:#b06000;
    classDef storage fill:#e6f4ea,stroke:#34a853,stroke-width:2px,color:#137333;
    classDef models fill:#f3e8fd,stroke:#a142f4,stroke-width:2px,color:#7627bb;

    subgraph callers["Callers & AI Applications"]
        A1["Internal AI App\n(Google Service Account)"]:::caller
        A2["Agentic Workflow / ADK Agent\n(OIDC Bearer Token)"]:::caller
        A3["SaaS Customer App\n(Okta / Entra ID Federated Identity)"]:::caller
    end

    subgraph gcp_ingress["Google Cloud Native Ingress Layer"]
        ALB["Google Cloud ALB\nL7 Load Balancer · Single Endpoint\n(OpenAI / Anthropic / Vertex wire formats)"]:::ingress
        IAP["Identity-Aware Proxy (IAP)\nEdge Authentication · Zero Trust\n(Rejects unauthenticated traffic at edge)"]:::auth
    end

    subgraph control_plane["Model Router Control Plane · Cloud Run Service Extension"]
        EXT["Service Extension Callout\n(Auth Lookup · Intent Classifier · Fallback · Log)"]:::control
        FS[("Firestore\nIdentity Policies & Rate Counters")]:::storage
        SC[("Semantic Cache\nFirestore Vector Search")]:::storage
        MA["Model Armor\nContent Safety Shield"]:::control
        LOG["Cloud Logging → BigQuery\nAutomated Chargeback Dataset"]:::storage
    end

    subgraph model_runtimes["Model Runtimes & Model Garden"]
        M1["Vertex AI Model Garden\nGemini 3.x / 2.5 · Claude · Llama · Mistral"]:::models
        C1["Vertex AI Prediction Endpoints\nFine-tuned & Model Garden Deployments"]:::models
        C2["GKE-Hosted Model Clusters\nvLLM · TGI · SGLang"]:::models
    end

    A1 -->|"HTTPS Request + Identity"| ALB
    A2 --> ALB
    A3 --> ALB
    ALB --> IAP
    IAP -->|"Unauthenticated → 401"| callers
    IAP -->|"Verified Identity Header"| EXT
    EXT <--> FS
    EXT <--> SC
    EXT -->|"optional"| MA
    EXT -->|"Native Vertex AI API"| M1
    EXT -->|"Google Auth"| C1
    EXT -->|"VPC Internal gRPC/HTTP"| C2
    EXT --> LOG
```

### Request flow

```mermaid
sequenceDiagram
    participant App as Caller App / ADK Agent
    participant ALB as Google Cloud ALB + IAP
    participant GW as Service Extension (Cloud Run)
    participant FS as Firestore / Cache
    participant LLM as Vertex AI / Model Garden

    App->>ALB: POST /v1/chat/completions (with IAP/Bearer Token)
    ALB->>ALB: IAP verifies caller identity at the network edge
    ALB->>GW: Forward verified request & assertion headers
    GW->>FS: Fetch identity policy (cached in memory 60s)
    FS-->>GW: Allowed models, rate limits, custom chargeback labels
    GW->>GW: Evaluate RPM / TPM rate limits
    GW->>FS: Vector search semantic cache lookup (~25ms)
    alt Cache Hit
        FS-->>GW: Cached response text
        GW-->>App: Return cached response immediately
    else Cache Miss
        GW->>GW: Classify prompt intent → select optimal model
        GW->>LLM: Invoke primary model (e.g. PT tier)
        alt Quota Exceeded (429)
            LLM-->>GW: 429 RESOURCE_EXHAUSTED
            GW->>LLM: Walk fallback chain → invoke fallback model
        end
        LLM-->>GW: Return response + token counts
        GW->>FS: Store embedding + response in semantic cache
        GW->>GW: Log structured chargeback event to BigQuery
        GW-->>App: Return response in caller's native wire format
    end
```

---

## Deployment topologies

Model Router supports two deployment topologies, configured via Terraform variables. **The gateway code is identical in both** — only infrastructure differs.

### ISV topology

Callers are your SaaS customers or external apps. The gateway is internet-accessible (or reachable over VPN), with IAP handling authentication before any request reaches the gateway.

```
Internet / Partner Networks
        │
        ▼
[External or Internal ALB]  ←── IAP authenticates every caller
        │
        ▼
[Model Router · Cloud Run]  ──→  Vertex AI Model Garden
        │
  [Firestore · Redis]             (Gemini, Claude, Llama, Mistral, custom endpoints)
```

### Enterprise topology

For centralized internal deployments — one gateway for all engineering teams — the key difference is the ALB has no public IP. Only traffic within your VPC can reach it. Everything else is the same gateway code.

```mermaid
flowchart TD
    classDef caller fill:#f8f9fa,stroke:#5f6368,stroke-width:2px,color:#202124;
    classDef auth fill:#fce8e6,stroke:#ea4335,stroke-width:2px,color:#c5221f;
    classDef control fill:#feefc3,stroke:#fbbc04,stroke-width:2px,color:#b06000;
    classDef storage fill:#e6f4ea,stroke:#34a853,stroke-width:2px,color:#137333;
    classDef models fill:#f3e8fd,stroke:#a142f4,stroke-width:2px,color:#7627bb;

    subgraph vpc["Your GCP VPC"]
        subgraph lb["Internal Application Load Balancer — no public IP"]
            IAP["Identity-Aware Proxy · optional\nGoogle Workspace · Okta · Entra ID"]:::auth
        end

        subgraph run["Cloud Run — Serverless VPC Connector"]
            GW["Model Router\nAuth · Rate Limit · Route · Log"]:::control
            ADMAPI["Admin API · Cloud Function"]:::control
        end

        FS[("Firestore\nIdentity Registry · Rate Counters")]:::storage
        REDIS[("Memorystore Redis\nenable_redis=true")]:::storage
    end

    CALLERS["Internal apps · service accounts\nEngineering teams · agentic workflows"]:::caller
    VERTEX["Vertex AI Model Garden\nGemini · Claude · Llama · Mistral"]:::models

    CALLERS -->|"IAP identity token"| IAP
    IAP -.->|"Unauthenticated → 401"| CALLERS
    IAP -->|"Verified identity"| GW
    ADMAPI <-->|"x-admin-api-key"| FS
    GW <-->|"Policy · rate counters"| FS
    GW <-.->|"optional"| REDIS
    GW -->|"Vertex AI API"| VERTEX
```

**Configuration differences vs ISV:**

| | ISV | Enterprise |
|---|---|---|
| Load balancer | External or Internal ALB | Internal ALB — no public IP |
| Callers | SaaS customers, external apps | Internal teams, service accounts |
| Rate limiting | Firestore (default) | Redis recommended (`enable_redis=true`) |
| Vertex AI | Public endpoint + IAM | Same; optionally add PSC¹ for stricter isolation |

**Terraform for enterprise topology:**
```hcl
# infra/terraform.tfvars
enable_redis = true    # Redis for team-scale throughput
create_vpc   = true    # dedicated VPC restricting public access
```

> ¹ **Private Service Connect for Vertex AI:** For regulated environments, configure a [PSC endpoint for Vertex AI](https://cloud.google.com/vertex-ai/docs/general/private-service-connect) and point the gateway's `VERTEX_ENDPOINT` env var at the VPC-internal IP. No gateway code changes required.

---

## What Terraform deploys

Running `terraform apply` creates all of the following in your GCP project:

| Resource | Created by default | Notes |
|---|---|---|
| Internal Application Load Balancer | ✓ (`create_alb=true`) | Single HTTPS entry point; set `create_alb=false` to reuse an existing ALB |
| Identity-Aware Proxy | ✓ when `iap_oauth_client_id` is set | Auth layer on the ALB; omit the OAuth client ID to skip IAP (not recommended for production) |
| Cloud Run service | ✓ | The gateway — auto-scales to zero, handles all request processing |
| Admin API (Cloud Function) | ✓ | Fully managed REST API to onboard and manage callers — no console access needed |
| Secret Manager | ✓ | Stores the Admin API key securely |
| Firestore database | ✓ | Identity registry and rate limit counters |
| Artifact Registry | ✓ | Stores the gateway Docker image |
| VPC + subnets | ✓ (`create_vpc=true`) | Set `create_vpc=false` + provide `vpc_id`/`subnet_id` to reuse |
| Cloud Logging sink | ✓ | Exports chargeback logs to BigQuery |
| BigQuery dataset | ✓ | `ai_gateway.usage_events` table for billing queries |
| Memorystore Redis | ✗ | Enable with `enable_redis=true` — required for >1,000 RPM |
| Model Armor template | ✗ | Enable with `enable_model_armor=true` — content safety filters |

> **Pre-requisites for the Service Extension:** A Traffic Extension attaches to an ALB backend service and forwarding rule. Both are required for request interception to work. If you set `create_alb=false`, your existing ALB must support GCP Traffic Extensions — provide its `backend_service_id` and `forwarding_rule_id` as Terraform inputs.

Estimated GCP cost for a lightly loaded gateway (excluding LLM token costs): **~$50–100/month** (Cloud Run and Firestore are pay-per-use and near-zero at low traffic; the main fixed cost is the internal ALB at ~$18/month). The Admin API Cloud Function costs near-zero at typical admin call volumes.

---

## Optional capabilities

### Content safety — Model Armor

Enable to scan every prompt before it reaches the model and every response before it reaches the caller. Blocked prompts return `403`. Blocked responses are replaced with a safe placeholder — the caller always gets a valid `200`.

Filters enabled by default when Model Armor is on:
- Dangerous content, hate speech, harassment, sexually explicit content
- PII and sensitive data detection
- Prompt injection and jailbreak attempts
- Malicious URIs

```hcl
# infra/terraform.tfvars
enable_model_armor      = true
model_armor_template_id = "my-gateway-policy"
```

### High-scale rate limiting — Redis

The default Firestore-based rate limiter handles up to ~1,000 RPM comfortably. For higher throughput, enable Memorystore Redis:

```hcl
enable_redis         = true
redis_memory_size_gb = 2
```

No code changes — Terraform provisions Redis and updates the service configuration automatically.

---

## Performance characteristics

All numbers are gateway-added latency only — Vertex AI model inference time is not included.

| Operation | Typical latency |
|---|---|
| Identity lookup (cache hit, in-memory) | <1ms |
| Identity lookup (Firestore, cache miss) | ~10ms |
| Rate limit check (Firestore atomic increment) | ~15ms |
| Rate limit check (Redis) | <1ms |
| Semantic cache embedding (`text-embedding-004`) | ~100–200ms |
| Semantic cache hit (embedding + Firestore vector search) | ~150–250ms |
| Semantic cache miss (embedding + Firestore miss) | ~150–250ms (LLM then called) |
| Intent classification (Gemini 3.5 Flash-Lite, global endpoint) | 200–800ms |
| Total gateway overhead — model specified, semantic cache disabled | ~25ms |
| Total gateway overhead — model specified, semantic cache enabled | ~175ms |
| Total gateway overhead — auto-routing, semantic cache enabled | ~375–975ms |

**Notes:**
- Classification runs only when the caller omits `model`. Specifying a model skips classification entirely.
- Semantic caching requires an embedding call (`text-embedding-004`) on every non-streaming request, adding ~100–200ms. On a cache hit, this replaces a full LLM call (~800ms–5s), making it a significant net saving for repetitive workloads. Disable with `ENABLE_SEMANTIC_CACHE=false` on latency-sensitive paths.
- Firestore rate limit uses a transaction (read-modify-write), slightly slower than a plain read.
- Redis rate limit check is sub-millisecond (Memorystore, same-region). Recommended for >1,000 RPM.
- Custom endpoint latency (`vertex_endpoint`, `openai_compatible`) depends on the model server; gateway adds ~25ms overhead on top.

---

## Multi-tenancy and isolation

Each caller is isolated at the policy layer:
- **Model access** — each caller has its own `allowed_models` list; they cannot call models not on their list even if they know the model ID
- **Rate limits** — RPM and TPM counters are keyed per tenant; one customer exhausting their quota does not affect others
- **Billing labels** — each caller's log entries carry only their own labels; there is no cross-caller data in logs
- **Firestore** — identity documents are keyed by IAP email; callers cannot read or influence each other's policies

Data in transit: all traffic between callers and the gateway is HTTPS. All traffic between the gateway and Vertex AI uses Google's internal network with no public internet exposure.

---

## Limitations and known constraints

- **GCP only** — Model Router runs on Google Cloud and uses Vertex AI. It is not a multi-cloud gateway.
- **Partner model availability** — Claude, Llama, Mistral, Jamba, and other partner models must be enabled per GCP region in Vertex AI Model Garden. Not all models are available in all regions.
- **Streaming for custom endpoints** — `vertex_endpoint` and `openai_compatible` publishers do not support token-by-token streaming; the full response is buffered and returned as a single SSE event.
- **IAP org policies** — some GCP organisations enforce IAP at the org level. In those environments, use the direct Cloud Run URL for testing (see [user-guide.md](user-guide.md)).
- **Classification latency** — intent classification adds 200–800ms. Latency-sensitive applications should specify the model explicitly to bypass classification.

---

## Deployment guide

→ **[Full deployment and operations guide](user-guide.md)**

Covers: prerequisites, enabling GCP APIs, configuring IAP, building and pushing the Docker image, Terraform setup, deploying, provisioning callers, sending requests, customizing routing, viewing billing data, managing access, enabling Model Armor, enabling Redis, adding custom endpoints, and troubleshooting.

**Quick summary — deploy in four steps:**

```bash
# 1. Build and push the container image
./scripts/build_and_push.sh YOUR_PROJECT_ID us-central1

# 2. Configure Terraform
cp infra/terraform.tfvars.example infra/terraform.tfvars
# edit terraform.tfvars with your project_id, region, image URL, IAP credentials

# 3. Deploy all infrastructure (~5–8 minutes)
cd infra && terraform init && terraform apply

# 4. Onboard your first caller
gcloud auth application-default login
python scripts/seed_identities.py create \
  --identity my-app@your-project.iam.gserviceaccount.com \
  --tenant my-team --models gemini-3-flash-preview --rpm 100
```
