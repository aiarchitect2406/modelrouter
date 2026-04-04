variable "project_id"              { type = string }
variable "region"                  { type = string }
variable "vpc_id"                  { type = string }
variable "subnet_id"               { type = string }
variable "service_ext_svc_name"    {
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

# Serverless NEG pointing at the service extension Cloud Run service.
# In grpc mode the ALB calls it via gRPC ext_proc (Traffic Extension).
# In http mode the ALB also serves /health directly from the same service.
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
  load_balancing_scheme = "INTERNAL_MANAGED"
  timeout_sec           = 30

  backend {
    group          = google_compute_region_network_endpoint_group.service_ext_neg.id
    balancing_mode = "UTILIZATION"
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

# HTTP proxy (internal testing — no SSL cert needed; swap to HTTPS for production)
resource "google_compute_region_target_http_proxy" "gateway" {
  name    = "ai-gateway-http-proxy"
  region  = var.region
  url_map = google_compute_region_url_map.gateway.id
}

# Forwarding rule on port 80
resource "google_compute_forwarding_rule" "gateway" {
  name                  = "ai-gateway-forwarding-rule"
  region                = var.region
  load_balancing_scheme = "INTERNAL_MANAGED"
  port_range            = "80"
  target                = google_compute_region_target_http_proxy.gateway.id
  network               = var.vpc_id
  subnetwork            = var.subnet_id
  allow_global_access   = true
}

output "gateway_url"        { value = "http://${google_compute_forwarding_rule.gateway.ip_address}" }
output "backend_service_id" { value = google_compute_region_backend_service.service_ext_backend.id }
output "gateway_ip"         { value = google_compute_forwarding_rule.gateway.ip_address }
output "forwarding_rule_id" { value = google_compute_forwarding_rule.gateway.id }
