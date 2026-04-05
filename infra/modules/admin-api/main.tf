variable "project_id"    { type = string }
variable "region"        { type = string }
variable "admin_api_key" {
  type      = string
  sensitive = true
}

# ── Service account for the Cloud Function ─────────────────────────────────────
resource "google_service_account" "admin_api" {
  account_id   = "ai-gateway-admin-api"
  display_name = "AI Gateway Admin API"
}

resource "google_project_iam_member" "admin_api_firestore" {
  project = var.project_id
  role    = "roles/datastore.user"
  member  = "serviceAccount:${google_service_account.admin_api.email}"
}

resource "google_project_iam_member" "admin_api_secret_accessor" {
  project = var.project_id
  role    = "roles/secretmanager.secretAccessor"
  member  = "serviceAccount:${google_service_account.admin_api.email}"
}

# ── Admin API key in Secret Manager ───────────────────────────────────────────
resource "google_secret_manager_secret" "admin_api_key" {
  secret_id = "ai-gateway-admin-api-key"
  replication {
    auto {}
  }
}

resource "google_secret_manager_secret_version" "admin_api_key" {
  secret      = google_secret_manager_secret.admin_api_key.id
  secret_data = var.admin_api_key
}

# ── GCS bucket for function source code ───────────────────────────────────────
resource "google_storage_bucket" "function_source" {
  name                        = "${var.project_id}-gateway-admin-api-src"
  location                    = var.region
  uniform_bucket_level_access = true
  force_destroy               = true
}

data "archive_file" "admin_api" {
  type        = "zip"
  source_dir  = "${path.root}/../admin-api"
  output_path = "${path.module}/admin-api-source.zip"
}

resource "google_storage_bucket_object" "admin_api" {
  name   = "admin-api-${data.archive_file.admin_api.output_md5}.zip"
  bucket = google_storage_bucket.function_source.name
  source = data.archive_file.admin_api.output_path
}

# ── Cloud Function 2nd gen ─────────────────────────────────────────────────────
resource "google_cloudfunctions2_function" "admin_api" {
  name     = "ai-gateway-admin-api"
  location = var.region

  build_config {
    runtime     = "python311"
    entry_point = "admin_api"
    source {
      storage_source {
        bucket = google_storage_bucket.function_source.name
        object = google_storage_bucket_object.admin_api.name
      }
    }
  }

  service_config {
    max_instance_count    = 5
    min_instance_count    = 0
    available_memory      = "256M"
    timeout_seconds       = 30
    service_account_email = google_service_account.admin_api.email

    environment_variables = {
      FIRESTORE_PROJECT = var.project_id
    }

    secret_environment_variables {
      key        = "ADMIN_API_KEY"
      project_id = var.project_id
      secret     = google_secret_manager_secret.admin_api_key.secret_id
      version    = "latest"
    }
  }

  depends_on = [
    google_secret_manager_secret_version.admin_api_key,
    google_storage_bucket_object.admin_api,
  ]
}

# Allow unauthenticated invocations — auth is enforced by the API key in the function
resource "google_cloudfunctions2_function_iam_member" "admin_api_invoker" {
  project        = var.project_id
  location       = var.region
  cloud_function = google_cloudfunctions2_function.admin_api.name
  role           = "roles/cloudfunctions.invoker"
  member         = "allUsers"
}

output "admin_api_url" {
  value       = google_cloudfunctions2_function.admin_api.service_config[0].uri
  description = "Admin API base URL — append /callers for the identity registry endpoints"
}
