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
  type = string
  validation {
    condition     = can(regex("^[0-9]{12}$", var.account_id))
    error_message = "Specify the verified course account."
  }
}
variable "zip_path" { type = string }
variable "enabled" {
  type    = bool
  default = false
}

provider "aws" {
  region              = "us-east-1"
  allowed_account_ids = [var.account_id]
}

variable "candidate_grant" {
  type    = string
  default = ""
  validation {
    condition     = var.candidate_grant == "" || can(regex("^[a-f0-9]{64}$", var.candidate_grant))
    error_message = "Pass the digest from candidate_admin init."
  }
}
resource "aws_dynamodb_table" "candidate" {
  name         = "pjt03-course-candidate"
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
  lifecycle {
    prevent_destroy = true
    precondition {
      condition     = !var.enabled || var.candidate_grant != ""
      error_message = "The candidate worker requires an initialized grant."
    }
  }
}

locals {
  start         = "2026-12-28T09:00:00Z"
  stop          = "2027-01-24T16:00:00Z"
  scheduler_end = timeadd(local.stop, "-1s")
  window = {
    DateGreaterThanEquals = { "aws:CurrentTime" = local.start }
    DateLessThan          = { "aws:CurrentTime" = local.stop }
    Null                  = { "dynamodb:LeadingKeys" = "false" }
  }
}

module "candidate" {
  source     = "../modules/intake-job"
  name       = aws_dynamodb_table.candidate.name
  account_id = var.account_id
  handler    = "pjt03.entrypoints.candidate.handler"
  path       = var.zip_path
  enabled    = var.enabled
  timeout    = 720
  # Date boundaries are independently checked by the worker and IAM.
  schedule = "cron(0,15,30,45 0,18-23 * * ? *)"
  end      = local.scheduler_end
  settings = {
    COURSE_ACCOUNT  = var.account_id
    FETCH_ENABLED   = tostring(var.enabled)
    CANDIDATE_GRANT = var.candidate_grant
  }
  permissions = jsonencode([
    {
      Effect = "Allow", Resource = aws_dynamodb_table.candidate.arn
      Action = ["dynamodb:GetItem", "dynamodb:ConditionCheckItem"]
      Condition = merge(local.window, {
        "ForAllValues:StringEquals" = { "dynamodb:LeadingKeys" = ["SETUP", "INBOX#cs.CL"] }
      })
    },
    {
      Effect = "Allow", Resource = aws_dynamodb_table.candidate.arn
      Action = ["dynamodb:PutItem"]
      Condition = merge(local.window, {
        "ForAllValues:StringEquals" = { "dynamodb:LeadingKeys" = ["INBOX#cs.CL"] }
      })
    }
  ])
}
