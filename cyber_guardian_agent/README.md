# Cyber Guardian — ADK demo agent

A Google ADK SOC triage agent that routes every model call through the Model
Router Gateway (OpenAI wire format over the external ALB, OIDC bearer auth).
It never talks to Vertex AI directly — `gateway/classifier.py` picks the model
per turn based on intent, and `gateway/llm_client.py` handles fallback on
quota errors.

## Local run

```bash
cd cyber_guardian_agent
cp .env.example .env   # fill in GATEWAY_URL / GATEWAY_AUDIENCE from terraform output
pip install -r requirements.txt

# The caller identity must be seeded in gateway-config.yaml / Firestore first.
# Locally, impersonate the Agent Engine service agent identity that's seeded:
gcloud auth application-default login \
  --impersonate-service-account=service-<PROJECT_NUMBER>@gcp-sa-aiplatform-re.iam.gserviceaccount.com

adk run cyber_guardian_agent
```

## Deploy to Vertex AI Agent Engine

```bash
gcloud storage buckets create gs://$PROJECT-adk-staging --location=$REGION

adk deploy agent_engine \
  --project $PROJECT --region $REGION \
  --staging_bucket gs://$PROJECT-adk-staging \
  --display_name "Cyber Guardian" \
  cyber_guardian_agent
```

Agent Engine executes the deployed agent as the Reasoning Engine service
agent, `service-<PROJECT_NUMBER>@gcp-sa-aiplatform-re.iam.gserviceaccount.com`
— that identity (not your personal account) is what must be seeded in
`gateway-config.yaml` with `allowed_models` / rate limits.

## Demo prompts

**S1 — EDR PowerShell detection (routes to `claude-sonnet-5`, intent `CODE`)**
> EDR alert on HOST-042: `powershell.exe -nop -w hidden -enc
> SQBuAHYAbwBrAGUALQBXAGUAYgBSAGUAcQB1AGUAcwB0ACAALQBVAHIAaQAgAGgAdAB0AHAAOgAvAC8AZQB2AGkAbAAuAGUAeABhAG0AcABsAGUALgBjAG8AbQAvAHAALgBwAHMAMQA=`.
> Decode the command, map it to MITRE ATT&CK, and write a PowerShell
> containment script to isolate the host.

**S2 — IOC / IP reputation check (routes to `gemini-3.6-flash`, intent `GENERAL`)**
> Quick IOC check: we saw 3 outbound connections to 185.220.101.45:9001 from
> HOST-017 in the last hour. Is this a known Tor exit node or C2
> infrastructure? Give me a two-sentence summary for the SOC ticket.

**S3 — Phishing + simulated outage (transparent fallback)**
> `[SIMULATE OUTAGE]` We received a phishing email claiming to be from
> `support@micros0ft-support.com`, SPF fails, and it links to a credential
> harvesting page. Analyze the headers and domain spoofing, and recommend
> sinkholing and SOC alert actions.

The `[SIMULATE OUTAGE]` prefix (stripped before sending to the model) forces
that single turn through the gateway's `*-quota-sim` sentinel, which raises a
synthetic 429 and walks the identity's `fallback_models` chain — the
Playground still shows a normal answer; the fallback shows up in
`telemetry.fallback_triggered` and the resolved billed model in BigQuery.

## S4 — one conversation, three models (the multi-model story)

The three scenarios above use separate sessions. To show *dynamic* routing,
run these four turns **in a single session** — same agent, same chat, no model
ever named by the caller. Each turn is stamped with the model that served it.

1. *"Quick IOC check: 3 outbound connections to 185.220.101.45:9001 from
   HOST-017. Is this a Tor exit node? Two sentences for the SOC ticket."*
   → `GENERAL` → **gemini-3.6-flash** (~7s, ~$0.00008)
2. *"Now write me a PowerShell containment script that blocks that IP at the
   host firewall and isolates HOST-017."*
   → `CODE` → **claude-sonnet-5** (~22s, ~$0.0096)
3. *"Correlate this with our other telemetry: 47 failed logins on HOST-017 over
   20 minutes, then a 2.3 GB outbound transfer at 03:14. Statistically, is this
   data exfiltration or a false positive? Reason through the evidence."*
   → `ANALYSIS` → **grok-4.20-reasoning** (~20s, ~$0.0101)
4. *"[SIMULATE OUTAGE] ..."* (the S3 phishing prompt) → transparent failover.

Three publishers — Google, Anthropic, xAI — inside one conversation, chosen
per turn from the message content. The cost column is the argument: the cheap
model answers the cheap question.

## Routing footer

Each answer ends with a line naming the intent, the model that served it, the
token count, the cost estimate, and the tenant — read from the gateway's
`telemetry` block. Set `SHOW_ROUTING_FOOTER=false` for a clean transcript.

The block survives litellm but not ADK's `LlmResponse`, so `agent.py` captures
it at the `LiteLLMClient` boundary. Footers are stripped from replayed
assistant turns before each call: left in history, the model imitates the
format and invents an intent and a model name that never existed.

## Correlating the backend

`scripts/trace.py` stitches the ALB access log, the routing decision, the
fallback warning, and the chargeback event into one row per turn:

```bash
python3 scripts/trace.py --minutes 15
python3 scripts/trace.py --minutes 60 --tenant dev-team
```
