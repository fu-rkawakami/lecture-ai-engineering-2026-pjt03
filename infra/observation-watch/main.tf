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

variable "source_id" {
  type = string
  validation {
    condition     = can(regex("^rss_[0-9a-f]{20}$", var.source_id))
    error_message = "Expected the deployed A04 source id."
  }
}

variable "confirmed_sns" {
  description = "Only after an operator verifies permission and subscription of the dedicated topic."
  type        = bool
  default     = false
}

locals {
  table = "arn:aws:dynamodb:us-east-1:${var.account_id}:table/pjt03-course-observe"
  topic = "arn:aws:sns:us-east-1:${var.account_id}:pjt03-course-observe-alerts"
  stop  = "2026-12-27T22:29:59Z"
}

module "watch" {
  source     = "../modules/intake-job"
  name       = "pjt03-course-observe-watch"
  account_id = var.account_id
  handler    = "pjt03.entrypoints.observation_watch.handler"
  path       = var.zip_path
  enabled    = var.enabled
  timeout    = 45
  end        = local.stop
  schedule   = "cron(0,15,30,45 7,18-23 * * ? *)"
  settings = {
    SOURCE_ID   = var.source_id
    ALERT_TOPIC = var.confirmed_sns ? local.topic : ""
  }
  permissions = jsonencode(concat([{
    Effect = "Allow", Action = "dynamodb:GetItem", Resource = local.table
    Condition = {
      DateLessThan = { "aws:CurrentTime" = local.stop }
      "ForAllValues:StringEquals" = {
        "dynamodb:LeadingKeys" = ["SRC#${var.source_id}"]
        "dynamodb:Attributes" = [
          "pk", "sk", "blocked", "last_success_slot", "unobserved_since", "status",
          "reason", "issue_state", "counts", "next_item", "material_saved", "material_unavailable"
        ]
      }
      Null = { "dynamodb:Attributes" = "false", "dynamodb:LeadingKeys" = "false" }
    }
    }], [for statement in [
    {
      Effect    = "Allow", Action = "sns:Publish", Resource = local.topic
      Condition = { DateLessThan = { "aws:CurrentTime" = local.stop } }
    },
    {
      Effect = "Allow", Action = "dynamodb:PutItem", Resource = local.table
      Condition = {
        DateLessThan                = { "aws:CurrentTime" = local.stop }
        "ForAllValues:StringEquals" = { "dynamodb:LeadingKeys" = ["WATCH#F01"] }
        Null                        = { "dynamodb:LeadingKeys" = "false" }
      }
    }
  ] : statement if var.confirmed_sns]))
}
