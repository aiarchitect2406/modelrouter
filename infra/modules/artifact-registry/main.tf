variable "project_id" { type = string }
variable "region"     { type = string }

resource "google_artifact_registry_repository" "gateway" {
  project       = var.project_id
  location      = var.region
  repository_id = "isv-gateway"
  format        = "DOCKER"
  description   = "ISV AI Gateway container images"
}

output "registry_url" {
  value = "${var.region}-docker.pkg.dev/${var.project_id}/isv-gateway"
}
