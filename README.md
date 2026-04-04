# Model Router

> A production-ready AI gateway for ISV platform teams on Google Cloud.
> Deploy once. Every internal team and customer app calls one endpoint, uses any model, and generates automatic billing data — without managing credentials or writing gateway code themselves.

---

## Who this is for

You are a **platform or infrastructure engineer at an ISV** who needs to give your internal engineering teams and/or your SaaS customers access to large language models — in a controlled, auditable, cost-tracked way.

You don't want every team managing their own Vertex AI credentials, building their own rate limiters, or figuring out which model to use for which task. You want one central gateway that you control, and a simple way to onboard each caller with their own policies.

---

## What you get

Once deployed, your platform has:

- **One HTTPS endpoint** for all AI traffic — internal teams and customer apps all call the same URL
- **Zero credential management for callers** — authentication is handled by Google IAP; apps carry an identity token, not a service account key
- **Per-caller access control** — you decide which models each team or customer can use, set their rate limits, and enable/disable them instantly
- **Automatic model routing** — callers can omit the model name; the gateway classifies the prompt intent and picks the best model automatically
- **SDK compatibility** — apps using the OpenAI, Anthropic, or Vertex AI SDK work without code changes; they just point at the gateway URL
- **Chargeback billing data** — every request is logged with the caller's identity, model used, token counts, and your custom labels (team, cost center, customer ID); exported to BigQuery automatically
- **Content safety** — optional prompt and response scanning via Google Cloud Model Armor (PII, harmful content, prompt injection)
- **One GCP bill** — all model usage flows through your Vertex AI quota; no separate provider accounts needed for Claude, Llama, or Mistral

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
)
print(response.choices[0].message.content)
```

The same pattern works for the **Anthropic SDK** (`POST /v1/messages`) and the **Vertex AI / google-genai SDK** (`POST /v1/projects/.../generateContent`). The gateway detects the format from the request path and returns a response in the same format — the app never knows a gateway is in the path.

---

## How model routing works

When a caller omits the `model` field, the gateway classifies the prompt using Gemini 2.5 Flash Lite and routes to the best available model from the caller's allowed list:

| Intent | Example prompts | Default model |
|---|---|---|
| `CODE` | "Write a function to...", "Debug this error..." | `gemini-2.5-pro` |
| `ANALYSIS` | "Analyze this data...", "Compare these options..." | `gemini-2.5-pro` |
| `CREATIVE` | "Write a blog post...", "Brainstorm names for..." | `gemini-2.5-flash` |
| `GENERAL` | "Summarize this...", "Translate to French..." | `gemini-2.5-flash` |

You can customise the intents, add your own (e.g. `LEGAL_REVIEW`, `CUSTOMER_SUPPORT`), and map them to specific models — all without rebuilding the container. See [user-guide.md](user-guide.md) for details.

When a caller specifies a model explicitly, the gateway checks it against their allowed list and calls it directly — no classification needed.

---

## Supported models

All models are accessed through **Vertex AI Model Garden** — one GCP billing account, no separate provider agreements needed.

| Provider | Model | Gateway ID | Best for |
|---|---|---|---|
| Google | Gemini 2.5 Pro | `gemini-2.5-pro` | Complex reasoning, code, multimodal |
| Google | Gemini 2.5 Flash | `gemini-2.5-flash` | High-throughput, cost-efficient |
| Google | Gemini 2.5 Flash Lite | `gemini-2.5-flash-lite` | Simple tasks, high volume |
| Anthropic | Claude Sonnet 4.6 | `claude-sonnet-4-6` | Balanced reasoning and coding |
| Anthropic | Claude Opus 4.6 | `claude-opus-4-6` | Complex multi-step tasks |
| Anthropic | Claude Haiku 4.5 | `claude-haiku-4-5` | Fast extraction, Q&A |
| Meta | Llama 4 Maverick | `llama-4-maverick` | Large multimodal, open model |
| Meta | Llama 4 Scout | `llama-4-scout` | Long context, cost-effective |
| Meta | Llama 3.3 70B | `llama-3.3-70b` | General purpose open model |
| Mistral | Mistral Medium 3 | `mistral-medium-3` | Multilingual, code |
| Mistral | Mistral Small 3.1 | `mistral-small-3-1` | Fast inference, lower cost |

> Partner models (Claude, Llama, Mistral) must be enabled in your GCP project via Vertex AI Model Garden before use. No separate API keys or provider accounts are needed.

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

All caller access is configured in **`gateway-config.yaml`** at the repo root — a single file that defines every caller, their allowed models, rate limits, and billing labels. Edit the file and apply:

```yaml
# gateway-config.yaml

defaults:
  rate_limit_rpm: 20
  rate_limit_tpm: 100000
  allowed_models:
    - gemini-2.5-flash

callers:
  - identity: search-app@my-project.iam.gserviceaccount.com
    tenant: platform-team
    display_name: "Search App"
    allowed_models: [gemini-2.5-pro, gemini-2.5-flash, claude-sonnet-4-6]
    rate_limit_rpm: 200
    rate_limit_tpm: 1000000
    labels:
      env: production
      team: search
      cost_center: CC-001

  - identity: app@customer-project.iam.gserviceaccount.com
    tenant: customer-acme
    display_name: "Acme Corp — Production"
    allowed_models: [gemini-2.5-pro, gemini-2.5-flash]
    rate_limit_rpm: 100
    rate_limit_tpm: 500000
    labels:
      customer_id: acme-corp
      cost_center: CUST-ACME-001
```

**Apply the config:**

```bash
# Preview what will change
python scripts/apply_config.py --project YOUR_PROJECT_ID --dry-run

# Apply — upserts all callers to Firestore
python scripts/apply_config.py --project YOUR_PROJECT_ID

# Also remove callers no longer in the file
python scripts/apply_config.py --project YOUR_PROJECT_ID --prune
```

Or just run `terraform apply` — it detects changes to `gateway-config.yaml` and syncs automatically.

Changes take effect within 60 seconds (identity cache TTL). No gateway restart needed.

**To disable a caller** — set `enabled: false` in their entry and apply. Takes effect immediately (disabled status bypasses the cache).

**Auto-provisioning** — set `identity_auto_provision = true` in `terraform.tfvars` to give any IAP-authenticated caller default limits on first request, without pre-registering them. Useful for open internal developer platforms.

---

## Architecture

```mermaid
flowchart TD
    subgraph callers["Callers"]
        A1["Internal App\n(service account)"]
        A2["Agentic Workflow\n(service account)"]
        A3["Customer App\n(service account / federated ID)"]
    end

    subgraph gateway["Model Router · Your GCP VPC"]
        direction TB
        ALB["Internal Application Load Balancer\nOpenAI · Anthropic · Vertex AI wire formats"]
        IAP["Identity-Aware Proxy\nOkta · Microsoft Entra · Google Workspace"]
        EXT["Service Extension · Cloud Run\nAuth · Rate Limit · Route · Call · Log"]
        FS[("Firestore\nIdentity Registry & Rate Counters")]
        MA["Model Armor · optional\nContent Safety"]
        LOG["Cloud Logging → BigQuery\nChargeback Events"]
    end

    subgraph vertex["Vertex AI · Model Garden"]
        M1["Gemini 2.5 Pro / Flash"]
        M2["Claude Sonnet · Opus · Haiku"]
        M3["Llama 4 / 3.3"]
        M4["Mistral Medium · Small"]
    end

    A1 -->|"IAP token + request"| ALB
    A2 --> ALB
    A3 --> ALB
    ALB --> IAP
    IAP -->|"Unauthenticated → 401"| callers
    IAP -->|"Verified identity"| EXT
    EXT <--> FS
    EXT -->|"optional"| MA
    EXT --> M1 & M2 & M3 & M4
    EXT --> LOG
```

### Request flow

```mermaid
sequenceDiagram
    participant App as Caller App
    participant ALB as Load Balancer + IAP
    participant GW as Service Extension
    participant FS as Firestore
    participant LLM as Vertex AI

    App->>ALB: POST /v1/chat/completions + IAP token
    ALB->>ALB: IAP verifies identity — rejects if unauthenticated
    ALB->>GW: Forward request with verified identity
    GW->>FS: Look up caller policy (60s cache)
    FS-->>GW: Allowed models, rate limits, billing labels
    GW->>GW: Check rate limit (RPM + TPM)
    GW->>GW: Classify intent → select model
    GW->>LLM: Call model via GenAI SDK
    LLM-->>GW: Response + token counts
    GW->>GW: Log chargeback event
    GW-->>App: Response in caller's original format
```

---

## What Terraform deploys

Running `terraform apply` creates all of the following in your GCP project:

| Resource | Purpose |
|---|---|
| Internal Application Load Balancer | Single HTTPS entry point on your VPC |
| Identity-Aware Proxy | Authentication layer on the ALB |
| Cloud Run service | The gateway — auto-scales to zero, handles all request processing |
| Firestore database | Identity registry and rate limit counters |
| Artifact Registry | Stores the gateway Docker image |
| VPC + subnets | Network boundary (or reuse your existing VPC) |
| Cloud Logging sink | Exports chargeback logs to BigQuery |
| BigQuery dataset | `ai_gateway.usage_events` table for billing queries |
| *(optional)* Memorystore Redis | High-scale rate limiting (>1,000 RPM) |
| *(optional)* Model Armor template | Content safety filters for prompts and responses |

Estimated GCP cost for a lightly loaded gateway (excluding LLM token costs): **~$50–100/month** (Cloud Run and Firestore are pay-per-use and near-zero at low traffic; the main fixed cost is the internal ALB at ~$18/month).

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

| Operation | Typical latency added by the gateway |
|---|---|
| Identity lookup (cache hit) | <1ms |
| Identity lookup (Firestore, cache miss) | ~10ms |
| Rate limit check (Firestore) | ~10ms |
| Rate limit check (Redis) | <1ms |
| Intent classification (Gemini Flash Lite) | 200–800ms |
| Total gateway overhead (warm cache, no classification) | ~20ms |
| Total gateway overhead (classification) | 300–900ms |

Classification only runs when the caller omits the `model` field. If the caller specifies a model, the overhead is ~20ms regardless of prompt size.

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
- **Partner model availability** — Claude, Llama, and Mistral must be enabled per GCP region in Vertex AI Model Garden. Not all models are available in all regions.
- **Streaming responses** — the current implementation returns complete responses. Streaming (`stream: true`) is not supported.
- **IAP org policies** — some GCP organisations enforce IAP at the org level. In those environments, use the direct Cloud Run URL for testing (see [user-guide.md](user-guide.md)).
- **Classification latency** — intent classification adds 200–800ms. Latency-sensitive applications should specify the model explicitly to bypass classification.

---

## Deployment guide

→ **[Full deployment and operations guide](user-guide.md)**

Covers: prerequisites, enabling GCP APIs, configuring IAP, building and pushing the Docker image, Terraform setup, deploying, provisioning callers, sending requests, customizing routing, viewing billing data, managing access, enabling Model Armor, enabling Redis, and troubleshooting.

**Quick summary — deploy in four steps:**

```bash
# 1. Build and push the container image
./scripts/build_and_push.sh YOUR_PROJECT_ID us-central1

# 2. Configure Terraform
cp infra/terraform.tfvars.example infra/terraform.tfvars
# edit terraform.tfvars with your project_id, region, image URL, IAP credentials

# 3. Deploy all infrastructure (~5–8 minutes)
cd infra && terraform init && terraform apply

# 4. Provision your first caller
python scripts/seed_identities.py \
    --project YOUR_PROJECT_ID \
    --identity my-app@your-project.iam.gserviceaccount.com \
    --tenant my-team --models "gemini-2.5-flash" --rpm 100
```
