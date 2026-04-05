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
      version = "~> 2.0"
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

  env_vars = merge(
    {
      VERTEX_PROJECT              = var.project_id
      GATEWAY_MODE                = var.direct_http_mode ? "http" : "grpc"
      VERTEX_REGION               = var.region
      RATE_LIMITER_BACKEND        = var.enable_redis ? "redis" : "firestore"
      DEFAULT_RPM                 = tostring(var.default_rate_limit_rpm)
      DEFAULT_TPM                 = tostring(var.default_rate_limit_tpm)
      CLASSIFIER_CONFIG_GCS_URI   = var.classifier_config_gcs_uri
      FIRESTORE_DATABASE          = "(default)"
      ENABLE_MODEL_ARMOR          = tostring(var.enable_model_armor)
      MODEL_ARMOR_TEMPLATE_ID     = var.model_armor_template_id
      IDENTITY_AUTO_PROVISION     = tostring(var.identity_auto_provision)
      SKIP_IAP_VERIFICATION       = tostring(var.skip_iap_verification)
    },
    var.enable_redis ? {
      REDIS_HOST = module.memorystore[0].redis_host
      REDIS_PORT = tostring(module.memorystore[0].redis_port)
    } : {}
  )

  depends_on = [google_project_service.apis, module.firestore]
}

# ── Internal Application Load Balancer with IAP ────────────────────────────────
# Optional: set create_alb=false to attach the Service Extension to an existing
# ALB you manage outside this Terraform. Provide existing_backend_service_id and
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

  depends_on = [module.service_ext_run, module.vpc]
}

locals {
  # Route to either the Terraform-managed ALB or a bring-your-own one.
  backend_service_id = var.create_alb ? module.load_balancer[0].backend_service_id : var.existing_backend_service_id
  forwarding_rule_id = var.create_alb ? module.load_balancer[0].forwarding_rule_id : var.existing_forwarding_rule_id
}

# ── Service Extension (Traffic Extension on internal ALB) ──────────────────────
module "service_extension" {
  source = "./modules/service-extension"

  project_id                = var.project_id
  region                    = var.region
  callout_service_url       = module.service_ext_run.service_url
  callout_svc_name          = "ai-gateway-service-ext"
  extension_timeout_seconds = var.extension_timeout_seconds
  backend_service_id        = local.backend_service_id
  forwarding_rule_id        = local.forwarding_rule_id

  depends_on = [module.load_balancer, module.service_ext_run]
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

  bigquery_options {
    use_partitioned_tables = true
  }
}

# ── Admin API (Cloud Function 2nd gen) ────────────────────────────────────────
# Generates a random API key once and stores it in Secret Manager.
# The function handles all CRUD for the Firestore identity registry.
resource "random_password" "admin_api_key" {
  length  = 40
  special = false
}

module "admin_api" {
  source        = "./modules/admin-api"
  project_id    = var.project_id
  region        = var.region
  admin_api_key = random_password.admin_api_key.result

  depends_on = [google_project_service.apis, module.firestore]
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
      key        = "model"
      value_type = "STRING"
      description = "LLM model used"
    }
    labels {
      key        = "intent"
      value_type = "STRING"
      description = "Classified intent"
    }
  }

  label_extractors = {
    tenant_id = "EXTRACT(jsonPayload.tenant_id)"
    model     = "EXTRACT(jsonPayload.model)"
    intent    = "EXTRACT(jsonPayload.intent)"
  }
}
