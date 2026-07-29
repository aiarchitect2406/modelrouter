variable "project_id" { type = string }
variable "region" { type = string }
variable "vpc_id" { type = string }
variable "subnet_id" { type = string }
variable "service_ext_svc_name" {
  type    = string
  default = "ai-gateway-service-ext"
}
variable "iap_oauth_client_id" {
  type    = string
  default = ""
}
variable "iap_oauth_client_secret" {
  type      = string
  default   = ""
  sensitive = true
}
variable "alb_scheme" {
  type        = string
  default     = "internal"
  description = "internal = INTERNAL_MANAGED (VPC-only); external = EXTERNAL_MANAGED (public IP)."
}
variable "external_ip_address" {
  type        = string
  default     = ""
  description = "Reserved regional external IP (required when alb_scheme=external)."
}

locals {
  is_external = var.alb_scheme == "external"
  scheme      = local.is_external ? "EXTERNAL_MANAGED" : "INTERNAL_MANAGED"
}

# Serverless NEG pointing at the gateway Cloud Run service. The ALB forwards
# every request to it over plain HTTP; /health is served by the same service.
resource "google_compute_region_network_endpoint_group" "service_ext_neg" {
  name                  = "ai-gateway-service-ext-neg"
  network_endpoint_type = "SERVERLESS"
  region                = var.region
  cloud_run {
    service = var.service_ext_svc_name
  }
}

# Backend service for the ALB default route (/health and pass-through traffic)
resource "google_compute_region_backend_service" "service_ext_backend" {
  name                  = "ai-gateway-backend"
  region                = var.region
  protocol              = "HTTPS"
  load_balancing_scheme = local.scheme
  timeout_sec           = 30

  backend {
    group           = google_compute_region_network_endpoint_group.service_ext_neg.id
    balancing_mode  = "UTILIZATION"
    capacity_scaler = 1.0
  }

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

# URL map — all traffic goes to the service extension
resource "google_compute_region_url_map" "gateway" {
  name            = "ai-gateway-url-map"
  region          = var.region
  default_service = google_compute_region_backend_service.service_ext_backend.id
}

# HTTP proxy (no SSL cert needed; swap to HTTPS + Certificate Manager for production)
resource "google_compute_region_target_http_proxy" "gateway" {
  name    = "ai-gateway-http-proxy"
  region  = var.region
  url_map = google_compute_region_url_map.gateway.id
}

# Forwarding rule on port 80.
#
# Internal: bound to the VPC subnet, reachable only from inside the VPC (or peered
# networks via allow_global_access).
#
# External: bound to the reserved regional public IP. `network` is still required —
# a regional external IPv4 address lives outside any VPC, but the rule must name the
# VPC that holds the proxy-only subnet the Envoy proxies run in. `subnetwork` is only
# needed for IPv6, and allow_global_access is not valid on an EXTERNAL_MANAGED rule.
resource "google_compute_forwarding_rule" "gateway" {
  name                  = "ai-gateway-forwarding-rule"
  region                = var.region
  load_balancing_scheme = local.scheme
  port_range            = "80"
  target                = google_compute_region_target_http_proxy.gateway.id
  network               = var.vpc_id
  subnetwork            = local.is_external ? null : var.subnet_id
  allow_global_access   = local.is_external ? null : true
  ip_address            = local.is_external ? var.external_ip_address : null
  network_tier          = local.is_external ? "STANDARD" : null
}

output "gateway_url" { value = "http://${google_compute_forwarding_rule.gateway.ip_address}" }
output "backend_service_id" { value = google_compute_region_backend_service.service_ext_backend.id }
output "gateway_ip" { value = google_compute_forwarding_rule.gateway.ip_address }
output "forwarding_rule_id" { value = google_compute_forwarding_rule.gateway.id }
