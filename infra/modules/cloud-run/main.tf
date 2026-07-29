variable "project_id" { type = string }
variable "region" { type = string }
variable "service_name" { type = string }
variable "image" { type = string }
variable "connector_id" {
  type    = string
  default = ""
}
variable "ingress" {
  type    = string
  default = "internal-and-cloud-load-balancing"
}
variable "env_vars" {
  type    = map(string)
  default = {}
}
variable "min_instances" {
  type    = number
  default = 1
}
variable "max_instances" {
  type    = number
  default = 100
}
variable "allow_unauthenticated" {
  type        = bool
  default     = false
  description = "Grant roles/run.invoker to allUsers. Blocked by the constraints/iam.allowedPolicyMemberDomains org policy in most enterprise orgs — prefer custom_audiences + invoker_members instead."
}
variable "custom_audiences" {
  type        = list(string)
  default     = []
  description = <<-EOT
    Extra audiences Cloud Run will accept in a caller's OIDC ID token, in addition
    to the default run.app URL.

    Set this to the ALB URL. A serverless NEG forwards the caller's request without
    minting its own Cloud Run credential, so Cloud Run validates the caller's own
    Authorization header — but that token is minted for the ALB URL, not the run.app
    URL, so it would otherwise fail the audience check. Registering the ALB URL as a
    custom audience makes one token satisfy both Cloud Run's invoker check and the
    gateway's application-level BEARER_AUDIENCE check.

    Cloud Run passes the Authorization header through to the container after
    validating it, so the gateway still sees the original token.
  EOT
}
variable "invoker_members" {
  type        = list(string)
  default     = []
  description = "IAM principals granted roles/run.invoker (e.g. \"serviceAccount:caller@project.iam.gserviceaccount.com\"). Use instead of allow_unauthenticated where allUsers is org-policy blocked."
}

resource "google_cloud_run_v2_service" "service" {
  project  = var.project_id
  name     = var.service_name
  location = var.region
  ingress  = var.ingress == "all" ? "INGRESS_TRAFFIC_ALL" : (var.ingress == "internal" ? "INGRESS_TRAFFIC_INTERNAL_ONLY" : "INGRESS_TRAFFIC_INTERNAL_LOAD_BALANCER")

  custom_audiences = var.custom_audiences

  template {
    scaling {
      min_instance_count = var.min_instances
      max_instance_count = var.max_instances
    }

    dynamic "vpc_access" {
      for_each = var.connector_id != "" ? [1] : []
      content {
        connector = var.connector_id
        egress    = "ALL_TRAFFIC"
      }
    }

    containers {
      image = var.image

      dynamic "env" {
        for_each = var.env_vars
        content {
          name  = env.key
          value = env.value
        }
      }

      resources {
        limits = {
          cpu    = "2"
          memory = "2Gi"
        }
      }

      startup_probe {
        tcp_socket { port = 8080 }
        initial_delay_seconds = 10
        period_seconds        = 5
        failure_threshold     = 6
      }
    }
  }
}

# Named caller principals. This is the access gate in front of the gateway's own
# OIDC verification — an unknown principal is rejected by Cloud Run before the
# request ever reaches the container.
resource "google_cloud_run_v2_service_iam_member" "invokers" {
  for_each = toset(var.invoker_members)
  project  = var.project_id
  location = var.region
  name     = google_cloud_run_v2_service.service.name
  role     = "roles/run.invoker"
  member   = each.value
}

# Opt-in public access. Most enterprise orgs set constraints/iam.allowedPolicyMemberDomains,
# which rejects allUsers — leave this false and populate invoker_members instead.
resource "google_cloud_run_v2_service_iam_member" "public_access" {
  count    = var.allow_unauthenticated ? 1 : 0
  project  = var.project_id
  location = var.region
  name     = google_cloud_run_v2_service.service.name
  role     = "roles/run.invoker"
  member   = "allUsers"
}

output "service_url" { value = google_cloud_run_v2_service.service.uri }
