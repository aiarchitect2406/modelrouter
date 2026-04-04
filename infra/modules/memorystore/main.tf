variable "project_id"     { type = string }
variable "region"         { type = string }
variable "memory_size_gb" {
  type    = number
  default = 1
}
variable "vpc_id"         { type = string }
variable "subnet_id"      { type = string }

resource "google_redis_instance" "rate_limiter" {
  name           = "ai-gateway-redis"
  tier           = "STANDARD_HA"
  memory_size_gb = var.memory_size_gb
  region         = var.region
  location_id    = "${var.region}-a"

  authorized_network = var.vpc_id
  connect_mode       = "PRIVATE_SERVICE_ACCESS"

  redis_version     = "REDIS_7_0"
  display_name      = "AI Gateway Rate Limiter"
  reserved_ip_range = "10.9.0.0/29"
}

output "redis_host" { value = google_redis_instance.rate_limiter.host }
output "redis_port" { value = google_redis_instance.rate_limiter.port }
