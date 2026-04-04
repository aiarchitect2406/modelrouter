output "gateway_url" {
  description = "URL of the Application Load Balancer (send AI requests here)"
  value       = module.load_balancer.gateway_url
}

output "service_ext_url" {
  description = "Cloud Run URL of the Service Extension callout"
  value       = module.service_ext_run.service_url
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

output "admin_api_url" {
  description = "Admin API URL — use to manage callers (onboard, configure, disable, delete)"
  value       = module.admin_api.admin_api_url
}

output "admin_api_key" {
  description = "Admin API key — pass as x-admin-api-key header. To retrieve: terraform output -raw admin_api_key"
  value       = random_password.admin_api_key.result
  sensitive   = true
}
