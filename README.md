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

## How the Service Extension Works

The service extension is the single Cloud Run service that handles every request. It runs in one of two modes selected by the `GATEWAY_MODE` environment variable.

### Mode 1 — `GATEWAY_MODE=http` (direct HTTP, dev/test)

The service extension runs a plain HTTP server (`http_gateway.py`). Callers POST directly to the Cloud Run URL. This bypasses the ALB and ext_proc layer, which makes it useful for development, CI, and e2e testing without standing up the full load balancer stack.

```
Client
  │  POST /v1/chat/completions   ← or /v1/messages, or /v1/.../generateContent
  │  x-goog-iap-jwt-assertion: alice@company.com
  ▼
Cloud Run (ai-gateway-service-ext)
  │
  ▼
http_gateway.py → GatewayHandler.do_POST
  │
  ├─ 1. _detect_format(path)             reads :path → "openai" | "anthropic" | "vertex"
  ├─ 2. verify_iap_jwt(header)           validates JWT; accepts plain email if SKIP_IAP_VERIFICATION=true
  ├─ 3. IdentityRegistry.lookup()        Firestore → tenant_id, allowed_models, rate limits, labels
  ├─ 4. json.loads(body)                 parse raw request body
  ├─ 5. parse_anthropic_request()        normalise to OpenAI-style messages list
  │    or parse_vertex_request()
  │    or payload["messages"]            (OpenAI format — already in the right shape)
  ├─ 6. model permission check           requested_model in allowed_models?
  ├─ 7. RateLimiter.check()              RPM + TPM sliding-window counter
  ├─ 8. ModelArmorGuard.check_prompt()   optional — RAI / PII / jailbreak filter
  ├─ 9. Classifier.classify()            Gemini 2.5 Flash Lite → intent → model_id
  │    (skipped if model explicitly set in request)
  ├─10. LLMClient.call()                 Vertex AI generateContent via GenAI SDK
  ├─11. ModelArmorGuard.check_response() optional — filter LLM output
  ├─12. ChargebackLogger.log()           structured log → Cloud Logging → BigQuery
  └─13. serialize + HTTP 200
         to_openai_format()    → {"choices":[{"message":{"content":"..."}}],"usage":{...}}
         to_anthropic_format() → {"type":"message","content":[{"type":"text","text":"..."}],...}
         to_vertex_format()    → {"candidates":[{"content":{"parts":[{"text":"..."}]}}],...}
```

### Mode 2 — `GATEWAY_MODE=grpc` (production, via ALB Traffic Extension)

The service extension runs a gRPC server implementing Envoy's **External Processor (ext_proc)** protocol (`service_callout.py`). The client still sends a normal HTTP POST to the ALB — they never touch gRPC. For each client request, the ALB opens **one gRPC bidirectional stream** to the service extension and sends two messages on it sequentially — one for the headers phase, one for the body phase. These are not two separate requests; they are two messages on the same stream.

```
Client
  │  POST /v1/chat/completions
  │  (any SDK — OpenAI, Anthropic, Vertex AI)
  ▼
IAP (Identity-Aware Proxy on the ALB)
  │  validates caller identity, injects x-goog-iap-jwt-assertion header
  │  unauthenticated requests → 401 before reaching the extension
  ▼
Internal ALB (Envoy proxy)
  │
  │  ┌── One gRPC bidirectional stream per client request ─────────────────┐
  │  │                                                                      │
  │  │  Message 1 → ProcessingRequest { request_headers }                  │
  │  │    Envoy sends all HTTP headers to service_callout.py                │
  │  │    → on_request_headers()                                            │
  │  │        _detect_format(:path)          → "openai" | "anthropic" | "vertex"
  │  │        verify_iap_jwt(header)         → caller email                 │
  │  │        IdentityRegistry.lookup()      → policy from Firestore        │
  │  │    ← ProcessingResponse: HeaderMutation (adds x-ai-gateway-tenant-id)│
  │  │      OR ImmediateResponse(401/403) → stream closes, client gets error│
  │  │                                                                      │
  │  │  Message 2 → ProcessingRequest { request_body }   (if not rejected) │
  │  │    Envoy sends the request body on the same stream                   │
  │  │    → on_request_body()                                               │
  │  │        parse body per detected format                                │
  │  │        model permission check                                        │
  │  │        rate limit, Model Armor, Classifier, LLM call                 │
  │  │        chargeback log                                                │
  │  │    ← ImmediateResponse(200, llm_response_bytes) → stream closes      │
  │  │      Envoy sends this as the HTTP response to the client             │
  │  │      The ALB backend (service-ext NEG) is never reached for data     │
  │  └──────────────────────────────────────────────────────────────────────┘
  │
  ▼
Client receives the LLM response in their original wire format
```

The key concept is **`ImmediateResponse`**: when the service extension returns one, Envoy discards the original request pipeline and sends that response body directly back to the client. The ALB's configured default backend (also the service extension, serving `GET /health`) only handles health probes — no real AI traffic flows through it.

### Format detection — how all three SDKs work unchanged

Every incoming request path is matched against three patterns:

```python
def _detect_format(path):
    if path == "/v1/messages" or path.startswith("/v1/messages?"):
        return "anthropic", None
    m = re.search(r"/models/([^/:]+):generateContent", path)
    if m:
        return "vertex", m.group(1)   # model name extracted from URL
    return "openai", None             # default
```

| Wire format | Path | Body parsed by | Response serialized by |
|---|---|---|---|
| OpenAI SDK | `/v1/chat/completions` | `payload["messages"]` | `to_openai_format()` |
| Anthropic SDK | `/v1/messages` | `parse_anthropic_request()` | `to_anthropic_format()` |
| Vertex AI SDK | `/v1/projects/.../models/{model}:generateContent` | `parse_vertex_request()` | `to_vertex_format()` |

All three formats are normalised to a common `[{"role": "...", "content": "..."}]` list for internal processing, then serialised back into the caller's original format. The caller's SDK receives a response it recognises natively and never needs to know a gateway is in the path.

---

## Components

### Mandatory

| Component | What it does |
|---|---|
| **Internal ALB** | Single HTTPS entry point for all callers. Runs on your VPC — not publicly reachable. |
| **IAP (Identity-Aware Proxy)** | Authenticates every caller at the ALB before any request reaches the gateway. Zero credentials in application code. |
| **Service Extension** | The only Cloud Run service. Runs in `grpc` mode (ext_proc callout) for production traffic, or `http` mode for dev/test. Handles identity lookup, rate limiting, model routing, LLM calls, health checks, and logging. |
| **Firestore** | Serverless document store. Holds the identity registry (who can call what, at what rate) and rate limit counters. |
| **Artifact Registry** | Stores the single Docker image for the Service Extension. |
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

→ **[Full deployment and usage guide](user-guide.md)**

Covers: prerequisites, deploying with Terraform, provisioning callers, sending requests with all three SDK formats (OpenAI, Anthropic, Vertex AI), customizing model routing, viewing billing data in BigQuery, managing access, enabling Model Armor content safety, enabling Redis for high-scale rate limiting, and troubleshooting.

