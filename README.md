# Model Router

> A production-ready AI gateway for ISV platform teams on Google Cloud.
> Deploy once. Every internal team and customer app calls one endpoint, uses any model, and generates automatic billing data — without managing credentials or writing gateway code themselves.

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
| **Semantic Caching** | Automatically caches semantically similar requests using Firestore Vector Search. Reduces cost and latency for repetitive queries without requiring Redis. |
| **OpenAI / Anthropic / Vertex SDK compatible** | Apps using any of the three major SDK wire formats work without code changes. Point the base URL at the gateway — the gateway detects the format and responds in kind. |
| **Chargeback data out of the box** | Every request is logged to Cloud Logging and exported to BigQuery with caller identity, model, token counts, and your custom labels (`customer_id`, `cost_center`, `team`). Query it directly for billing or cost allocation. |
| **Multi-model via one GCP bill** | Gemini, Claude, Llama, and Mistral all run through your Vertex AI quota. No separate provider agreements, no separate API keys, no separate bills. |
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

Terraform deploys an **Admin API** (Cloud Function) alongside the gateway. It is the primary way to onboard, configure, and manage callers day-to-day — no YAML files, no CLI, no console access needed.

After `terraform apply`, retrieve your Admin API URL and key:

```bash
terraform -chdir=infra output admin_api_url
terraform -chdir=infra output -raw admin_api_key
```

### Self-Service Onboarding via Concierge Agent

Alternatively, you can use the **Gateway Concierge Agent** for self-service onboarding and configuration via chat! This agent uses the Google Agent Development Kit (ADK) and interacts directly with the gateway configuration in Firestore.

To run the Concierge Agent locally:
```bash
# Set required environment variables
export GOOGLE_CLOUD_PROJECT=YOUR_PROJECT_ID
export GOOGLE_CLOUD_LOCATION=us-central1
export GOOGLE_API_USE_CLIENT_CERTIFICATE=false

# Run the agent
python3 gateway_agent/agent.py
```
The agent will guide you through the onboarding process by asking questions and automatically creating the caller configuration in Firestore.

### Onboard a new caller via API

```bash
curl -X POST $ADMIN_API_URL/callers \
  -H "x-admin-api-key: $ADMIN_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "identity": "app@customer-project.iam.gserviceaccount.com",
    "tenant": "customer-acme",
    "display_name": "Acme Corp — Production",
    "allowed_models": ["gemini-2.5-pro", "gemini-2.5-flash"],
    "rate_limit_rpm": 200,
    "rate_limit_tpm": 1000000,
    "labels": {"customer_id": "acme-corp", "env": "prod", "cost_center": "CC-001"}
  }'
```

### List all callers

```bash
curl $ADMIN_API_URL/callers -H "x-admin-api-key: $ADMIN_API_KEY"

# Filter by tenant
curl "$ADMIN_API_URL/callers?tenant=customer-acme" -H "x-admin-api-key: $ADMIN_API_KEY"
```

### Update models or rate limits

```bash
curl -X PATCH $ADMIN_API_URL/callers/{id} \
  -H "x-admin-api-key: $ADMIN_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"allowed_models": ["gemini-2.5-pro", "gemini-2.5-flash", "claude-sonnet-4-6"], "rate_limit_rpm": 500}'
```

### Disable a caller instantly

```bash
curl -X PATCH $ADMIN_API_URL/callers/{id} \
  -H "x-admin-api-key: $ADMIN_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"enabled": false}'
```

Takes effect on the next request — disabled status is always checked live, no cache delay.

### Remove a caller

```bash
curl -X DELETE $ADMIN_API_URL/callers/{id} -H "x-admin-api-key: $ADMIN_API_KEY"
```

`{id}` is the IAP email in safe form — replace `@` with `_at_` and `.` with `_`. Example: `app_at_customer-project_iam_gserviceaccount_com`.

All changes take effect within 60 seconds (identity cache TTL). No gateway restart needed.

**Bulk onboarding** — for large initial deployments, edit `gateway-config.yaml` at the repo root and run `python scripts/apply_config.py --project YOUR_PROJECT_ID`. Terraform also syncs this file automatically on `terraform apply`.

**Auto-provisioning** — set `identity_auto_provision = true` in `terraform.tfvars` to give any IAP-authenticated caller default limits on their first request without pre-registering. Useful for open internal developer platforms.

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
  [Firestore · Redis]             (Gemini, Claude, Llama, Mistral)
```

### Enterprise topology

For centralized internal deployments — one gateway for all engineering teams — the key difference is the ALB has no public IP. Only traffic within your VPC can reach it. Everything else is the same gateway code.

```mermaid
flowchart TD
    subgraph vpc["Your GCP VPC"]
        subgraph lb["Internal Application Load Balancer — no public IP"]
            IAP["Identity-Aware Proxy · optional\nGoogle Workspace · Okta · Entra ID"]
        end

        subgraph run["Cloud Run — Serverless VPC Connector"]
            GW["Model Router\nAuth · Rate Limit · Route · Log"]
            ADMAPI["Admin API · Cloud Function"]
        end

        FS[("Firestore\nIdentity Registry · Rate Counters")]
        REDIS[("Memorystore Redis\nenable_redis=true")]
    end

    CALLERS["Internal apps · service accounts\nEngineering teams · agentic workflows"]
    VERTEX["Vertex AI Model Garden\nGemini · Claude · Llama · Mistral"]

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
| VPC + subnets | ✓ (`create_vpc=true`) | Set `create_vpc=false` to reuse an existing VPC |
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

# 4. Onboard your first caller via the Admin API
ADMIN_URL=$(terraform output -raw admin_api_url)
ADMIN_KEY=$(terraform output -raw admin_api_key)

curl -X POST $ADMIN_URL/callers \
  -H "x-admin-api-key: $ADMIN_KEY" \
  -H "Content-Type: application/json" \
  -d '{"identity":"my-app@your-project.iam.gserviceaccount.com","tenant":"my-team","allowed_models":["gemini-2.5-flash"],"rate_limit_rpm":100}'
```
