variable "project_id"                { type = string }
variable "region"                    { type = string }
variable "callout_service_url"       { type = string }
variable "extension_timeout_seconds" {
  type    = number
  default = 15
}
variable "backend_service_id"        { type = string }
variable "forwarding_rule_id" {
  type    = string
  default = ""
}
variable "callout_svc_name" {
  type    = string
  default = "ai-gateway-service-ext"
  description = "Cloud Run service name for the callout (not the URL)"
}

# Serverless NEG pointing at the Service Extension Cloud Run service
resource "google_compute_region_network_endpoint_group" "callout_neg" {
  name                  = "ai-gateway-callout-neg"
  network_endpoint_type = "SERVERLESS"
  region                = var.region

  cloud_run {
    service = var.callout_svc_name
  }
}

# Regional backend service for the callout (HTTP2 = gRPC/H2)
resource "google_compute_region_backend_service" "callout" {
  name                  = "ai-gateway-callout-backend"
  region                = var.region
  protocol              = "HTTP2"
  load_balancing_scheme = "INTERNAL_MANAGED"
  # timeout_sec not supported for serverless NEG backends

  backend {
    group          = google_compute_region_network_endpoint_group.callout_neg.id
    balancing_mode = "UTILIZATION"
  }
}

# LB Traffic Extension — intercepts all requests on the internal ALB
# and routes them to the callout (gRPC ext_proc protocol).
# fail_open=true: if the callout is unavailable, requests pass through
# to the ALB default backend rather than failing, preserving availability.
resource "google_network_services_lb_traffic_extension" "gateway" {
  provider              = google-beta
  project               = var.project_id
  name                  = "ai-gateway-ext"
  location              = var.region
  description           = "AI Gateway — IAP auth, semantic routing, LLM call"
  load_balancing_scheme = "INTERNAL_MANAGED"

  forwarding_rules = [var.forwarding_rule_id]

  extension_chains {
    name = "auth-and-routing"

    match_condition {
      cel_expression = "true"  # intercept all requests
    }

    extensions {
      name      = "callout"
      authority = replace(var.callout_service_url, "https://", "")
      service   = google_compute_region_backend_service.callout.id
      timeout   = "10s"
      fail_open = true
      supported_events = ["REQUEST_HEADERS", "REQUEST_BODY"]
    }
  }
}
