output "gateway_url" {
  description = "URL of the Application Load Balancer (send AI requests here)"
  value       = module.load_balancer.gateway_url
}

output "service_ext_url" {
  description = "Cloud Run URL of the Service Extension callout"
  value       = module.service_ext_run.service_url
}

output "health_backend_url" {
  description = "Cloud Run URL of the health-check backend"
  value       = module.health_backend_run.service_url
}

output "artifact_registry_url" {
  description = "Artifact Registry URL for pushing Docker images"
  value       = module.artifact_registry.registry_url
}

output "firestore_database" {
  description = "Firestore database name for identity registry"
  value       = module.firestore.database_id
}

output "bigquery_table" {
  description = "BigQuery table for chargeback events"
  value       = "${var.project_id}.${google_bigquery_dataset.gateway_usage.dataset_id}.${google_bigquery_table.usage_events.table_id}"
}

output "seed_command_example" {
  description = "Example command to provision an identity in the registry"
  value       = "python scripts/seed_identities.py --project ${var.project_id} --identity alice@your-domain.com --tenant acme-corp --models 'gemini-2.5-pro,gemini-2.5-flash' --rpm 200 --labels '{\"env\":\"prod\",\"cost_center\":\"CC-001\"}'"
}
