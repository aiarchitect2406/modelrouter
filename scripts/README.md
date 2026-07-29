# scripts/

Seven scripts, three jobs: **deploy**, **operate**, **demo**.

| Script | Job | Use when |
|---|---|---|
| [`build_and_push.sh`](build_and_push.sh) | deploy | Build the gateway image and push to Artifact Registry |
| [`apply_config.py`](apply_config.py) | operate | Sync `gateway-config.yaml` → Firestore (also run by `terraform apply`) |
| [`seed_identities.py`](seed_identities.py) | operate | Ad-hoc caller CRUD without editing the YAML |
| [`query_usage.py`](query_usage.py) | operate | Chargeback reporting from BigQuery |
| [`demo_showcase.py`](demo_showcase.py) | demo | Governance features a chat UI can't show |
| [`trace.py`](trace.py) | demo | One row per turn, all log sources joined |
| [`verify_backend.sh`](verify_backend.sh) | demo | Sweep all backend surfaces after a demo run |

---

## Deploy

```bash
./scripts/build_and_push.sh YOUR_PROJECT_ID us-central1
```

## Operate

**`apply_config.py`** — declarative, and the one to prefer.
[`gateway-config.yaml`](../gateway-config.yaml) is the source of truth for who
may call the gateway; `terraform apply` runs this automatically when the file's
hash changes.

```bash
python3 scripts/apply_config.py --project $PROJECT
python3 scripts/apply_config.py --project $PROJECT --prune   # delete callers no longer listed
```

**`seed_identities.py`** — imperative CRUD for one-off changes.

```bash
python3 scripts/seed_identities.py create --project $PROJECT \
  --identity app@customer.iam.gserviceaccount.com --tenant customer-acme \
  --models gemini-3.6-flash,claude-sonnet-5 --fallback-models claude-sonnet-5 \
  --rpm 100 --labels '{"cost_center":"CC-001"}'

python3 scripts/seed_identities.py list    --tenant customer-acme
python3 scripts/seed_identities.py update  --identity app@… --rpm 500
python3 scripts/seed_identities.py disable --identity app@…
python3 scripts/seed_identities.py delete  --identity app@…
```

`disable` takes effect on the next request; everything else propagates within
60s (identity cache TTL).

**`query_usage.py`** — queries `ai_gateway.usage_events_view`, the
Terraform-created view over the log sink's table.

```bash
python3 scripts/query_usage.py summary --project $PROJECT --by tenant --days 7
python3 scripts/query_usage.py top     --project $PROJECT --days 30
python3 scripts/query_usage.py tail    --project $PROJECT --limit 20
python3 scripts/query_usage.py sql     --project $PROJECT --query "SELECT model, COUNT(*) c FROM {table} GROUP BY model"
```

## Demo

**`demo_showcase.py`** — six governance sections against a live gateway:
auto-routing, explicit override, `403` model-not-allowed, `429` rate limit,
OpenAI vs Anthropic wire-format parity, transparent fallback. Prints the raw
`telemetry` block per call.

```bash
python3 scripts/demo_showcase.py --gateway-url http://$GATEWAY_IP
```

**`trace.py`** — joins the ALB access log, routing decision, fallback warning
and chargeback event into one row per turn.

```bash
python3 scripts/trace.py --minutes 15
python3 scripts/trace.py --minutes 60 --tenant dev-team --verbose
```

**`verify_backend.sh`** — six-section sweep: ALB entries and 5xx count, routing
decisions, fallback activity, gateway errors, the BigQuery chargeback trail, and
a cost rollup by tenant and model.

```bash
./scripts/verify_backend.sh          # last 15 minutes
./scripts/verify_backend.sh 60 dev-team
```

Both honour `PROJECT`, `SERVICE` and `FORWARDING_RULE` as environment overrides
if your resource names differ from the Terraform defaults.

---

See **[observability.md](../observability.md)** for what each log source knows
and how to read them, and **[demo-guide.md](../demo-guide.md)** for the
scenarios that generate the traffic.
