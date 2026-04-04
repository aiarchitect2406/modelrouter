variable "project_id"         { type = string }
variable "region"             { type = string }
variable "proxy_subnet_cidr" {
  type    = string
  default = "10.100.0.0/24"
}
variable "vpc_connector_cidr" {
  type    = string
  default = "10.8.0.0/28"
}

resource "google_compute_network" "vpc" {
  name                    = "ai-gateway-vpc"
  auto_create_subnetworks = false
}

resource "google_compute_subnetwork" "primary" {
  name                     = "ai-gateway-subnet"
  region                   = var.region
  network                  = google_compute_network.vpc.self_link
  ip_cidr_range            = "10.0.0.0/20"
  private_ip_google_access = true
}

# Proxy-only subnet: required for internal Envoy-based ALB
resource "google_compute_subnetwork" "proxy_only" {
  name          = "ai-gateway-proxy-subnet"
  region        = var.region
  network       = google_compute_network.vpc.self_link
  ip_cidr_range = var.proxy_subnet_cidr
  purpose       = "REGIONAL_MANAGED_PROXY"
  role          = "ACTIVE"
}

# Serverless VPC Connector: allows Cloud Run to reach Firestore / Redis over VPC
resource "google_vpc_access_connector" "connector" {
  name          = "ai-gateway-connector"
  region        = var.region
  network       = google_compute_network.vpc.self_link
  ip_cidr_range = var.vpc_connector_cidr
  min_instances = 2
  max_instances = 10

  lifecycle {
    ignore_changes = [min_throughput, max_throughput, network]
  }
}

# Allow ALB health check probes from Google front-ends
resource "google_compute_firewall" "allow_health_checks" {
  name    = "ai-gateway-allow-health-checks"
  network = google_compute_network.vpc.self_link

  allow {
    protocol = "tcp"
    ports    = ["8080"]
  }

  source_ranges = ["35.191.0.0/16", "130.211.0.0/22"]
  target_tags   = ["ai-gateway"]
}

# Allow internal VPC traffic (Cloud Run ↔ Firestore/Redis)
resource "google_compute_firewall" "allow_internal" {
  name    = "ai-gateway-allow-internal"
  network = google_compute_network.vpc.self_link

  allow {
    protocol = "tcp"
  }

  source_ranges = ["10.0.0.0/8"]
}

output "vpc_id"       { value = google_compute_network.vpc.self_link }
output "subnet_id"    { value = google_compute_subnetwork.primary.self_link }
output "connector_id" { value = google_vpc_access_connector.connector.id }
