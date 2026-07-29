# Demo guide — showing model routing end to end

A 15-minute walkthrough that makes the routing decision **visible**: in the chat
UI, in the terminal, and in the backend logs. Two vehicles:

| | What it shows | Audience |
|---|---|---|
| **[Cyber Guardian ADK agent](#1--the-adk-agent-adk-web)** | Dynamic per-turn routing across three publishers inside one conversation | "Does my agent have to change?" |
| **[`scripts/demo_showcase.py`](#2--the-governance-showcase-terminal)** | Governance an agent can't show: 403, 429, wire-format parity | "Who controls what my teams can call?" |

Backend verification for both is in **[observability.md](observability.md)**.

---

## Before you start

```bash
export PROJECT=YOUR_PROJECT_ID
export GATEWAY_IP=$(terraform -chdir=infra output -raw gateway_ip)
```

**The demo identity decides the whole story.** The gateway routes to the
caller's `allowed_models`, so an identity with only `gemini-3.6-flash` silently
answers *every* prompt with Gemini — the multi-model demo quietly becomes a
single-model demo, with no error anywhere. Point ADC at an identity seeded with
the full catalog before you start:

```bash
gcloud auth application-default login \
  --impersonate-service-account=gateway-smoke@$PROJECT.iam.gserviceaccount.com
```

Confirm which identity the gateway actually saw after your first turn — this is
the single most common cause of a demo that "isn't routing":

```bash
python3 scripts/trace.py --minutes 5
```

Callers and their model allow-lists live in
[`gateway-config.yaml`](gateway-config.yaml); `python3 scripts/apply_config.py
--project $PROJECT` pushes changes, live within 60s (identity cache TTL).

---

## 1 — The ADK agent (`adk web`)

```bash
cd cyber_guardian_agent
cp .env.example .env        # GATEWAY_URL / GATEWAY_AUDIENCE from terraform output
pip install -r requirements.txt
cd .. && adk web . --port 8765
```

Every answer is stamped with a footer naming the model that served it:

```
---
*Model Router — intent `CODE` → **claude-sonnet-5** · 3,251 tokens · $0.009753 · tenant `dev-team`*
```

Set `SHOW_ROUTING_FOOTER=false` for a clean transcript. How the footer is
produced — and why footers are stripped from replayed history — is in
[cyber_guardian_agent/README.md](cyber_guardian_agent/README.md#routing-footer).

### The four-turn conversation

Run these **in one session**, in order. The caller never names a model; each
turn is classified from its own content.

| # | Prompt | Intent | Serves | Point to make |
|---|---|---|---|---|
| 1 | *"Quick IOC check: 3 outbound connections to 185.220.101.45:9001 from HOST-017. Is this a Tor exit node? Two sentences for the SOC ticket."* | `GENERAL` | **gemini-3.6-flash** ~7s, ~$0.00008 | Cheap question, cheap model |
| 2 | *"Now write me a PowerShell containment script that blocks that IP at the host firewall and isolates HOST-017."* | `CODE` | **claude-sonnet-5** ~22s, ~$0.0096 | Same chat, different publisher — the *content* moved it |
| 3 | *"Correlate this with our other telemetry: 47 failed logins on HOST-017 over 20 minutes, then a 2.3 GB outbound transfer at 03:14. Statistically, is this data exfiltration or a false positive? Reason through the evidence."* | `ANALYSIS` | **grok-4.20-reasoning** ~20s, ~$0.0101 | Three publishers, one conversation |
| 4 | `[SIMULATE OUTAGE]` + the phishing prompt below | `EXPLICIT` | **claude-sonnet-5** after a 429 | The caller saw one clean answer |

**Turn 4 prompt:**
> `[SIMULATE OUTAGE]` We received a phishing email claiming to be from
> `support@micros0ft-support.com`, SPF fails, and it links to a credential
> harvesting page. Analyze the headers and domain spoofing, and recommend
> sinkholing and SOC alert actions.

`[SIMULATE OUTAGE]` is stripped before the prompt reaches the model; it forces
that one turn onto `gemini-3.6-flash-quota-sim`, which raises a synthetic 429
inside the gateway. The footer names both sides:

```
*⚠️ **gemini-3.6-flash-quota-sim** returned 429 — transparently failed over to
 **claude-sonnet-5**. The caller saw one successful response.*
```

> **Sharp edge — the failover must cross publishers to be legible.** The chain
> the gateway walks is `[requested] + fallback_models + remaining allowed_models`.
> With no explicit `fallback_models`, `gemini-3.6-flash-quota-sim` falls through
> to `gemini-3.6-flash` — its own real counterpart. That is a correct failover
> but it *looks* like a retry. Give any identity used for this demo an explicit
> `fallback_models` naming a different publisher.

### What to say while it runs

- **Turn 1 → 2 is the whole pitch.** Nothing in the agent changed between them;
  no model name appears anywhere in the agent code. `model="openai/auto"` is the
  only routing configuration, and it lives in one line.
- **Cost is the argument, not latency.** Turn 2 costs ~120× turn 1. Routing the
  cheap question to the cheap model is the recurring saving.
- **Turn 4 is a non-event by design.** The interesting thing is what the user
  *didn't* see: no error, no retry, no spinner. Then show the 429 in the logs.

---

## 2 — The governance showcase (terminal)

Things a chat UI cannot show — a blocked model, an enforced rate limit, and the
same prompt answered through two different SDK wire formats:

```bash
python3 scripts/demo_showcase.py --gateway-url http://$GATEWAY_IP
```

Six sections: auto-routing across intents · explicit model override · a
`403` for a model outside `allowed_models` · a real `429` from bursting past
RPM · the same prompt via OpenAI `/v1/chat/completions` **and** Anthropic
`/v1/messages` · transparent fallback via `-quota-sim`.

Unlike the agent, this prints the raw `telemetry` block per call, so the
`selected_model` / `fallback_triggered` / `cost_est_usd` fields are on screen.

---

## 3 — Then show the backend

```bash
python3 scripts/trace.py --minutes 15          # one row per turn, all sources joined
./scripts/verify_backend.sh 15                 # ALB, routing, fallback, errors, BigQuery
```

`trace.py` is the money slide — it puts the four turns above on four lines with
the model, tokens, latency and fallback for each. Full detail, plus the Cloud
Console click-paths, in **[observability.md](observability.md)**.

---

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| Every turn routes to `gemini-3.6-flash` | ADC resolved to an identity whose `allowed_models` holds only that model | Re-run the impersonated `application-default login` above; confirm with `trace.py` |
| Turn 4 "fails over" to `gemini-3.6-flash` | No explicit `fallback_models` on the identity | Add a different-publisher fallback in `gateway-config.yaml`, re-apply |
| A footer names an intent or model that doesn't exist | Old footer replayed as history and imitated by the model | Fixed in `before_model`; make sure you're on current `agent.py` |
| `403 model not allowed` | Model missing from that caller's `allowed_models` | Expected in showcase section 3 — otherwise edit `gateway-config.yaml` |
| Config edit had no effect | 60s identity cache TTL | Wait 60s |
| `trace.py` shows no rows | ALB access logs lag 30–60s | Re-run shortly |
| `502` on a partner model | Not enabled in Vertex AI Model Garden | Enable Claude / Grok for the project |

---

## Related

- **[observability.md](observability.md)** — every signal the gateway emits and how to read it
- **[cyber_guardian_agent/README.md](cyber_guardian_agent/README.md)** — agent internals, Agent Engine deploy
- **[scripts/README.md](scripts/README.md)** — what each script is for
- **[user-guide.md](user-guide.md)** — deployment and operations
