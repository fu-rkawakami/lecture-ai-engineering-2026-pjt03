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

variable "zip_path" {
  type     = string
  nullable = false
}

variable "enabled" {
  description = "Explicit opt-in for scheduled jobs and their time-limited secret read permissions."
  type        = bool
  default     = false
  nullable    = false
}

variable "until" {
  description = "Exclusive stop time in RFC 3339 UTC. No later than the course deadline."
  type        = string
  nullable    = false
  validation {
    condition     = try(endswith(var.until, "Z") && timecmp(var.until, "2027-03-01T03:00:00Z") <= 0, false)
    error_message = "Set an explicit UTC end date no later than 2027-03-01T03:00:00Z."
  }
}

variable "owner_sub" {
  description = "Cognito sub of the sole operator in this new pool. Empty disables operator access."
  type        = string
  nullable    = false
  default     = ""
  validation {
    condition     = var.owner_sub == "" || can(regex("^[a-f0-9]{8}-([a-f0-9]{4}-){3}[a-f0-9]{12}$", var.owner_sub))
    error_message = "Use a Cognito sub from the operations user pool."
  }
}

variable "openai_secret_arn" {
  description = "Full ARN of the existing editorial OpenAI secret. Do not provide the API key."
  type        = string
  nullable    = false
  default     = ""
  validation {
    condition     = var.openai_secret_arn == "" || can(regex("^arn:aws:secretsmanager:us-east-1:${var.account_id}:secret:pjt03-course-editorial/openai-api-key-[A-Za-z0-9]{6}$", var.openai_secret_arn))
    error_message = "Only the same-account OpenAI secret ARN is accepted."
  }
}

variable "gemini_secret_arn" {
  description = "Full ARN of the existing editorial Gemini secret. Do not provide the API key."
  type        = string
  nullable    = false
  default     = ""
  validation {
    condition     = var.gemini_secret_arn == "" || can(regex("^arn:aws:secretsmanager:us-east-1:${var.account_id}:secret:pjt03-course-editorial/gemini-api-key-[A-Za-z0-9]{6}$", var.gemini_secret_arn))
    error_message = "Only the same-account Gemini secret ARN is accepted."
  }
}

locals {
  name   = "pjt03-course-operations"
  region = "us-east-1"
  roles  = toset(["admin", "web", "job"])
  url    = aws_apigatewayv2_api.operations.api_endpoint
  issuer = "https://cognito-idp.${local.region}.amazonaws.com/${aws_cognito_user_pool.operations.id}"
  login  = "https://${aws_cognito_user_pool_domain.login.domain}.auth.${local.region}.amazoncognito.com"
}

provider "aws" {
  region              = local.region
  allowed_account_ids = [var.account_id]
}

resource "aws_dynamodb_table" "operations" {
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
  lifecycle {
    precondition {
      condition = !var.enabled || (
        var.owner_sub != "" && var.openai_secret_arn != "" && var.gemini_secret_arn != "" &&
        timecmp(var.until, plantimestamp()) > 0
      )
      error_message = "Enable only after operator, secrets and an unexpired deadline have been verified."
    }
  }
}

output "url" { value = "${local.url}/" }
output "user_pool_id" { value = aws_cognito_user_pool.operations.id }
