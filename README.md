# Model Router

> **One private endpoint for every model.** Built from Google Cloud Application Load Balancer + Cloud Run, deployed inside your own VPC.
> Your identity provider. Your quotas. Your billing data. No third-party SaaS in the request path.

```mermaid
flowchart LR
    classDef app     fill:#e8eaed,stroke:#5f6368,stroke-width:2px,color:#202124
    classDef alb     fill:#d2e3fc,stroke:#1a73e8,stroke-width:3px,color:#174ea6
    classDef router  fill:#feefc3,stroke:#f9ab00,stroke-width:2px,color:#9a5400
    classDef models  fill:#e9d2fd,stroke:#a142f4,stroke-width:2px,color:#6a1b9a

    A["<b>Your apps &amp; agents</b><br/>OpenAI · Anthropic · Vertex SDK"]:::app
    B["<b>Cloud ALB</b><br/>one endpoint · auth · WAF"]:::alb
    C["<b>Model Router</b><br/>policy · route · meter"]:::router
    D["<b>Vertex AI</b><br/>Gemini · Claude · Grok"]:::models

    A --> B --> C --> D
```

---

## Contents

**Start here**
[Quick start](#quick-start) · [What you get](#what-you-get) · [Where the router sits](#where-the-router-sits)

**Common questions**
[What does the ALB actually do?](#what-the-cloud-alb-actually-does) · [Do I need the ALB?](#do-i-need-the-load-balancer) · [Is this a Google product or custom?](#is-this-out-of-the-box-or-custom) · [How does tenant context flow?](#multi-tenancy-how-tenant-context-flows) · [How does auth work?](#authentication-and-authorization) · [How does it scale?](#how-it-scales) · [Why not just LiteLLM?](#why-not-just-litellm)

**See it work**
[Watch it route](#watch-it-route) · [Demo guide](demo-guide.md) · [Observability](observability.md) · [ADK agent](cyber_guardian_agent/README.md) · [Scripts](scripts/README.md)

**Reference**
[Models](#supported-models) · [Fallback & Provisioned Throughput](#never-fail-on-a-429) · [Chargeback](#chargeback-and-billing) · [Managing callers](#managing-callers) · [What Terraform deploys](#what-terraform-deploys) · [Options](#optional-capabilities) · [Limitations](#limitations) · [Full guide](user-guide.md)

---

## Quick start

```bash
# 1 — Deploy (one time)
./scripts/build_and_push.sh YOUR_PROJECT_ID us-central1
cd infra && terraform init && terraform apply

# 2 — Register a caller
python scripts/seed_identities.py create \
  --project YOUR_PROJECT_ID \
  --identity app@your-project.iam.gserviceaccount.com \
  --tenant my-team --models gemini-3.6-flash --rpm 100
```

```python
# 3 — Point your existing SDK at the gateway. Nothing else changes.
from openai import OpenAI

client = OpenAI(base_url="https://GATEWAY/v1", api_key="unused",
                default_headers={"Authorization": f"Bearer {oidc_token}"})

client.chat.completions.create(model="gemini-3.6-flash",
                               messages=[{"role": "user", "content": "Hello"}])
```

→ **[Full deployment guide](user-guide.md)**

---

## Watch it route

Routing is invisible by default — that's the point of a gateway, and it's also
what makes it hard to demo. Three ways to make the decision visible, cheapest
first.

**1. Read it off the response.** OpenAI-format responses carry a `telemetry`
block naming the intent, the model chosen, whether fallback fired, and the cost
estimate:

```json
"telemetry": { "intent": "CODE", "selected_model": "claude-sonnet-5",
               "fallback_triggered": false, "cost_est_usd": 0.009753 }
```

**2. Run the ADK agent.** [`cyber_guardian_agent/`](cyber_guardian_agent/README.md)
is a SOC triage agent that names no model anywhere in its code — just
`model="openai/auto"`. It stamps each answer with the model that served it:

```
*Model Router — intent `CODE` → **claude-sonnet-5** · 3,251 tokens · $0.009753 · tenant `dev-team`*
```

A four-turn conversation walks `GENERAL → CODE → ANALYSIS → failover` and pulls
three publishers — Google, Anthropic, xAI — into one chat, chosen per turn from
the message content.

**3. Join the logs.** `scripts/trace.py` stitches the ALB access log, the
routing decision, the fallback warning and the chargeback event into one row
per turn:

```
TIME      STATUS  INTENT    MODEL SERVED            TOKENS  TENANT      LATENCY   FALLBACK
19:33:02  200     GENERAL   gemini-3.6-flash           612  smoke-test  6.918s
19:34:11  200     CODE      claude-sonnet-5           3251  smoke-test  22.104s
19:34:58  200     ANALYSIS  grok-4.20-reasoning       2884  smoke-test  20.441s
19:35:21  200     EXPLICIT  claude-sonnet-5           2573  smoke-test  23.628s   429 on gemini-3.6-flash-quota-sim -> claude-sonnet-5
```

Four turns, four models, one transparent failover — every line a `200`.

```bash
adk web .                                              # the agent, in a browser
python3 scripts/demo_showcase.py --gateway-url http://$GATEWAY_IP   # 403s, 429s, wire-format parity
python3 scripts/trace.py --minutes 15                  # the joined timeline
./scripts/verify_backend.sh 15                         # every backend surface at once
```

→ **[Demo guide](demo-guide.md)** — the scenarios, what to say, what goes wrong
→ **[Observability](observability.md)** — every signal, and where to click in the Console

---

## What you get

```mermaid
flowchart TD
    classDef hub   fill:#d2e3fc,stroke:#1a73e8,stroke-width:3px,color:#174ea6
    classDef leaf  fill:#e6f4ea,stroke:#34a853,stroke-width:2px,color:#0d652d

    H["<b>One endpoint</b><br/>for every team, app and customer"]:::hub

    H --- L1["<b>No API keys</b><br/>Google / Okta / Entra identity"]:::leaf
    H --- L2["<b>Per-caller policy</b><br/>allowed models · RPM · TPM · on/off"]:::leaf
    H --- L3["<b>Never fail on a 429</b><br/>automatic model fallback"]:::leaf
    H --- L4["<b>Chargeback built in</b><br/>every call → BigQuery"]:::leaf
    H --- L5["<b>Any SDK</b><br/>OpenAI · Anthropic · Vertex"]:::leaf
    H --- L6["<b>Your VPC</b><br/>data never leaves your project"]:::leaf
```

| | |
|---|---|
| **Single endpoint** | Every team and customer app calls one URL. No per-team infrastructure. |
| **Zero credential management** | Callers present a Google OIDC identity token. No API keys to rotate, no service-account JSON to distribute. |
| **Per-caller access control** | Allowed models, RPM/TPM limits, and an enable/disable toggle. Changes go live within 60 seconds. |
| **Automatic routing** | Omit the model name and the gateway classifies intent (CODE, ANALYSIS, CREATIVE, GENERAL) and picks from that caller's allowed list. |
| **Automatic fallback** | On a quota error the gateway walks the caller's fallback chain. The caller never sees a 429. |
| **Any SDK, unchanged** | OpenAI, Anthropic and Vertex AI wire formats are auto-detected from the request path and answered in kind. |
| **Chargeback out of the box** | Identity, tenant, model, token counts and your custom labels land in BigQuery on every request. |
| **All models, one GCP bill** | Gemini, Claude and Grok through your Vertex AI quota. No separate provider agreements. |
| **Your own models too** | Vertex AI prediction endpoints and GKE-hosted vLLM/TGI behind the same API. |
| **Scales to zero** | Cloud Run is pay-per-request. No idle cost. |

---

## Where the router sits

A common question: *is the router inside the agent, inside Vertex AI, or somewhere else?*

**It is a separate hop that you own, sitting between your agents and the model endpoints.** Agents keep their SDK. Vertex AI stays unmodified. Everything governable happens in the middle.

```mermaid
flowchart TB
    classDef app    fill:#e8eaed,stroke:#5f6368,stroke-width:2px,color:#202124
    classDef alb    fill:#d2e3fc,stroke:#1a73e8,stroke-width:3px,color:#174ea6
    classDef router fill:#feefc3,stroke:#f9ab00,stroke-width:2px,color:#9a5400
    classDef store  fill:#e6f4ea,stroke:#34a853,stroke-width:2px,color:#0d652d
    classDef models fill:#e9d2fd,stroke:#a142f4,stroke-width:2px,color:#6a1b9a

    A1["ADK agent<br/>on Agent Engine"]:::app
    A2["SaaS app<br/>OpenAI SDK"]:::app
    A3["Internal service<br/>Anthropic SDK"]:::app

    ALB["<b>① Cloud ALB</b> — the front door<br/>single VIP · TLS · IAP auth · WAF · health checks"]:::alb
    GW["<b>② Model Router</b> — the policy engine (Cloud Run)<br/>identity → policy → rate limit → route → fallback → meter"]:::router
    FS[("<b>③ Firestore</b><br/>who may call what")]:::store
    BQ[("<b>④ BigQuery</b><br/>what everyone spent")]:::store
    V["<b>⑤ Vertex AI</b><br/>Gemini · Claude · Grok · your endpoints"]:::models

    A1 --> ALB
    A2 --> ALB
    A3 --> ALB
    ALB --> GW
    GW <--> FS
    GW --> BQ
    GW --> V
```

The ALB reaches Cloud Run through a **serverless NEG** — Cloud Run is the ALB's backend, the normal Google Cloud pattern for putting a load balancer in front of a serverless service. There is no Envoy `ext_proc` callout to operate.

---

## What the Cloud ALB actually does

Most of what makes this production-grade is the load balancer, not our code. The ALB is a Google-managed Envoy fleet: **you don't run it, patch it, or scale it.**

```mermaid
flowchart LR
    classDef alb    fill:#d2e3fc,stroke:#1a73e8,stroke-width:3px,color:#174ea6
    classDef albjob fill:#e8f0fe,stroke:#4285f4,stroke-width:2px,color:#174ea6
    classDef router fill:#feefc3,stroke:#f9ab00,stroke-width:3px,color:#9a5400
    classDef gwjob  fill:#fef7e0,stroke:#f9ab00,stroke-width:2px,color:#9a5400

    subgraph ALB["① Cloud ALB — Google-managed, zero ops"]
        direction TB
        B1["Stable VIP + custom domain"]:::albjob
        B2["TLS termination"]:::albjob
        B3["IAP identity at the edge"]:::albjob
        B4["Cloud Armor WAF + DDoS"]:::albjob
        B5["Health checks + failover"]:::albjob
        B6["Autoscaled proxy fleet"]:::albjob
        B7["Request logging"]:::albjob
    end

    subgraph GW["② Model Router — your ~2k lines"]
        direction TB
        C1["Identity → policy lookup"]:::gwjob
        C2["RPM / TPM rate limiting"]:::gwjob
        C3["Intent classification"]:::gwjob
        C4["Model selection"]:::gwjob
        C5["429 fallback chain"]:::gwjob
        C6["Chargeback logging"]:::gwjob
    end

    ALB ==>|serverless NEG| GW

    style ALB fill:#f8fbff,stroke:#1a73e8,stroke-width:3px,color:#174ea6
    style GW  fill:#fffdf5,stroke:#f9ab00,stroke-width:3px,color:#9a5400
```

Everything in the blue box is config, not code. That is the point: the undifferentiated heavy lifting — availability, TLS, DDoS, edge authentication, scaling the proxy tier — is delegated to a Google SLA-backed service. What's left in the amber box is only the AI-specific policy logic that no load balancer can do for you.

---

## Do I need the load balancer?

**No.** For simple use cases you can skip it entirely and lose only the edge features above.

```mermaid
flowchart TD
    classDef q    fill:#fef7e0,stroke:#f9ab00,stroke-width:2px,color:#9a5400
    classDef yes  fill:#d2e3fc,stroke:#1a73e8,stroke-width:2px,color:#174ea6
    classDef no   fill:#e6f4ea,stroke:#34a853,stroke-width:2px,color:#0d652d

    Q1{"Need a custom domain,<br/>TLS cert, WAF, or<br/>IAP / Okta / Entra SSO?"}:::q
    Q2{"Bringing your own<br/>load balancer?"}:::q

    A["<b>Deploy the ALB</b><br/><code>create_alb = true</code><br/>the default · ~$18/mo"]:::yes
    B["<b>Attach to yours</b><br/><code>create_alb = false</code><br/>+ backend_service_id"]:::no
    C["<b>Skip it</b><br/><code>direct_http_mode = true</code><br/>Cloud Run URL · $0"]:::no

    Q1 -->|Yes| A
    Q1 -->|No| Q2
    Q2 -->|Yes| B
    Q2 -->|No| C
```

With `direct_http_mode = true` you call Cloud Run's own HTTPS URL. You still get managed TLS, Google-grade DDoS absorption, IAM-based invoker checks and autoscaling — Cloud Run provides those itself. **All routing, policy, fallback and chargeback behaviour is identical**, because none of it lives in the ALB.

Add the ALB when you need a stable customer-facing hostname, a WAF, or enterprise SSO federation. That is the honest dividing line.

---

## Is this out of the box or custom?

**Custom, but built entirely from managed Google Cloud services.** Model Router is not a feature you switch on in the Gemini Enterprise agent platform.

```mermaid
flowchart LR
    classDef goog fill:#d2e3fc,stroke:#1a73e8,stroke-width:2px,color:#174ea6
    classDef ours fill:#feefc3,stroke:#f9ab00,stroke-width:2px,color:#9a5400

    G1["Cloud ALB"]:::goog
    G2["Cloud Run"]:::goog
    G3["Firestore"]:::goog
    G4["Vertex AI"]:::goog
    G5["BigQuery"]:::goog
    O["<b>~2k lines of Python</b><br/>+ Terraform<br/><i>the only thing you maintain</i>"]:::ours

    G1 --- O
    G2 --- O
    G3 --- O
    G4 --- O
    G5 --- O
```

Nothing here is a bespoke proxy you have to keep alive. `terraform apply` assembles managed primitives; the only artifact you own is a small Cloud Run container. Vertex AI and Agent Engine are used exactly as documented — no private APIs, no forked SDKs.

---

## Multi-tenancy: how tenant context flows

The important design choice: **tenant identity is never supplied by the caller.** It is derived from the credential, server-side.

```mermaid
flowchart LR
    classDef app   fill:#e8eaed,stroke:#5f6368,stroke-width:2px,color:#202124
    classDef alb   fill:#d2e3fc,stroke:#1a73e8,stroke-width:2px,color:#174ea6
    classDef gw    fill:#feefc3,stroke:#f9ab00,stroke-width:2px,color:#9a5400
    classDef store fill:#e6f4ea,stroke:#34a853,stroke-width:2px,color:#0d652d
    classDef bad   fill:#fad2cf,stroke:#ea4335,stroke-width:2px,color:#a50e0e

    A["Caller<br/><i>sends a signed token —<br/>no tenant header</i>"]:::app
    B["Cloud ALB<br/><i>verifies the token</i>"]:::alb
    C["Model Router<br/><i>token → verified email</i>"]:::gw
    D[("Firestore<br/><i>email → tenant_id,<br/>models, limits, labels</i>")]:::store
    E["Enforce + label<br/><i>rate limit by tenant,<br/>stamp every log line</i>"]:::gw
    X["Spoofed<br/>tenant header"]:::bad

    A --> B --> C --> D --> E
    X -.->|"ignored"| C
```

- **Isolation is not spoofable.** A caller cannot claim another tenant, because `tenant_id` comes from the Firestore document keyed by their verified identity — never from a request header.
- **Rate limits are keyed on `tenant_id`**, so many service accounts belonging to one customer share one budget.
- **`custom_labels`** (`customer_id`, `cost_center`, `team`, …) are attached per caller and flattened onto every chargeback row.

```json
{
  "identity": "app@customer.iam.gserviceaccount.com",
  "tenant_id": "acme-corp",
  "allowed_models": ["gemini-3.6-flash", "claude-sonnet-5"],
  "fallback_models": ["claude-sonnet-5"],
  "rate_limit_rpm": 100,
  "rate_limit_tpm": 500000,
  "custom_labels": { "cost_center": "CC-1234", "team": "search" }
}
```

**For agents that serve many end users:** an ADK agent on Agent Engine runs as one service account, so it maps to one tenant. To bill per end user, give each tenant its own agent deployment and service account, or add an end-user claim to the request body and label from it in your own callback.

---

## Authentication and authorization

Two mechanisms, both handled at the edge before any request reaches the gateway container.

```mermaid
flowchart TB
    classDef app  fill:#e8eaed,stroke:#5f6368,stroke-width:2px,color:#202124
    classDef alb  fill:#d2e3fc,stroke:#1a73e8,stroke-width:2px,color:#174ea6
    classDef gw   fill:#feefc3,stroke:#f9ab00,stroke-width:2px,color:#9a5400
    classDef bad  fill:#fad2cf,stroke:#ea4335,stroke-width:2px,color:#a50e0e

    SA["<b>Service / agent</b><br/>OIDC ID token<br/>aud = gateway URL"]:::app
    HU["<b>Human / federated</b><br/>IAP via Okta,<br/>Entra ID, Workspace"]:::app

    ALB["<b>Cloud ALB</b><br/>verifies signature + audience"]:::alb
    R["<b>401 / 403</b><br/>never reaches compute"]:::bad
    GW["<b>Model Router</b><br/>re-verifies, then looks up<br/>the caller's policy"]:::gw

    SA -->|Authorization: Bearer| ALB
    HU -->|x-goog-iap-jwt-assertion| ALB
    ALB -->|invalid| R
    ALB -->|valid| GW
```

**Machine callers** (agents, backend services) mint a Google OIDC ID token whose audience is the gateway URL and send it as `Authorization: Bearer`. The gateway verifies it again against `BEARER_AUDIENCE` — defence in depth, so a misconfigured ALB can't silently open the door.

**Human and federated callers** go through IAP, which federates with Okta, Microsoft Entra ID and Google Workspace. Unauthenticated requests are rejected at the network boundary.

### The known gap with agent platform APIs

Agent Engine does **not** forward an end user's credentials to downstream APIs the agent calls. The agent authenticates as *itself*, not as the person talking to it. This is a platform behaviour, not something the gateway can work around.

What that means in practice, and how this repo handles it:

| | |
|---|---|
| **What you get** | The agent's own service-account identity, verifiably. Enough for per-agent policy, quotas and chargeback. |
| **What you don't** | End-user identity propagated automatically into the model call. |
| **If you need per-user attribution** | Pass the end user as an explicit claim in your agent's own logic and log it alongside the gateway's chargeback row, or deploy one agent + service account per tenant. |
| **Token lifecycle** | ID tokens last ~1h and Agent Engine instances outlive a single turn. See `cyber_guardian_agent/agent.py` for a refresh-before-expiry pattern. |

---

## How it scales

Three independent tiers, each autoscaling on its own.

```mermaid
flowchart LR
    classDef t1 fill:#e8eaed,stroke:#5f6368,stroke-width:2px,color:#202124
    classDef t2 fill:#d2e3fc,stroke:#1a73e8,stroke-width:2px,color:#174ea6
    classDef t3 fill:#feefc3,stroke:#f9ab00,stroke-width:2px,color:#9a5400
    classDef t4 fill:#e9d2fd,stroke:#a142f4,stroke-width:2px,color:#6a1b9a

    A["<b>Agent runtime</b><br/>Agent Engine<br/><i>Google-managed</i>"]:::t1
    B["<b>Cloud ALB</b><br/>managed Envoy fleet<br/><i>no capacity planning</i>"]:::t2
    C["<b>Model Router</b><br/>Cloud Run · 1 → 100 instances<br/><i>2 vCPU each, scales to zero</i>"]:::t3
    D["<b>Vertex AI</b><br/>your quota + Provisioned Throughput<br/><i>the real ceiling</i>"]:::t4

    A --> B --> C --> D
```

- **The gateway is stateless.** Every instance can serve every caller; there is no session affinity and no leader. Horizontal scaling is just more instances.
- **Cloud Run defaults to 1–100 instances** at 2 vCPU (`infra/modules/cloud-run/main.tf`). Concurrency is left at Cloud Run's default of 80 per vCPU, so headroom is large before you touch `max_instances`.
- **Rate-limit counters are serverless by default.** Atomic Firestore transactions handle rate limiting with zero additional infrastructure and $0 idle cost (sufficient for ~1,000 RPM per tenant). Setting `enable_redis = true` is purely optional for extreme workloads (>1,000+ continuous RPM on a single tenant).
- **Vertex AI quota is the real constraint** long before the gateway is. That is exactly why the fallback chain exists.

Regional ALBs serve one region. For multi-region, deploy a gateway per region and front them with Cloud DNS routing policies.

---

## Why not just LiteLLM?

**These are not competitors — this repo uses LiteLLM.** The ADK agent in `cyber_guardian_agent/` wraps the gateway with ADK's `LiteLlm` model class. LiteLLM is the *client library*; Model Router is the *governed endpoint it points at*.

```mermaid
flowchart LR
    classDef app fill:#e8eaed,stroke:#5f6368,stroke-width:2px,color:#202124
    classDef gw  fill:#feefc3,stroke:#f9ab00,stroke-width:2px,color:#9a5400
    classDef m   fill:#e9d2fd,stroke:#a142f4,stroke-width:2px,color:#6a1b9a
    classDef bad fill:#fad2cf,stroke:#ea4335,stroke-width:2px,color:#a50e0e

    subgraph S1["Client-side config only"]
        direction LR
        L1["Agent<br/>+ LiteLlm"]:::app --> M1["Models"]:::m
        N1["Policy lives in<br/>every agent's config"]:::bad
    end

    subgraph S2["Client library + governed endpoint"]
        direction LR
        L2["Agent<br/>+ LiteLlm"]:::app --> G2["Model<br/>Router"]:::gw --> M2["Models"]:::m
        N2["Policy lives in<br/>one place"]:::gw
    end

    style S1 fill:#fff5f5,stroke:#ea4335,stroke-width:2px,color:#a50e0e
    style S2 fill:#fffdf5,stroke:#f9ab00,stroke-width:2px,color:#9a5400
```

Configuring LiteLLM inside each agent is genuinely simpler — until you have several agents. Then model access rules, rate limits and billing labels are duplicated across every deployment, and revoking a model means redeploying all of them. A central endpoint moves that into one Firestore document per caller, changeable in 60 seconds without touching an agent.

| | Model Router | LiteLLM Proxy | OpenRouter | Vercel AI Gateway |
|---|---|---|---|---|
| Runs in your VPC | **Yes** | Yes (self-hosted) | No | No |
| Auth | **Google IAP / OIDC — Okta, Entra ID, Workspace** | Virtual keys | API key | API key |
| Ingress | **Cloud ALB, Google-managed** | You operate it | Managed (shared) | Managed (shared) |
| Per-caller policy | **Models, RPM, TPM, on/off** | Per-key budgets | Account-level | None |
| Chargeback | **BigQuery + your custom labels** | Tag-based | Credit ledger | Unified billing |
| Quota-aware fallback | **Per-caller ordered chains, PT-aware** | Router fallbacks | Provider only | Provider only |
| Content safety | **Model Armor** | Guardrails plugin | Built-in | None |
| Model coverage | Vertex AI + your own endpoints | 100+ providers | 300+ models | 100+ models |

Use LiteLLM standalone for a single app. Use Model Router when several teams or customers share model access and someone has to answer *who used what, and who pays*.

---

## Supported models

All served through Vertex AI global endpoints — one GCP bill, no separate provider agreements. Partner models must be enabled in Vertex AI Model Garden first.

| Model ID | Publisher | Best for |
|---|---|---|
| `gemini-3.6-flash` | Google | Multimodal, agentic reasoning, creative and general Q&A |
| `gemini-3.5-flash-lite` | Google | Cost-efficient; also the internal intent classifier |
| `claude-opus-5` | Anthropic | Frontier reasoning, complex multi-step tasks |
| `claude-sonnet-5` | Anthropic | Agentic coding, tool use, software engineering |
| `grok-4.20-reasoning` | xAI | Mathematical reasoning, data analysis |

### How auto-routing picks one

Send `"model": "auto"` (or omit it) and the gateway classifies the prompt, then picks from the caller's allowed list.

```mermaid
flowchart LR
    classDef q  fill:#fef7e0,stroke:#f9ab00,stroke-width:2px,color:#9a5400
    classDef i  fill:#d2e3fc,stroke:#1a73e8,stroke-width:2px,color:#174ea6
    classDef m  fill:#e9d2fd,stroke:#a142f4,stroke-width:2px,color:#6a1b9a

    P["Prompt"]:::q --> CL["Classifier<br/>gemini-3.5-flash-lite"]:::q

    CL --> I1["CODE"]:::i --> M1["claude-sonnet-5"]:::m
    CL --> I2["ANALYSIS"]:::i --> M2["grok-4.20-reasoning"]:::m
    CL --> I3["CREATIVE"]:::i --> M3["gemini-3.6-flash"]:::m
    CL --> I4["GENERAL"]:::i --> M4["gemini-3.6-flash"]:::m
```

Naming a model explicitly skips classification entirely. If the preferred model isn't in the caller's `allowed_models`, the gateway uses the first model that is. Intents, examples and mappings live in `gateway/classifier_config.yaml` and can be overridden from GCS without rebuilding the container.

### Your own models

Add fine-tuned Vertex AI prediction endpoints or GKE-hosted vLLM/TGI/SGLang servers to `classifier_config.yaml` and they become ordinary model IDs — callers can't tell the difference.

```yaml
llama-3.1-8b-gke:
  publisher: openai_compatible
  endpoint_url: "http://llama.ai-models.svc.cluster.local:8000/v1/chat/completions"
  model_name: "meta-llama/Llama-3.1-8B-Instruct"
```

→ See [user-guide.md](user-guide.md) for the full custom-endpoint setup.

---

## Never fail on a 429

When Vertex AI returns `429 RESOURCE_EXHAUSTED` — shared quota full, or Provisioned Throughput GSUs exhausted — the gateway walks that caller's ordered fallback chain instead of surfacing the error.

```mermaid
flowchart TB
    classDef try  fill:#fef7e0,stroke:#f9ab00,stroke-width:2px,color:#9a5400
    classDef fail fill:#fad2cf,stroke:#ea4335,stroke-width:2px,color:#a50e0e
    classDef ok   fill:#ceead6,stroke:#34a853,stroke-width:3px,color:#0d652d
    classDef log  fill:#d2e3fc,stroke:#1a73e8,stroke-width:2px,color:#174ea6

    T1["Primary — Provisioned Throughput"]:::try
    F1["429 — GSUs exhausted"]:::fail
    T2["Fallback 1 — pay-as-you-go"]:::try
    F2["429 — shared quota full"]:::fail
    T3["Fallback 2 — next allowed model"]:::try
    OK["<b>200 OK</b> — caller never sees a 429"]:::ok
    LG["Fallback event → BigQuery"]:::log

    T1 --> F1 --> T2 --> F2 --> T3 --> OK
    OK -.-> LG
```

Allocate purchased Provisioned Throughput by tier:

| Tier | Primary | Fallbacks |
|---|---|---|
| Enterprise | `claude-sonnet-5` (PT) | `gemini-3.6-flash`, `grok-4.20-reasoning` |
| Standard | `gemini-3.6-flash` | `gemini-3.5-flash-lite` |
| Dev / test | `gemini-3.5-flash-lite` | *(none)* |

```bash
python scripts/seed_identities.py create \
  --identity enterprise-app@project.iam.gserviceaccount.com \
  --tenant acme-corp --models claude-sonnet-5 \
  --fallback-models "gemini-3.6-flash,grok-4.20-reasoning" \
  --labels '{"tier":"enterprise","cost_center":"CC-001"}'
```

Enterprise callers consume PT first and drop to pay-as-you-go when it's gone. Standard callers never touch PT. Each tier is tracked separately in BigQuery via `custom_labels`.

> **Try it without burning quota:** any model ID ending in `-quota-sim` (e.g. `gemini-3.6-flash-quota-sim`) raises a synthetic 429 and exercises the real fallback path. Demo and test only.

---

## Chargeback and billing

Every request writes a structured entry to Cloud Logging, which a sink exports to BigQuery.

```mermaid
flowchart LR
    classDef gw  fill:#feefc3,stroke:#f9ab00,stroke-width:2px,color:#9a5400
    classDef log fill:#d2e3fc,stroke:#1a73e8,stroke-width:2px,color:#174ea6
    classDef bq  fill:#ceead6,stroke:#34a853,stroke-width:2px,color:#0d652d

    A["Model Router"]:::gw
    B["Cloud Logging<br/><code>ai-gateway-chargeback</code>"]:::log
    C[("BigQuery<br/><code>ai_gateway.ai_gateway_chargeback</code>")]:::bq
    D["Invoices · cost allocation<br/>Looker dashboards"]:::bq

    A -->|"identity · tenant · model<br/>tokens · your labels"| B --> C --> D
```

```sql
SELECT
    JSON_VALUE(json_payload, '$.tenant_id') AS tenant,
    JSON_VALUE(json_payload, '$.model')     AS model,
    SUM(CAST(JSON_VALUE(json_payload, '$.total_tokens') AS INT64)) AS tokens,
    COUNT(*) AS requests
FROM `YOUR_PROJECT.ai_gateway.ai_gateway_chargeback`
WHERE DATE(timestamp) BETWEEN '2026-07-01' AND '2026-07-31'
GROUP BY tenant, model
ORDER BY tokens DESC;
```

> The log sink creates and writes `ai_gateway.ai_gateway_chargeback`. The separately created `ai_gateway.usage_events` table is a schema reference and stays permanently empty — query the sink table, or `usage_events_view`, which Terraform creates to flatten `jsonPayload.*` into flat column names.

```bash
python3 scripts/query_usage.py summary --by tenant   # today, by tenant
python3 scripts/query_usage.py top --days 30         # top spenders this month
python3 scripts/query_usage.py tail --limit 20       # most recent requests
```

→ **[Observability](observability.md)** for the full signal map.

---

## Managing callers

Callers live in Firestore. Edit `gateway-config.yaml` and re-apply Terraform, or use the CLI:

```bash
python scripts/seed_identities.py create \
  --identity app@customer.iam.gserviceaccount.com \
  --tenant customer-acme \
  --models gemini-3.6-flash,claude-sonnet-5 \
  --rpm 200 --tpm 1000000 \
  --labels '{"env":"prod","cost_center":"CC-001"}'

python scripts/seed_identities.py list --tenant customer-acme
python scripts/seed_identities.py update --identity app@customer... --rpm 500
python scripts/seed_identities.py disable --identity app@customer...
python scripts/seed_identities.py delete  --identity app@customer...
```

`disable` is checked live on every request and takes effect immediately. Other changes propagate within 60 seconds (identity cache TTL). No restart, no redeploy.

Set `identity_auto_provision = true` to give any authenticated caller default limits on first request, without pre-registering.

---

## What Terraform deploys

```mermaid
flowchart TB
    classDef on   fill:#ceead6,stroke:#34a853,stroke-width:2px,color:#0d652d
    classDef off  fill:#e8eaed,stroke:#9aa0a6,stroke-width:2px,color:#3c4043

    subgraph D["Deployed by default"]
        direction LR
        R1["Application<br/>Load Balancer"]:::on
        R2["Cloud Run<br/>gateway"]:::on
        R3["Firestore"]:::on
        R4["Artifact<br/>Registry"]:::on
        R5["VPC +<br/>subnets"]:::on
        R6["Log sink →<br/>BigQuery<br/>+ chargeback view"]:::on
    end

    subgraph O["Opt-in"]
        direction LR
        P1["Memorystore Redis<br/><code>enable_redis</code>"]:::off
        P2["Model Armor<br/><code>enable_model_armor</code>"]:::off
        P3["IAP<br/><code>iap_oauth_client_id</code>"]:::off
        P4["Cloud Armor WAF<br/><i>module, wire manually</i>"]:::off
    end

    style D fill:#f4fbf6,stroke:#34a853,stroke-width:2px,color:#0d652d
    style O fill:#fafafa,stroke:#9aa0a6,stroke-width:2px,color:#3c4043
```

Key flags in `terraform.tfvars`:

| Variable | Default | Effect |
|---|---|---|
| `create_alb` | `true` | Create the ALB; `false` reuses one you already own |
| `alb_scheme` | `"internal"` | `"external"` for a public IP — required for Agent Engine callers |
| `iap_oauth_client_id` | `""` | Enable IAP on the ALB backend |
| `enable_redis` | `false` | Memorystore instead of Firestore for rate counters |
| `enable_model_armor` | `false` | Prompt and response safety scanning |
| `identity_auto_provision` | `false` | Auto-register unknown authenticated callers |
| `direct_http_mode` | `false` | Dev/test: skip the ALB, use the Cloud Run URL |
| `skip_iap_verification` | `false` | Dev/test only: accept `x-test-identity`, no token crypto |

Rough GCP cost for a lightly loaded gateway, excluding model tokens: **~$50–100/month**, mostly the ALB (~$18) — Cloud Run and Firestore are near-zero at low traffic.

> ⚠️ Never set `skip_iap_verification = true` in production. `terraform.tfvars` is gitignored — keep real project IDs and secrets out of git.

---

## Optional capabilities

**Content safety — Model Armor.** Scans every prompt and response for PII, harmful content, prompt injection, jailbreak attempts and malicious URIs. Blocked prompts return `403`; blocked responses become a safe placeholder so the caller still gets a valid `200`.

```hcl
enable_model_armor      = true
model_armor_template_id = "my-gateway-policy"
```

**Rate limiting — Firestore (Default) vs Redis (Optional).** Firestore transactions back RPM and TPM counters out of the box with zero extra infrastructure and $0 idle cost (recommended for 95% of workloads, up to ~1,000 RPM per tenant). Memorystore Redis is 100% optional and only needed for extreme workloads exceeding 1,000+ continuous RPM on a single tenant:

```hcl
enable_redis         = true
redis_memory_size_gb = 2
```

**Semantic caching.** Firestore Vector Search serves semantically similar prompts from cache, skipping the model call. Off by default (`ENABLE_SEMANTIC_CACHE=false`) so routing and chargeback stay deterministic. Best for high-repetition workloads — FAQ bots, document Q&A, support triage.

---

## Limitations

- **Google Cloud only.** Model Router runs on GCP and uses Vertex AI. It is not a multi-cloud gateway.
- **Partner models need enabling.** Claude and Grok must be enabled per project in Vertex AI Model Garden, and are not available in every region.
- **Regional ALB, one region.** For multi-region, deploy per region behind Cloud DNS routing policies.
- **Auto-routing costs a classifier call.** Latency-sensitive paths should name the model explicitly to skip it.
- **Streaming is OpenAI-format only**, and bypasses fallback, caching and chargeback.
- **Custom endpoints don't stream** token-by-token; the response is buffered into one SSE event.
- **End-user identity isn't propagated** by Agent Engine — see [the auth gap](#the-known-gap-with-agent-platform-apis).
- **The `telemetry` response block** is only added to OpenAI-format responses.

---

## Deployment guide

→ **[Full deployment and operations guide](user-guide.md)** — prerequisites, enabling APIs, IAP setup, building the image, Terraform, onboarding callers, customizing routing, billing queries, Model Armor, Redis, custom endpoints, and troubleshooting.

```bash
./scripts/build_and_push.sh YOUR_PROJECT_ID us-central1
cp infra/terraform.tfvars.example infra/terraform.tfvars   # edit project_id, region, image
cd infra && terraform init && terraform apply
gcloud auth application-default login
python3 scripts/seed_identities.py create \
  --identity my-app@your-project.iam.gserviceaccount.com \
  --tenant my-team --models gemini-3.6-flash --rpm 100
```

---

## All documentation

| Doc | What's in it |
|---|---|
| [user-guide.md](user-guide.md) | Deployment and operations, end to end |
| [demo-guide.md](demo-guide.md) | Running the demo — ADK agent and governance showcase |
| [observability.md](observability.md) | Every signal the gateway emits and how to read it |
| [scripts/README.md](scripts/README.md) | What each script does |
| [cyber_guardian_agent/README.md](cyber_guardian_agent/README.md) | The ADK demo agent — internals and Agent Engine deploy |
| [AGENTS.md](AGENTS.md) | Repository guide for AI coding agents |
