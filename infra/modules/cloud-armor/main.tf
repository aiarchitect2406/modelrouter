variable "project_id"         { type = string }
variable "backend_service_id" { type = string }

resource "google_compute_security_policy" "waf" {
  name        = "isv-gateway-waf"
  description = "Cloud Armor WAF policy for ISV AI Gateway (external ALB)"

  # Block known malicious IPs (Google Threat Intelligence)
  rule {
    action   = "deny(403)"
    priority = 1000
    match {
      expr {
        expression = "evaluateThreatIntelligence('iplist-known-malicious-ips')"
      }
    }
    description = "Block known malicious IPs"
  }

  # Rate limiting rule: 100 req/min per IP
  rule {
    action   = "throttle"
    priority = 2000
    match {
      versioned_expr = "SRC_IPS_V1"
      config {
        src_ip_ranges = ["*"]
      }
    }
    rate_limit_options {
      conform_action = "allow"
      exceed_action  = "deny(429)"
      rate_limit_threshold {
        count        = 100
        interval_sec = 60
      }
    }
    description = "Rate limit: 100 requests per minute per IP"
  }

  # OWASP top-10 pre-configured rules
  rule {
    action   = "deny(403)"
    priority = 3000
    match {
      expr {
        expression = "evaluatePreconfiguredExpr('xss-stable')"
      }
    }
    description = "Block XSS attacks"
  }

  rule {
    action   = "deny(403)"
    priority = 3001
    match {
      expr {
        expression = "evaluatePreconfiguredExpr('sqli-stable')"
      }
    }
    description = "Block SQL injection"
  }

  # Default: allow
  rule {
    action   = "allow"
    priority = 2147483647
    match {
      versioned_expr = "SRC_IPS_V1"
      config {
        src_ip_ranges = ["*"]
      }
    }
    description = "Default allow"
  }
}

resource "google_compute_backend_service_iam_policy" "armor_attachment" {
  # Attach the security policy to the backend service
  # Note: done via backend service security_policy attribute in load-balancer module
  # This resource is a placeholder for additional IAM if needed
}
