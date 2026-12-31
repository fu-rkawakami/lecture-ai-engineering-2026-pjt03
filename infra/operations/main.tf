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

variable "owner_zip_path" {
  description = "Optional web/admin bundle. Never replaces the scheduled worker."
  type        = string
  default     = null
}

variable "enabled" {
  description = "Explicit opt-in for scheduled jobs and their time-limited secret read permissions."
  type        = bool
  default     = false
  nullable    = false
}

variable "early" {
  description = "Legacy deadline clamp to Dec 27 JST. The grant follows the effective deadline."
  type        = bool
  default     = false
  nullable    = false
}

variable "keep_early" {
  description = "Deprecated no-op. All delivery grants use the existing table."
  type        = bool
  default     = false
  nullable    = false
}

variable "until" {
  description = "Exclusive stop time in RFC 3339 UTC. No later than the course deadline."
  type        = string
  nullable    = false
  validation {
    condition     = try(endswith(var.until, "Z") && timecmp(var.until, local.course_deadline) <= 0, false)
    error_message = "Set an explicit UTC end date no later than ${local.course_deadline}."
  }
}

variable "cleanup_start" {
  description = "Optional one-hour cleanup window after stop, only with all schedules disabled."
  type        = string
  default     = ""
  nullable    = false
  validation {
    condition = var.cleanup_start == "" || try(
      !var.enabled && endswith(var.cleanup_start, "Z") && timecmp(var.cleanup_start, local.stop) >= 0,
      false
    )
    error_message = "Disable the runtime and choose a UTC cleanup start at or after the deployment stop."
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

variable "owner_discovery" {
  description = "Explicit December owner-only opt-in. Does not authorize model input."
  type        = bool
  default     = false
  nullable    = false
}

variable "search_enabled" {
  description = "Opt in to Web Search in the daily editing job only. Application permission and budget are separate."
  type        = bool
  default     = false
  nullable    = false
  validation {
    condition     = !var.search_enabled || ((!local.december || var.owner_discovery) && var.search_secret_arn != "")
    error_message = "Search requires a dedicated secret ARN and explicit opt-in for December."
  }
}

variable "search_secret_arn" {
  description = "Full ARN of the dedicated search key. Never supply an API key value."
  type        = string
  default     = ""
  nullable    = false
  validation {
    condition     = var.search_secret_arn == "" || can(regex("^arn:aws:secretsmanager:us-east-1:${var.account_id}:secret:pjt03-course-editorial/search-api-key-[A-Za-z0-9]{6}$", var.search_secret_arn))
    error_message = "Only the same-account search secret ARN is accepted."
  }
}

# UTC mirrors of the Python boundaries, checked by tests/test_operations.py.
# The course deadline limits var.until only. It grants no access by itself.
locals {
  owner_stop           = "2026-12-31T15:00:00Z"
  owner_extension_stop = "2027-01-10T15:00:00Z"
  daily_start          = "2027-02-07T09:00:00Z"
  search_end           = "2027-02-20T21:45:00Z"
  daily_watch_end      = "2027-02-20T22:21:00Z"
  course_deadline      = "2027-03-01T03:00:00Z"
}

locals {
  search_active = var.enabled && var.search_enabled && (!local.december || var.owner_discovery)
  december      = timecmp(local.stop, local.early_stop) <= 0
  early_start   = "2026-12-16T05:30:00Z"
  early_stop    = "2026-12-27T15:00:00Z"
  stop          = var.early && timecmp(var.until, local.early_stop) > 0 ? local.early_stop : var.until
  name          = "pjt03-course-operations"
  region        = "us-east-1"
  roles         = toset(concat(["admin", "web", "job"], local.december ? [] : ["morning"]))
  publisher     = local.december ? "job" : "morning"
  url           = aws_apigatewayv2_api.operations.api_endpoint
  issuer        = "https://cognito-idp.${local.region}.amazonaws.com/${aws_cognito_user_pool.operations.id}"
  login         = "https://${aws_cognito_user_pool_domain.login.domain}.auth.${local.region}.amazoncognito.com"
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
        timecmp(local.stop, plantimestamp()) > 0
      )
      error_message = "Enable only after operator, secrets and an unexpired deadline have been verified."
    }
  }
}

# Keep the physical address of the active delivery ledger. Removing the last copy
# requires an explicit lifecycle change after checking the retention policy.
resource "aws_dynamodb_table" "early" {
  count        = 1
  name         = "${local.name}-early"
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
    prevent_destroy = true
    precondition {
      condition     = !local.december || (var.owner_sub != "" && timecmp(local.stop, local.early_start) > 0)
      error_message = "Early operation requires a designated owner and a valid December window."
    }
  }
}

output "url" { value = "${local.url}/" }
output "user_pool_id" { value = aws_cognito_user_pool.operations.id }
