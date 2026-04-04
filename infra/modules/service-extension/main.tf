variable "project_id"                { type = string }
variable "region"                    { type = string }
variable "alb_type"                  { type = string }
variable "callout_service_url"       { type = string }
variable "extension_timeout_seconds" { type = number; default = 15 }
variable "backend_service_id"        { type = string }

# Serverless NEG pointing at the Service Extension Cloud Run service
resource "google_compute_region_network_endpoint_group" "callout_neg" {
  count                 = var.alb_type == "internal" ? 1 : 0
  name                  = "isv-gateway-callout-neg"
  network_endpoint_type = "SERVERLESS"
  region                = var.region

  cloud_run {
    service = split("/", var.callout_service_url)[length(split("/", var.callout_service_url)) - 1]
  }
}

resource "google_compute_global_network_endpoint_group" "callout_neg_ext" {
  count                 = var.alb_type == "external" ? 1 : 0
  name                  = "isv-gateway-callout-neg"
  network_endpoint_type = "SERVERLESS"

  cloud_run {
    service = split("/", var.callout_service_url)[length(split("/", var.callout_service_url)) - 1]
  }
}

# Backend service for the callout (used by the Traffic Extension)
resource "google_compute_backend_service" "callout" {
  count       = var.alb_type == "external" ? 1 : 0
  name        = "isv-gateway-callout-backend"
  protocol    = "H2"
  timeout_sec = var.extension_timeout_seconds + 5

  backend {
    group = google_compute_global_network_endpoint_group.callout_neg_ext[0].id
  }
}

resource "google_compute_region_backend_service" "callout_internal" {
  count                 = var.alb_type == "internal" ? 1 : 0
  name                  = "isv-gateway-callout-backend"
  region                = var.region
  protocol              = "H2"
  load_balancing_scheme = "INTERNAL_MANAGED"
  timeout_sec           = var.extension_timeout_seconds + 5

  backend {
    group = google_compute_region_network_endpoint_group.callout_neg[0].id
  }
}

# LB Traffic Extension — intercepts all requests and routes to the callout
resource "google_network_services_lb_traffic_extension" "gateway" {
  provider              = google-beta
  project               = var.project_id
  name                  = "isv-gateway-ext"
  location              = var.alb_type == "internal" ? var.region : "global"
  description           = "ISV AI Gateway — IAP auth + semantic routing + LLM"
  load_balancing_scheme = var.alb_type == "internal" ? "INTERNAL_MANAGED" : "EXTERNAL_MANAGED"
  forwarding_rules      = []  # attached to the backend service below

  extension_chains {
    name = "iap-auth-and-routing"

    match_condition {
      cel_expression = "true"  # intercept all requests
    }

    extensions {
      name      = "callout"
      authority = replace(var.callout_service_url, "https://", "")
      service   = var.alb_type == "external" ? google_compute_backend_service.callout[0].id : google_compute_region_backend_service.callout_internal[0].id
      timeout   = "${var.extension_timeout_seconds}s"
      fail_open = true  # if callout is down, requests pass through (no outage)
      supported_events = ["REQUEST_HEADERS", "REQUEST_BODY"]
    }
  }
}
