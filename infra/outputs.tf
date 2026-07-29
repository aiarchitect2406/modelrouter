output "gateway_url" {
  description = "URL of the Application Load Balancer (send AI requests here). Empty when create_alb=false — use your existing ALB URL."
  value       = var.create_alb ? module.load_balancer[0].gateway_url : "(using existing ALB — check your ALB configuration for the URL)"
}

output "gateway_ip" {
  description = "IP address of the ALB. Public when alb_scheme=external, private VPC IP when internal."
  value       = var.create_alb ? module.load_balancer[0].gateway_ip : "(using existing ALB)"
}

output "gateway_audience" {
  description = "Audience callers must mint their OIDC ID token against (gcloud auth print-identity-token --audiences=...). Empty when the gateway accepts any audience."
  value       = local.gateway_audience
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

output "chargeback_view" {
  description = "Flattened view over the log-sink table — the table scripts/query_usage.py queries by default"
  value       = "${var.project_id}.${google_bigquery_dataset.gateway_usage.dataset_id}.${google_bigquery_table.usage_events_view.table_id}"
}
