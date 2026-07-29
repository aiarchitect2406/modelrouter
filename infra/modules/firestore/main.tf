variable "project_id" { type = string }
variable "region" { type = string }

resource "google_firestore_database" "default" {
  project     = var.project_id
  name        = "(default)"
  location_id = var.region
  type        = "FIRESTORE_NATIVE"

  lifecycle {
    # Ignore location_id changes — Firestore DB location cannot be changed after creation.
    # If the existing DB is in a different region, Terraform will not try to recreate it.
    ignore_changes = [location_id]
  }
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

# Vector index for semantic cache — enables Firestore vector search on cached embeddings.
# text-embedding-004 produces 768-dimensional vectors.
# A vector index needs at least two field entries: the __name__ ordering field
# followed by the vector field (the vector field must come last).
resource "google_firestore_index" "semantic_cache_vector" {
  project    = var.project_id
  database   = google_firestore_database.default.name
  collection = "semantic_cache"

  fields {
    field_path = "__name__"
    order      = "ASCENDING"
  }
  fields {
    field_path = "embedding"
    vector_config {
      dimension = 768
      flat {}
    }
  }
}

output "database_id" { value = google_firestore_database.default.name }
