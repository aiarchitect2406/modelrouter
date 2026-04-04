variable "project_id"              { type = string }
variable "region"                  { type = string }
variable "model_armor_template_id" { type = string }
variable "vpc_id"                  { type = string }
variable "subnet_id"               { type = string }

# Model Armor template with platform-recommended content filters
# NOTE: google_model_armor_template requires google-beta provider >= 6.x
# This module is a placeholder — set enable_model_armor=false in terraform.tfvars
# to skip this module entirely (count = 0 in main.tf).

output "template_name" {
  value = var.model_armor_template_id
}
