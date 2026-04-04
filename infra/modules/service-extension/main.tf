variable "project_id"                { type = string }
variable "region"                    { type = string }
variable "callout_service_url"       { type = string }
variable "extension_timeout_seconds" { type = number; default = 15 }
variable "backend_service_id"        { type = string }

# Serverless NEG pointing at the Service Extension Cloud Run service
resource "google_compute_region_network_endpoint_group" "callout_neg" {
  name                  = "ai-gateway-callout-neg"
  network_endpoint_type = "SERVERLESS"
  region                = var.region

  cloud_run {
    service = split("/", var.callout_service_url)[length(split("/", var.callout_service_url)) - 1]
  }
}

# Regional backend service for the callout (H2 = gRPC/HTTP2)
resource "google_compute_region_backend_service" "callout" {
  name                  = "ai-gateway-callout-backend"
  region                = var.region
  protocol              = "H2"
  load_balancing_scheme = "INTERNAL_MANAGED"
  timeout_sec           = var.extension_timeout_seconds + 5

  backend {
    group = google_compute_region_network_endpoint_group.callout_neg.id
  }
}

# LB Traffic Extension — intercepts all requests on the internal ALB
# and routes them to the callout (gRPC ext_proc protocol).
# fail_open=true: if the callout is unavailable, requests pass through
# to the health-backend rather than failing, preserving availability.
resource "google_network_services_lb_traffic_extension" "gateway" {
  provider              = google-beta
  project               = var.project_id
  name                  = "ai-gateway-ext"
  location              = var.region
  description           = "AI Gateway — IAP auth, semantic routing, LLM call"
  load_balancing_scheme = "INTERNAL_MANAGED"

  extension_chains {
    name = "auth-and-routing"

    match_condition {
      cel_expression = "true"  # intercept all requests
    }

    extensions {
      name      = "callout"
      authority = replace(var.callout_service_url, "https://", "")
      service   = google_compute_region_backend_service.callout.id
      timeout   = "${var.extension_timeout_seconds}s"
      fail_open = true
      supported_events = ["REQUEST_HEADERS", "REQUEST_BODY"]
    }
  }
}
