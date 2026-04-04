variable "project_id"              { type = string }
variable "region"                  { type = string }
variable "model_armor_template_id" { type = string }
variable "vpc_id"                  { type = string }
variable "subnet_id"               { type = string }

# Model Armor template with platform-recommended content filters
resource "google_model_armor_template" "gateway" {
  provider    = google-beta
  project     = var.project_id
  location    = var.region
  template_id = var.model_armor_template_id

  filter_config {
    # Responsible AI filters
    rai_settings {
      rai_filters {
        filter_type      = "DANGEROUS_CONTENT"
        confidence_level = "HIGH_AND_ABOVE"
      }
      rai_filters {
        filter_type      = "HATE_SPEECH"
        confidence_level = "HIGH_AND_ABOVE"
      }
      rai_filters {
        filter_type      = "HARASSMENT"
        confidence_level = "MEDIUM_AND_ABOVE"
      }
      rai_filters {
        filter_type      = "SEXUALLY_EXPLICIT"
        confidence_level = "HIGH_AND_ABOVE"
      }
    }

    # Sensitive data protection (PII detection)
    sdp_settings {
      basic_config {
        filter_enforcement = "ENABLED"
      }
    }

    # Prompt injection / jailbreak detection
    pi_and_jailbreak_filter_settings {
      filter_enforcement = "ENABLED"
    }

    # Malicious URI detection
    malicious_uri_filter_settings {
      filter_enforcement = "ENABLED"
    }
  }
}

# Private Service Connect endpoint: Cloud Run reaches Model Armor over VPC
# (no public internet egress required)
resource "google_compute_address" "model_armor_psc" {
  name         = "model-armor-psc-ip"
  region       = var.region
  subnetwork   = var.subnet_id
  address_type = "INTERNAL"
}

resource "google_compute_forwarding_rule" "model_armor_psc" {
  name                  = "model-armor-psc"
  region                = var.region
  target                = "modelarmor.${var.region}.rep.googleapis.com"
  load_balancing_scheme = ""
  ip_address            = google_compute_address.model_armor_psc.self_link
  network               = var.vpc_id
}

output "template_name" {
  value = google_model_armor_template.gateway.name
}
