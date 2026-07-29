terraform {
  required_version = ">= 1.5"
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 5.0"
    }
    google-beta = {
      source  = "hashicorp/google-beta"
      version = "~> 5.0"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.0"
    }
    archive = {
      source  = "hashicorp/archive"
      version = "~> 2.4.0"
    }
  }
}

provider "google" {
  project = var.project_id
  region  = var.region
}

provider "google-beta" {
  project = var.project_id
  region  = var.region
}

# ── Enable required APIs ────────────────────────────────────────────────────────
resource "google_project_service" "apis" {
  for_each = toset([
    "compute.googleapis.com",
    "run.googleapis.com",
    "firestore.googleapis.com",
    "logging.googleapis.com",
    "monitoring.googleapis.com",
    "bigquery.googleapis.com",
    "artifactregistry.googleapis.com",
    "networkservices.googleapis.com",
    "iap.googleapis.com",
    "vpcaccess.googleapis.com",
    "cloudfunctions.googleapis.com",
    "cloudbuild.googleapis.com",
    "secretmanager.googleapis.com",
    "aiplatform.googleapis.com",
    "storage.googleapis.com",
  ])
  service            = each.value
  disable_on_destroy = false
}

# ── Networking ──────────────────────────────────────────────────────────────────
module "vpc" {
  count  = var.create_vpc ? 1 : 0
  source = "./modules/vpc"

  project_id         = var.project_id
  region             = var.region
  proxy_subnet_cidr  = var.proxy_subnet_cidr
  vpc_connector_cidr = var.vpc_connector_cidr

  depends_on = [google_project_service.apis]
}

locals {
  vpc_id    = var.create_vpc ? module.vpc[0].vpc_id : var.vpc_id
  subnet_id = var.create_vpc ? module.vpc[0].subnet_id : var.subnet_id
  connector = var.create_vpc ? module.vpc[0].connector_id : ""

  external_alb = var.create_alb && var.alb_scheme == "external"
}

# ── Static public IP for the external ALB ───────────────────────────────────────
# Reserved so the gateway URL — and therefore the OIDC token audience callers must
# mint against (BEARER_AUDIENCE) — stays stable across applies.
resource "google_compute_address" "gateway_external" {
  count        = local.external_alb ? 1 : 0
  name         = "ai-gateway-external-ip"
  region       = var.region
  address_type = "EXTERNAL"
  network_tier = "STANDARD"

  depends_on = [google_project_service.apis]
}

locals {
  # Audience that callers must use when minting their OIDC ID token, and that the
  # gateway verifies tokens against. Empty (audience check skipped) for internal
  # ALB / dev deployments where the URL isn't known ahead of time.
  gateway_audience = local.external_alb ? "http://${google_compute_address.gateway_external[0].address}" : ""
}

# ── Demo caller service accounts ───────────────────────────────────────────────
# Identities used by the demo/verification tooling. Their gateway policy (allowed
# models, rate limits, chargeback labels) lives in gateway-config.yaml → Firestore;
# these are just the IAM principals that mint the OIDC tokens.
#
#   showcase-user       — scripts/demo_showcase.py; tenant fintech-corp, rpm 5
#   gateway-smoke       — post-deploy smoke test; tenant smoke-test
#   unregistered-caller — deliberately NOT in gateway-config.yaml, so it passes
#                         Cloud Run's invoker check and is then rejected 403 by the
#                         gateway itself. Demonstrates that authentication and
#                         authorization are separate layers.
locals {
  demo_caller_ids = var.create_demo_callers ? [
    "showcase-user",
    "gateway-smoke",
    "unregistered-caller",
  ] : []

  # Derived statically rather than read back from the resource, so downstream
  # for_each keys are known at plan time.
  demo_caller_emails = [
    for id in local.demo_caller_ids : "${id}@${var.project_id}.iam.gserviceaccount.com"
  ]
}

resource "google_service_account" "demo_callers" {
  for_each = toset(local.demo_caller_ids)

  account_id   = each.value
  display_name = "Model Router demo caller — ${each.value}"

  depends_on = [google_project_service.apis]
}

# Let the operator running the demo mint ID tokens as these accounts
# (gcloud ... --impersonate-service-account / IDTokenCredentials).
resource "google_service_account_iam_member" "demo_caller_impersonation" {
  for_each = var.demo_operator_principal != "" ? google_service_account.demo_callers : {}

  service_account_id = each.value.name
  role               = "roles/iam.serviceAccountTokenCreator"
  member             = var.demo_operator_principal
}

locals {
  # Vertex AI Agent Engine executes agent code as the Reasoning Engine service agent.
  agent_engine_sa = "serviceAccount:service-${var.project_number}@gcp-sa-aiplatform-re.iam.gserviceaccount.com"

  # Principals allowed to invoke Cloud Run. The serverless NEG does not authenticate
  # on the caller's behalf, so Cloud Run checks the caller's own token against this
  # list — allUsers is blocked by org policy in most enterprise orgs.
  gateway_invokers = local.external_alb ? concat(
    var.project_number != "" ? [local.agent_engine_sa] : [],
    [for email in local.demo_caller_emails : "serviceAccount:${email}"],
    var.extra_gateway_invokers,
  ) : []
}

# ── Artifact Registry ────────────────────────────────────────────────────────────
module "artifact_registry" {
  source     = "./modules/artifact-registry"
  project_id = var.project_id
  region     = var.region

  depends_on = [google_project_service.apis]
}

# ── Firestore (identity registry + rate counters) ───────────────────────────────
module "firestore" {
  source     = "./modules/firestore"
  project_id = var.project_id
  region     = var.region

  depends_on = [google_project_service.apis]
}

# ── Memorystore Redis (optional, high-scale rate limiting) ──────────────────────
module "memorystore" {
  count  = var.enable_redis ? 1 : 0
  source = "./modules/memorystore"

  project_id     = var.project_id
  region         = var.region
  memory_size_gb = var.redis_memory_size_gb
  vpc_id         = local.vpc_id
  subnet_id      = local.subnet_id

  depends_on = [module.vpc]
}

# ── Cloud Run: Service Extension callout ─────────────────────────────────────────
module "service_ext_run" {
  source = "./modules/cloud-run"

  project_id   = var.project_id
  region       = var.region
  service_name = "ai-gateway-service-ext"
  image        = var.service_ext_image
  connector_id = local.connector
  ingress      = var.direct_http_mode ? "all" : "internal-and-cloud-load-balancing"

  # A serverless NEG forwards the caller's request without minting its own Cloud Run
  # credential, so Cloud Run validates the caller's own token. That token is minted
  # for the ALB URL, so the ALB URL is registered as a custom audience and the caller
  # principals are granted run.invoker explicitly. Cloud Run then forwards the same
  # Authorization header to the container, where the gateway verifies it again
  # against BEARER_AUDIENCE and looks the identity up in Firestore.
  custom_audiences = local.gateway_audience != "" ? [local.gateway_audience] : []
  invoker_members  = local.gateway_invokers

  env_vars = merge(
    {
      VERTEX_PROJECT            = var.project_id
      VERTEX_REGION             = var.region
      RATE_LIMITER_BACKEND      = var.enable_redis ? "redis" : "firestore"
      DEFAULT_RPM               = tostring(var.default_rate_limit_rpm)
      DEFAULT_TPM               = tostring(var.default_rate_limit_tpm)
      CLASSIFIER_CONFIG_GCS_URI = var.classifier_config_gcs_uri
      FIRESTORE_DATABASE        = "(default)"
      ENABLE_MODEL_ARMOR        = tostring(var.enable_model_armor)
      MODEL_ARMOR_TEMPLATE_ID   = var.model_armor_template_id
      IDENTITY_AUTO_PROVISION   = tostring(var.identity_auto_provision)
      SKIP_IAP_VERIFICATION     = tostring(var.skip_iap_verification)
      # Audience the gateway requires in caller OIDC ID tokens. Empty = accept any
      # audience (internal ALB / dev, where the URL isn't known ahead of time).
      BEARER_AUDIENCE = local.gateway_audience
      # Off by default: a cache hit skips the model call, so rehearsed demo prompts
      # would return instantly and log a zero-token chargeback row.
      ENABLE_SEMANTIC_CACHE = "false"
    },
    var.enable_redis ? {
      REDIS_HOST = module.memorystore[0].redis_host
      REDIS_PORT = tostring(module.memorystore[0].redis_port)
    } : {}
  )

  depends_on = [google_project_service.apis, module.firestore, google_service_account.demo_callers]
}

# ── Application Load Balancer ──────────────────────────────────────────────────
# alb_scheme picks internal (private VIP) or external (public IP) — see variables.tf.
# Optional: set create_alb=false to attach the gateway to an existing ALB you manage
# outside this Terraform. Provide existing_backend_service_id and
# existing_forwarding_rule_id in that case.
# IAP is enabled when iap_oauth_client_id is non-empty (recommended for production).
module "load_balancer" {
  count  = var.create_alb ? 1 : 0
  source = "./modules/load-balancer"

  project_id              = var.project_id
  region                  = var.region
  vpc_id                  = local.vpc_id
  subnet_id               = local.subnet_id
  service_ext_svc_name    = "ai-gateway-service-ext"
  iap_oauth_client_id     = var.iap_oauth_client_id
  iap_oauth_client_secret = var.iap_oauth_client_secret
  alb_scheme              = var.alb_scheme
  external_ip_address     = local.external_alb ? google_compute_address.gateway_external[0].address : ""

  depends_on = [module.service_ext_run, module.vpc]
}

locals {
  # Route to either the Terraform-managed ALB or a bring-your-own one.
  backend_service_id = var.create_alb ? module.load_balancer[0].backend_service_id : var.existing_backend_service_id
  forwarding_rule_id = var.create_alb ? module.load_balancer[0].forwarding_rule_id : var.existing_forwarding_rule_id
}


# ── Model Armor (optional content sanitization) ────────────────────────────────
module "model_armor" {
  count  = var.enable_model_armor ? 1 : 0
  source = "./modules/model-armor"

  project_id              = var.project_id
  region                  = var.region
  model_armor_template_id = var.model_armor_template_id
  vpc_id                  = local.vpc_id
  subnet_id               = local.subnet_id

  depends_on = [module.vpc, google_project_service.apis]
}

# ── Cloud Logging: BigQuery export for chargeback / billing ───────────────────
# The custom_labels in each identity record (cost_center, team, env, etc.) are
# written as top-level fields in every log entry and appear as queryable columns
# in BigQuery — this is the GCP billing integration layer.
resource "google_bigquery_dataset" "gateway_usage" {
  dataset_id  = "ai_gateway"
  location    = var.region
  description = "AI Gateway usage and chargeback events — queryable by cost_center, team, model, etc."
}

# Reference schema for chargeback events.
#
# NOTE: the log sink below does NOT write here. A BigQuery log sink always creates
# its own table named after the log ("ai-gateway-chargeback" → ai_gateway_chargeback)
# with the raw Cloud Logging shape (timestamp + jsonPayload.*), so this table stays
# empty. It documents the event contract and is the target you'd load into from a
# custom ETL. To query real traffic, use ai_gateway.ai_gateway_chargeback, or the
# usage_events_view created post-deploy (see user-guide.md) which flattens
# jsonPayload.* into these column names for scripts/query_usage.py.
resource "google_bigquery_table" "usage_events" {
  dataset_id          = google_bigquery_dataset.gateway_usage.dataset_id
  table_id            = "usage_events"
  deletion_protection = false
  schema              = <<EOF
[
  {"name": "tenant_id",      "type": "STRING",    "description": "Tenant/team identifier"},
  {"name": "identity",       "type": "STRING",    "description": "IAP caller email (user or service account)"},
  {"name": "model",          "type": "STRING",    "description": "LLM model used"},
  {"name": "intent",         "type": "STRING",    "description": "Classified intent or EXPLICIT"},
  {"name": "input_tokens",   "type": "INTEGER",   "description": "Prompt token count"},
  {"name": "output_tokens",  "type": "INTEGER",   "description": "Completion token count"},
  {"name": "total_tokens",   "type": "INTEGER",   "description": "Total token count"},
  {"name": "timestamp",      "type": "TIMESTAMP", "description": "Request timestamp"},
  {"name": "request_id",     "type": "STRING",    "description": "Unique request ID"},
  {"name": "env",            "type": "STRING",    "description": "Custom label: environment"},
  {"name": "cost_center",    "type": "STRING",    "description": "Custom label: cost center"},
  {"name": "team",           "type": "STRING",    "description": "Custom label: team name"}
]
EOF
}

resource "google_logging_project_sink" "chargeback_to_bq" {
  name        = "ai-gateway-chargeback-bq"
  destination = "bigquery.googleapis.com/projects/${var.project_id}/datasets/${google_bigquery_dataset.gateway_usage.dataset_id}"
  filter      = "logName=\"projects/${var.project_id}/logs/ai-gateway-chargeback\""

  # Give the sink its own service identity so we can grant it write access to the
  # dataset below. Without this the sink falls back to the shared logging writer,
  # which has no dataset permission — export then fails silently and the table
  # never appears in BigQuery.
  unique_writer_identity = true

  bigquery_options {
    use_partitioned_tables = true
  }
}

resource "google_bigquery_dataset_iam_member" "sink_writer" {
  dataset_id = google_bigquery_dataset.gateway_usage.dataset_id
  role       = "roles/bigquery.dataEditor"
  member     = google_logging_project_sink.chargeback_to_bq.writer_identity
}

# Flattens the sink table's jsonPayload.* into the column names that
# scripts/query_usage.py expects, so the same queries work against real traffic.
#
# The view is created eagerly but the sink table it reads only appears after the
# first chargeback log entry, so a query before any traffic returns "not found"
# rather than an empty result. Send one request through the gateway first.
resource "google_bigquery_table" "usage_events_view" {
  dataset_id          = google_bigquery_dataset.gateway_usage.dataset_id
  table_id            = "usage_events_view"
  deletion_protection = false

  view {
    use_legacy_sql = false
    query          = <<-EOF
      SELECT
        timestamp,
        jsonPayload.tenant_id                        AS tenant_id,
        jsonPayload.identity                         AS identity,
        jsonPayload.model                            AS model,
        jsonPayload.intent                           AS intent,
        CAST(jsonPayload.input_tokens  AS INT64)     AS input_tokens,
        CAST(jsonPayload.output_tokens AS INT64)     AS output_tokens,
        CAST(jsonPayload.total_tokens  AS INT64)     AS total_tokens,
        jsonPayload.request_id                       AS request_id,
        jsonPayload.env                              AS env,
        jsonPayload.cost_center                      AS cost_center,
        jsonPayload.team                             AS team
      FROM `${var.project_id}.${google_bigquery_dataset.gateway_usage.dataset_id}.ai_gateway_chargeback`
    EOF
  }

  depends_on = [google_logging_project_sink.chargeback_to_bq]
}

# ── Sync gateway-config.yaml → Firestore identity registry ───────────────────
# Fires automatically when gateway-config.yaml changes (tracked by file hash).
# Runs apply_config.py which upserts all callers defined in the YAML file.
# To apply without a full terraform apply: python scripts/apply_config.py --project PROJECT_ID
resource "null_resource" "sync_gateway_config" {
  triggers = {
    config_hash = fileexists("${path.root}/../gateway-config.yaml") ? filesha256("${path.root}/../gateway-config.yaml") : "none"
  }

  provisioner "local-exec" {
    command = "python ${path.root}/../scripts/apply_config.py --project ${var.project_id}"
  }

  depends_on = [module.firestore]
}

# ── Log-based metrics ──────────────────────────────────────────────────────────
resource "google_logging_metric" "request_count" {
  name   = "ai_gateway/request_count"
  filter = "logName=\"projects/${var.project_id}/logs/ai-gateway-chargeback\""

  metric_descriptor {
    metric_kind = "DELTA"
    value_type  = "INT64"
    labels {
      key         = "tenant_id"
      value_type  = "STRING"
      description = "Tenant identifier"
    }
    labels {
      key         = "model"
      value_type  = "STRING"
      description = "LLM model used"
    }
    labels {
      key         = "intent"
      value_type  = "STRING"
      description = "Classified intent"
    }
  }

  label_extractors = {
    tenant_id = "EXTRACT(jsonPayload.tenant_id)"
    model     = "EXTRACT(jsonPayload.model)"
    intent    = "EXTRACT(jsonPayload.intent)"
  }
}
