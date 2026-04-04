variable "project_id"              { type = string }
variable "region"                  { type = string }
variable "alb_type"                { type = string }
variable "vpc_id"                  { type = string }
variable "subnet_id"               { type = string }
variable "domain_name"             { type = string; default = "" }
variable "health_backend_run_url"  { type = string }
variable "iap_oauth_client_id"     { type = string; default = "" }
variable "iap_oauth_client_secret" { type = string; default = ""; sensitive = true }
variable "enable_cloud_armor"      { type = bool; default = false }

# ── Serverless NEG pointing at the health-check Cloud Run service ──────────────
resource "google_compute_region_network_endpoint_group" "health_neg" {
  count                 = var.alb_type == "internal" ? 1 : 0
  name                  = "isv-gateway-health-neg"
  network_endpoint_type = "SERVERLESS"
  region                = var.region

  cloud_run {
    service = split("/", var.health_backend_run_url)[length(split("/", var.health_backend_run_url)) - 1]
  }
}

resource "google_compute_global_network_endpoint_group" "health_neg_ext" {
  count                 = var.alb_type == "external" ? 1 : 0
  name                  = "isv-gateway-health-neg"
  network_endpoint_type = "SERVERLESS"

  cloud_run {
    service = split("/", var.health_backend_run_url)[length(split("/", var.health_backend_run_url)) - 1]
  }
}

# ── Backend service with IAP ────────────────────────────────────────────────────
resource "google_compute_backend_service" "health_backend" {
  count       = var.alb_type == "external" ? 1 : 0
  name        = "isv-gateway-health-backend"
  protocol    = "HTTPS"
  timeout_sec = 30

  backend {
    group = google_compute_global_network_endpoint_group.health_neg_ext[0].id
  }

  dynamic "iap" {
    for_each = var.iap_oauth_client_id != "" ? [1] : []
    content {
      oauth2_client_id     = var.iap_oauth_client_id
      oauth2_client_secret = var.iap_oauth_client_secret
    }
  }

  log_config {
    enable = true
  }
}

resource "google_compute_region_backend_service" "health_backend_internal" {
  count                 = var.alb_type == "internal" ? 1 : 0
  name                  = "isv-gateway-health-backend"
  region                = var.region
  protocol              = "HTTPS"
  load_balancing_scheme = "INTERNAL_MANAGED"
  timeout_sec           = 30

  backend {
    group = google_compute_region_network_endpoint_group.health_neg[0].id
  }

  dynamic "iap" {
    for_each = var.iap_oauth_client_id != "" ? [1] : []
    content {
      oauth2_client_id     = var.iap_oauth_client_id
      oauth2_client_secret = var.iap_oauth_client_secret
    }
  }
}

# ── External ALB ────────────────────────────────────────────────────────────────
resource "google_compute_url_map" "ext" {
  count           = var.alb_type == "external" ? 1 : 0
  name            = "isv-gateway-url-map"
  default_service = google_compute_backend_service.health_backend[0].id
}

resource "google_compute_managed_ssl_certificate" "ext" {
  count = (var.alb_type == "external" && var.domain_name != "") ? 1 : 0
  name  = "isv-gateway-ssl-cert"
  managed {
    domains = [var.domain_name]
  }
}

resource "google_compute_target_https_proxy" "ext" {
  count            = var.alb_type == "external" ? 1 : 0
  name             = "isv-gateway-https-proxy"
  url_map          = google_compute_url_map.ext[0].id
  ssl_certificates = var.domain_name != "" ? [google_compute_managed_ssl_certificate.ext[0].id] : []
}

resource "google_compute_global_forwarding_rule" "ext" {
  count                 = var.alb_type == "external" ? 1 : 0
  name                  = "isv-gateway-forwarding-rule"
  load_balancing_scheme = "EXTERNAL_MANAGED"
  port_range            = "443"
  target                = google_compute_target_https_proxy.ext[0].id
}

# ── Internal ALB ────────────────────────────────────────────────────────────────
resource "google_compute_region_url_map" "int" {
  count           = var.alb_type == "internal" ? 1 : 0
  name            = "isv-gateway-url-map"
  region          = var.region
  default_service = google_compute_region_backend_service.health_backend_internal[0].id
}

resource "google_compute_region_target_https_proxy" "int" {
  count   = var.alb_type == "internal" ? 1 : 0
  name    = "isv-gateway-https-proxy"
  region  = var.region
  url_map = google_compute_region_url_map.int[0].id
}

resource "google_compute_forwarding_rule" "int" {
  count                 = var.alb_type == "internal" ? 1 : 0
  name                  = "isv-gateway-forwarding-rule"
  region                = var.region
  load_balancing_scheme = "INTERNAL_MANAGED"
  port_range            = "443"
  target                = google_compute_region_target_https_proxy.int[0].id
  network               = var.vpc_id
  subnetwork            = var.subnet_id
}

# ── Outputs ─────────────────────────────────────────────────────────────────────
output "gateway_url" {
  value = var.alb_type == "external" ? (
    var.domain_name != "" ? "https://${var.domain_name}" :
    "https://${google_compute_global_forwarding_rule.ext[0].ip_address}"
  ) : "https://${google_compute_forwarding_rule.int[0].ip_address}"
}

output "backend_service_id" {
  value = var.alb_type == "external" ? google_compute_backend_service.health_backend[0].id : google_compute_region_backend_service.health_backend_internal[0].id
}
