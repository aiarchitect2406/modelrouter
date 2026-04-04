variable "project_id" { type = string }
variable "region"     { type = string }

resource "google_firestore_database" "default" {
  project     = var.project_id
  name        = "(default)"
  location_id = var.region
  type        = "FIRESTORE_NATIVE"
}

# Index for identity lookups in the identities collection
resource "google_firestore_index" "identity_lookup" {
  project    = var.project_id
  database   = google_firestore_database.default.name
  collection = "identities"

  fields {
    field_path = "enabled"
    order      = "ASCENDING"
  }
  fields {
    field_path = "tenant_id"
    order      = "ASCENDING"
  }
}

# Index for rate counter queries
resource "google_firestore_index" "rate_counters" {
  project    = var.project_id
  database   = google_firestore_database.default.name
  collection = "rate_counters"

  fields {
    field_path = "window_start"
    order      = "DESCENDING"
  }
  fields {
    field_path = "count"
    order      = "ASCENDING"
  }
}

output "database_id" { value = google_firestore_database.default.name }
