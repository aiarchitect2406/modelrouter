variable "project_id"   { type = string }
variable "region"       { type = string }
variable "service_name" { type = string }
variable "image"        { type = string }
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

resource "google_cloud_run_v2_service" "service" {
  project  = var.project_id
  name     = var.service_name
  location = var.region
  ingress  = var.ingress == "all" ? "INGRESS_TRAFFIC_ALL" : (var.ingress == "internal" ? "INGRESS_TRAFFIC_INTERNAL_ONLY" : "INGRESS_TRAFFIC_INTERNAL_LOAD_BALANCER")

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

# Note: allUsers IAM binding might be blocked by org policy in some projects.
# When ingress is "all", we also add the allUsers binding to allow direct access.

resource "google_cloud_run_v2_service_iam_member" "public_access" {
  count    = var.ingress == "all" ? 1 : 0
  project  = var.project_id
  location = var.region
  name     = google_cloud_run_v2_service.service.name
  role     = "roles/run.invoker"
  member   = "allUsers"
}

output "service_url" { value = google_cloud_run_v2_service.service.uri }
