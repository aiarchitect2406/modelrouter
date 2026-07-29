#!/usr/bin/env bash
# Verify what the gateway actually did, across all four backend surfaces.
#
# Run this after driving traffic through the agent (adk web / Agent Engine
# playground) or scripts/demo_showcase.py. It answers, in order:
#   1. Did the request reach the ALB, and with what status?
#   2. Which model did the gateway route each turn to, and why?
#   3. Did fallback trigger, and did the retry succeed?
#   4. Did the chargeback row land in BigQuery with the right tenant + labels?
#
# Usage:
#   ./scripts/verify_backend.sh                # last 15 minutes
#   ./scripts/verify_backend.sh 60             # last 60 minutes
#   ./scripts/verify_backend.sh 15 dev-team    # filter BigQuery to one tenant

set -uo pipefail

SINCE_MIN="${1:-15}"
TENANT="${2:-}"
PROJECT="${PROJECT:-$(gcloud config get-value project 2>/dev/null)}"
SERVICE="${SERVICE:-ai-gateway-service-ext}"
FORWARDING_RULE="${FORWARDING_RULE:-ai-gateway-forwarding-rule}"
FRESHNESS="${SINCE_MIN}m"

section() { printf '\n\033[1m%s\033[0m\n%s\n' "$1" "$(printf '=%.0s' {1..78})"; }

echo "Model Router — backend verification"
echo "  project=${PROJECT}  window=last ${SINCE_MIN}m  service=${SERVICE}"

# ── 1. ALB — did traffic arrive, and did any of it 5xx? ──────────────────────
# One entry per caller request. A fallback is internal to the gateway, so a
# turn that failed over still shows exactly one 200 here — that contrast is
# the point: the caller never saw the 429.
section "1. ALB (external regional) — one entry per caller request"
gcloud logging read \
  "resource.type=\"http_external_regional_lb_rule\"
   AND resource.labels.forwarding_rule_name=\"${FORWARDING_RULE}\"" \
  --project="${PROJECT}" --freshness="${FRESHNESS}" --limit=100 \
  --format='value(timestamp.date("%H:%M:%S"),
                  httpRequest.status,
                  httpRequest.requestMethod,
                  httpRequest.requestUrl,
                  httpRequest.latency)' 2>/dev/null \
  | sed 's|http://[0-9.]*||' \
  || echo "  (no ALB entries in window)"

fivexx=$(gcloud logging read \
  "resource.type=\"http_external_regional_lb_rule\"
   AND resource.labels.forwarding_rule_name=\"${FORWARDING_RULE}\"
   AND httpRequest.status>=500" \
  --project="${PROJECT}" --freshness="${FRESHNESS}" --limit=50 \
  --format='value(timestamp)' 2>/dev/null | wc -l)
echo "  -> 5xx responses in window: ${fivexx}"

# ── 2. Routing decisions — the classifier's verdict per turn ─────────────────
section "2. Gateway routing decisions (identity | intent | selected model)"
gcloud logging read \
  "resource.type=\"cloud_run_revision\"
   AND resource.labels.service_name=\"${SERVICE}\"
   AND textPayload:\"ROUTING DECISION\"" \
  --project="${PROJECT}" --freshness="${FRESHNESS}" --limit=50 \
  --format='value(timestamp.date("%H:%M:%S"), textPayload)' 2>/dev/null \
  | sed 's/>>> \[ROUTING DECISION\] //' \
  || echo "  (no routing decisions in window)"

# ── 3. Fallback — the 429 the caller never saw ───────────────────────────────
section "3. Fallback chain activity (429 / quota → next model)"
fb=$(gcloud logging read \
  "resource.type=\"cloud_run_revision\"
   AND resource.labels.service_name=\"${SERVICE}\"
   AND (textPayload:\"falling back\" OR textPayload:\"Fallback succeeded\")" \
  --project="${PROJECT}" --freshness="${FRESHNESS}" --limit=30 \
  --format='value(timestamp.date("%H:%M:%S"), textPayload)' 2>/dev/null)
if [[ -n "${fb}" ]]; then echo "${fb}"; else echo "  (no fallback triggered in window)"; fi

# Errors are reported separately from fallback: a fallback is the gateway
# working as designed, an ERROR is not.
section "4. Gateway errors (should be empty)"
err=$(gcloud logging read \
  "resource.type=\"cloud_run_revision\"
   AND resource.labels.service_name=\"${SERVICE}\"
   AND severity>=ERROR" \
  --project="${PROJECT}" --freshness="${FRESHNESS}" --limit=20 \
  --format='value(timestamp.date("%H:%M:%S"), textPayload)' 2>/dev/null)
if [[ -n "${err}" ]]; then
  echo "${err}"
  echo "  -> investigate before demoing"
else
  echo "  none — clean"
fi

# ── 5. Chargeback in BigQuery — the money slide ──────────────────────────────
# Queries the sink-created table, not the empty usage_events reference table.
section "5. BigQuery chargeback trail"
tenant_filter=""
[[ -n "${TENANT}" ]] && tenant_filter="AND jsonPayload.tenant_id = '${TENANT}'"

bq query --project_id="${PROJECT}" --use_legacy_sql=false --format=pretty "
SELECT
  FORMAT_TIMESTAMP('%H:%M:%S', timestamp)        AS t,
  jsonPayload.tenant_id                          AS tenant,
  jsonPayload.intent                             AS intent,
  jsonPayload.model                              AS model,
  CAST(jsonPayload.total_tokens AS INT64)        AS tokens,
  jsonPayload.team                               AS team,
  jsonPayload.cost_center                        AS cost_center
FROM \`${PROJECT}.ai_gateway.ai_gateway_chargeback\`
WHERE timestamp > TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL ${SINCE_MIN} MINUTE)
  ${tenant_filter}
ORDER BY timestamp DESC
LIMIT 50" 2>&1 | grep -v '^Waiting on' || echo "  (query failed or no rows)"

section "6. Cost rollup by tenant + model"
bq query --project_id="${PROJECT}" --use_legacy_sql=false --format=pretty "
SELECT
  jsonPayload.tenant_id                          AS tenant,
  jsonPayload.cost_center                        AS cost_center,
  jsonPayload.model                              AS model,
  COUNT(*)                                       AS calls,
  SUM(CAST(jsonPayload.total_tokens AS INT64))   AS total_tokens
FROM \`${PROJECT}.ai_gateway.ai_gateway_chargeback\`
WHERE DATE(timestamp) = CURRENT_DATE()
GROUP BY tenant, cost_center, model
ORDER BY total_tokens DESC" 2>&1 | grep -v '^Waiting on' || echo "  (query failed)"

echo
echo "Note: chargeback rows reach BigQuery via a log sink — allow ~1-2 minutes"
echo "after a turn before expecting them. Cloud Logging has them immediately:"
echo "  gcloud logging read 'logName:\"ai-gateway-chargeback\"' --freshness=10m --limit=5"
