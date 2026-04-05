# ── IAP (Identity-Aware Proxy) ─────────────────────────────────────────────────
# IAP authenticates all callers at the internal ALB before requests reach the
# gateway. Works for both human callers and machine-to-machine service accounts.
variable "iap_oauth_client_id" {
  type        = string
  default     = ""
  description = "OAuth2 client ID for IAP. Create at console.cloud.google.com/apis/credentials"
}

variable "iap_oauth_client_secret" {
  type        = string
  default     = ""
  sensitive   = true
  description = "OAuth2 client secret for IAP. Store in Secret Manager for production."
}

# ── Feature flags ──────────────────────────────────────────────────────────────
variable "enable_redis" {
  type        = bool
  default     = false
  description = "Use Memorystore Redis for rate limiting (vs Firestore default). Use for >10K RPM."
}

variable "enable_model_armor" {
  type        = bool
  default     = false
  description = "Enable Google Cloud Model Armor for prompt and response content sanitization"
}

variable "model_armor_template_id" {
  type        = string
  default     = ""
  description = "Model Armor template short name (required when enable_model_armor=true)"
}

variable "identity_auto_provision" {
  type        = bool
  default     = false
  description = "Auto-create default access records for any IAP-authenticated caller not yet in the registry. When false, callers must be explicitly provisioned via seed_identities.py."
}

# ── Networking ─────────────────────────────────────────────────────────────────
# create_alb=true (default): Terraform creates a new Internal ALB and Service Extension.
# create_alb=false: bring your own ALB — provide existing_backend_service_id and
# existing_forwarding_rule_id so the Service Extension can attach to it.
# NOTE: An ALB with a Traffic Extension is required for the Service Extension to intercept
# requests. If create_alb=false, your existing ALB must support Traffic Extensions.
variable "create_alb" {
  type        = bool
  default     = true
  description = "Create the Internal Application Load Balancer. Set false to reuse an existing ALB — provide existing_backend_service_id and existing_forwarding_rule_id."
}

variable "existing_backend_service_id" {
  type        = string
  default     = ""
  description = "Existing ALB backend service resource ID (required when create_alb=false)"
}

variable "existing_forwarding_rule_id" {
  type        = string
  default     = ""
  description = "Existing ALB forwarding rule resource ID (required when create_alb=false)"
}

variable "create_vpc" {
  type        = bool
  default     = true
  description = "Create a dedicated VPC. Set false and provide vpc_id/subnet_id to reuse existing."
}

variable "vpc_id" {
  type        = string
  default     = ""
  description = "Existing VPC self-link (used when create_vpc=false)"
}

variable "subnet_id" {
  type        = string
  default     = ""
  description = "Existing subnet self-link (used when create_vpc=false)"
}

variable "proxy_subnet_cidr" {
  type        = string
  default     = "10.100.0.0/24"
  description = "CIDR for the proxy-only subnet (required by internal Envoy-based ALB)"
}

variable "vpc_connector_cidr" {
  type        = string
  default     = "10.8.0.0/28"
  description = "CIDR for the Serverless VPC Connector (Cloud Run → Firestore/Redis)"
}

# ── GCP project ────────────────────────────────────────────────────────────────
variable "project_id" {
  type        = string
  description = "GCP project ID where the gateway is deployed"
}

variable "region" {
  type        = string
  default     = "us-central1"
  description = "GCP region for all resources"
}

# ── Container images ───────────────────────────────────────────────────────────
variable "service_ext_image" {
  type        = string
  description = "Docker image for the Service Extension Cloud Run service (serves both ext_proc gRPC and GET /health)"
}

# ── Gateway configuration ──────────────────────────────────────────────────────
variable "default_rate_limit_rpm" {
  type        = number
  default     = 20
  description = "Default RPM for auto-provisioned identities (overridden per identity in Firestore)"
}

variable "default_rate_limit_tpm" {
  type        = number
  default     = 100000
  description = "Default TPM for auto-provisioned identities"
}

variable "classifier_config_gcs_uri" {
  type        = string
  default     = ""
  description = "GCS URI of a custom classifier_config.yaml (e.g. gs://bucket/config.yaml). Empty = bundled default."
}

variable "redis_memory_size_gb" {
  type        = number
  default     = 1
  description = "Memorystore Redis instance size in GB (used when enable_redis=true)"
}

variable "extension_timeout_seconds" {
  type        = number
  default     = 15
  description = "Maximum time for the callout to complete (classification + LLM call)"
}

variable "skip_iap_verification" {
  type        = bool
  default     = false
  description = "Dev/test only: accept email directly in x-goog-iap-jwt-assertion header, skip JWT crypto. NEVER use in production."
}

variable "direct_http_mode" {
  type        = bool
  default     = false
  description = "Dev/test only: run service extension as plain HTTP server (GATEWAY_MODE=http) with public ingress, bypassing the ALB/ext_proc layer. NEVER use in production."
}
