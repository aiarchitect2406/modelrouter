# ── ALB type ──────────────────────────────────────────────────────────────────
variable "alb_type" {
  type        = string
  default     = "external"
  description = "\"external\" (internet-facing, IAP-protected) or \"internal\" (same-VPC only)"
  validation {
    condition     = contains(["internal", "external"], var.alb_type)
    error_message = "alb_type must be \"internal\" or \"external\""
  }
}

# ── IAP (Identity-Aware Proxy) ─────────────────────────────────────────────────
variable "iap_oauth_client_id" {
  type        = string
  default     = ""
  description = "OAuth2 client ID for IAP. Create at console.cloud.google.com/apis/credentials"
}

variable "iap_oauth_client_secret" {
  type        = string
  default     = ""
  sensitive   = true
  description = "OAuth2 client secret for IAP. Recommend storing in Secret Manager."
}

# ── Feature flags ──────────────────────────────────────────────────────────────
variable "enable_cloud_armor" {
  type        = bool
  default     = false
  description = "Attach Cloud Armor WAF policy (only applies when alb_type=external)"
}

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

# ── Networking ─────────────────────────────────────────────────────────────────
variable "create_vpc" {
  type        = bool
  default     = true
  description = "Create a dedicated VPC. Set false and provide vpc_id/subnet_id to bring your own."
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
  description = "CIDR for the proxy-only subnet (required for internal Envoy-based ALB)"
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

variable "domain_name" {
  type        = string
  default     = ""
  description = "Custom domain for managed SSL certificate (external ALB only)"
}

# ── Container images ───────────────────────────────────────────────────────────
variable "service_ext_image" {
  type        = string
  description = "Docker image for the Service Extension Cloud Run service"
}

variable "health_backend_image" {
  type        = string
  description = "Docker image for the health-check backend Cloud Run service"
}

# ── Gateway configuration ──────────────────────────────────────────────────────
variable "default_rate_limit_rpm" {
  type        = number
  default     = 100
  description = "Default requests-per-minute limit (overridden per identity in Firestore)"
}

variable "classifier_config_gcs_uri" {
  type        = string
  default     = ""
  description = "GCS URI of custom classifier_config.yaml (e.g. gs://bucket/config.yaml). Empty = bundled default."
}

variable "redis_memory_size_gb" {
  type        = number
  default     = 1
  description = "Memorystore Redis instance size in GB (used when enable_redis=true)"
}

variable "extension_timeout_seconds" {
  type        = number
  default     = 15
  description = "Maximum time allowed for the callout to complete (classification + LLM call)"
}
