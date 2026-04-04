# Internal Application Load Balancer with IAP
#
# Traffic flows from upstream AI apps and agentic workflows inside the VPC
# (or via VPN/Interconnect from connected networks) to this internal ALB.
# IAP authenticates every caller before the request reaches the gateway callout.
#
# The health-backend Cloud Run service is the ALB's configured backend.
# In practice, the Service Extension returns ImmediateResponse for all real
# traffic — the health-backend only serves ALB health probes.

variable "project_id"              { type = string }
variable "region"                  { type = string }
variable "vpc_id"                  { type = string }
variable "subnet_id"               { type = string }
variable "health_backend_run_url"  { type = string }
variable "iap_oauth_client_id"     { type = string; default = "" }
variable "iap_oauth_client_secret" { type = string; default = ""; sensitive = true }

# ── Serverless NEG → health-check Cloud Run service ───────────────────────────
resource "google_compute_region_network_endpoint_group" "health_neg" {
  name                  = "ai-gateway-health-neg"
  network_endpoint_type = "SERVERLESS"
  region                = var.region

  cloud_run {
    service = split("/", var.health_backend_run_url)[length(split("/", var.health_backend_run_url)) - 1]
  }
}

# ── Internal regional backend service with IAP ─────────────────────────────────
resource "google_compute_region_backend_service" "health_backend" {
  name                  = "ai-gateway-health-backend"
  region                = var.region
  protocol              = "HTTPS"
  load_balancing_scheme = "INTERNAL_MANAGED"
  timeout_sec           = 30

  backend {
    group = google_compute_region_network_endpoint_group.health_neg.id
  }

  # IAP: authenticate callers at the ALB before requests reach the callout.
  # Works for both interactive users (Okta/Entra ID) and service accounts (M2M).
  dynamic "iap" {
    for_each = var.iap_oauth_client_id != "" ? [1] : []
    content {
      oauth2_client_id     = var.iap_oauth_client_id
      oauth2_client_secret = var.iap_oauth_client_secret
    }
  }

  log_config {
    enable      = true
    sample_rate = 1.0
  }
}

# ── Internal ALB: URL map → backend ────────────────────────────────────────────
resource "google_compute_region_url_map" "gateway" {
  name            = "ai-gateway-url-map"
  region          = var.region
  default_service = google_compute_region_backend_service.health_backend.id
}

# ── HTTPS proxy (self-managed cert or Google-managed) ─────────────────────────
resource "google_compute_region_target_https_proxy" "gateway" {
  name    = "ai-gateway-https-proxy"
  region  = var.region
  url_map = google_compute_region_url_map.gateway.id
}

# ── Internal forwarding rule: the entry point for upstream callers ─────────────
resource "google_compute_forwarding_rule" "gateway" {
  name                  = "ai-gateway-forwarding-rule"
  region                = var.region
  load_balancing_scheme = "INTERNAL_MANAGED"
  port_range            = "443"
  target                = google_compute_region_target_https_proxy.gateway.id
  network               = var.vpc_id
  subnetwork            = var.subnet_id

  # Allow global access so upstream apps in other regions can reach this ALB
  allow_global_access = true
}

output "gateway_url"        { value = "https://${google_compute_forwarding_rule.gateway.ip_address}" }
output "backend_service_id" { value = google_compute_region_backend_service.health_backend.id }
output "gateway_ip"         { value = google_compute_forwarding_rule.gateway.ip_address }
