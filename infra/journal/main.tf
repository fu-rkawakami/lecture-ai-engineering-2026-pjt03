terraform {
  required_version = ">= 1.11, < 2.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }
  backend "local" {}
}

variable "account_id" {
  type     = string
  nullable = false
  validation {
    condition     = can(regex("^[0-9]{12}$", var.account_id))
    error_message = "Supply the verified course account."
  }
}

variable "owner_email" {
  description = "One confirmed address. Applying sends an invitation. Keep state out of Git and sync."
  type        = string
  sensitive   = true
  nullable    = false
  validation {
    condition     = can(regex("^[^@,;[:space:]]+@[^@,;[:space:]]+[.][^@,;[:space:]]+$", var.owner_email))
    error_message = "One address is required."
  }
}

variable "owner_enabled" {
  type        = bool
  description = "Disable API access even for an already issued JWT."
  default     = true
  nullable    = false
}

locals {
  region = "us-east-1"
  name   = "pjt03-course-journal"
  url    = aws_apigatewayv2_api.preview.api_endpoint
  issuer = "https://cognito-idp.${local.region}.amazonaws.com/${aws_cognito_user_pool.preview.id}"
  login  = "https://${aws_cognito_user_pool_domain.login.domain}.auth.${local.region}.amazoncognito.com"
}

provider "aws" {
  region              = local.region
  allowed_account_ids = [var.account_id]
}

output "preview_url" {
  value = "${local.url}/"
}
variable "zip_path" { type = string }
variable "enabled" {
  type    = bool
  default = false
}
resource "aws_dynamodb_table" "sandbox" {
  name         = local.name
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "pk"
  range_key    = "sk"
  attribute {
    name = "pk"
    type = "S"
  }
  attribute {
    name = "sk"
    type = "S"
  }
  ttl {
    attribute_name = "expires_at"
    enabled        = true
  }
}
