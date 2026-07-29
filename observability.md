# Observability — seeing what the router actually did

Every request leaves a trail in four places. None of them mention each other,
which is why reading them raw is confusing. This page covers what each one
knows, how to read them together, and where to click in the Cloud Console.

| Source | Knows | Lag |
|---|---|---|
| **Response `telemetry` block** | intent, selected model, fallback, cost estimate | none |
| **ALB access log** | HTTP status, latency, path — *one entry per caller request* | 30–60s |
| **Cloud Run log** | routing decision, fallback warnings, errors | seconds |
| **Chargeback log → BigQuery** | identity, tenant, model, tokens, your custom labels | 1–2 min |

**Start here — one row per turn, all four joined:**

```bash
python3 scripts/trace.py --minutes 15
python3 scripts/trace.py --minutes 60 --tenant dev-team
```

```
TIME      STATUS  INTENT    MODEL SERVED            TOKENS  TENANT      LATENCY      FALLBACK
19:33:02  200     GENERAL   gemini-3.6-flash           612  smoke-test  6.918s
19:34:11  200     CODE      claude-sonnet-5           3251  smoke-test  22.104s
19:34:58  200     ANALYSIS  grok-4.20-reasoning       2884  smoke-test  20.441s
19:35:21  200     EXPLICIT  claude-sonnet-5           2573  smoke-test  23.628s      429 on gemini-3.6-flash-quota-sim -> claude-sonnet-5
```

Four turns, four models, one failover — and every line a `200`.

---

## Two model calls per auto-routed turn

Worth pre-empting, because it shows up in the logs and in your Vertex AI bill:

```
turn ──► classifier   gemini-3.5-flash-lite   ~200ms   32 output tokens max
     └─► answer       <the routed model>
```

The classifier call is deliberately tiny (`temperature=0.0`, a JSON response
schema, 32-token cap) and is **not** chargebacked — only the answer model
produces a billing row. Naming a model explicitly skips the classifier
entirely, and the routing decision logs as `intent EXPLICIT`.

---

## The four sources

### 1. The `telemetry` block (fastest signal)

OpenAI-format responses carry a non-standard block alongside the normal payload:

```json
{
  "telemetry": {
    "intent": "CODE",
    "selected_model": "claude-sonnet-5",
    "fallback_triggered": false,
    "tenant_id": "dev-team",
    "cost_est_usd": 0.009753
  }
}
```

`scripts/demo_showcase.py` prints it per call. The ADK agent surfaces it as the
[routing footer](cyber_guardian_agent/README.md#routing-footer).

> Anthropic and Vertex format responses do **not** get this block — it would
> break strict SDK parsers. Use the logs for those.

### 2. ALB access log — proof the caller saw one request

```bash
gcloud logging read \
  'resource.type="http_external_regional_lb_rule"
   AND resource.labels.forwarding_rule_name="ai-gateway-forwarding-rule"' \
  --freshness=15m --limit=20 \
  --format='value(timestamp.date("%H:%M:%S"), httpRequest.status, httpRequest.latency)'
```

Sampling is 1.0, so every request is captured. **A turn that failed over still
shows exactly one 200 here** — the retry happens inside the gateway and never
crosses the load balancer. That contrast is the fallback demo.

### 3. Cloud Run log — the routing decision

```bash
gcloud logging read \
  'resource.type="cloud_run_revision"
   AND resource.labels.service_name="ai-gateway-service-ext"
   AND textPayload:"ROUTING DECISION"' \
  --freshness=15m --limit=20 --format='value(timestamp.date("%H:%M:%S"), textPayload)'
```

```
>>> [ROUTING DECISION] Identity: svc@… | Intent: CODE | Selected Model: claude-sonnet-5
```

Exactly one per turn the gateway handled — which is why `trace.py` anchors on it.
Swap the filter for `textPayload:"falling back"` to see fallbacks, or
`severity>=ERROR` for genuine failures. A fallback is the gateway working as
designed; an ERROR is not.

### 4. BigQuery chargeback

```bash
python3 scripts/query_usage.py summary --project $PROJECT --by tenant
python3 scripts/query_usage.py top     --project $PROJECT --days 30
python3 scripts/query_usage.py tail    --project $PROJECT --limit 20
```

These query `ai_gateway.usage_events_view`, a Terraform-created view that
flattens the log sink's `jsonPayload.*` into flat columns.

> **Query the view or the sink table — never `ai_gateway.usage_events`.** A
> BigQuery log sink always creates its own table named after the log, so real
> traffic lands in `ai_gateway_chargeback`. The `usage_events` table is a schema
> reference and stays permanently empty. It returns zero rows rather than an
> error, which makes it an easy thing to stare at during a demo.

**Before a demo, prime the table.** `custom_labels` are flattened into each log
entry, so the first traffic carrying a new label key makes BigQuery widen the
sink table's schema — entries arriving *during* that widening are dropped. Send
a few requests as each identity well ahead of time.

Everything at once, including a cost rollup by tenant and model:

```bash
./scripts/verify_backend.sh 15            # last 15 minutes
./scripts/verify_backend.sh 60 dev-team   # filter BigQuery to one tenant
```

---

## In the Cloud Console

| What | Where |
|---|---|
| Routing decisions, fallbacks, errors | **Cloud Run → `ai-gateway-service-ext` → Logs** |
| Request status, latency, 5xx | **Logging → Logs Explorer**, resource `http_external_regional_lb_rule` |
| Chargeback rows | **BigQuery → `ai_gateway` → `usage_events_view`** |
| Latency and request-count charts | **Cloud Run → `ai-gateway-service-ext` → Metrics** |
| Live identity policy | **Firestore → `identities` collection** (doc ID is the email, `@`→`_at_`, `.`→`_`) |

Logs Explorer query covering the gateway and its load balancer together:

```
(resource.type="cloud_run_revision" AND resource.labels.service_name="ai-gateway-service-ext")
OR resource.type="http_external_regional_lb_rule"
```

---

## Why `trace.py` assigns events by interval

Worth knowing if you extend it. Turn *i* owns the window `[t_i, t_i+1)` and
claims any fallback or chargeback event inside it. The obvious alternative —
matching each event to the nearest routing decision — is wrong: a slow turn's
chargeback lands *after* the next turn's routing decision has already been
logged, so the 429 gets credited to the wrong turn. That produced a genuinely
misleading trace before it was fixed.

---

## Related

- **[demo-guide.md](demo-guide.md)** — the scenarios that generate this traffic
- **[scripts/README.md](scripts/README.md)** — script reference
- **[user-guide.md](user-guide.md)** — deployment, billing queries, troubleshooting
