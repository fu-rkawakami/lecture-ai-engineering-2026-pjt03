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
    error_message = "Supply the course account ID from the verified SSO profile."
  }
}

variable "bundle_path" {
  type     = string
  nullable = false
  validation {
    condition     = startswith(var.bundle_path, "/")
    error_message = "Supply the absolute path of the reviewed operations archive."
  }
}

variable "reserve_zero" {
  description = "Block all invocations. Set false only if the account cannot set reserved concurrency and both handlers implement the CHECK_ONLY guard."
  type        = bool
  nullable    = false
  default     = true
}

provider "aws" {
  region              = "us-east-1"
  allowed_account_ids = [var.account_id]
}

locals {
  name        = "pjt03-course-discovery-check"
  handlers    = { night = "bootstrap.job", morning = "bootstrap.morning" }
  log_actions = ["logs:CreateLogStream", "logs:PutLogEvents"]
}

resource "aws_cloudwatch_log_group" "check" {
  for_each          = local.handlers
  name              = "/aws/lambda/${local.name}-${each.key}"
  retention_in_days = 1
}

resource "aws_iam_role" "check" {
  for_each = local.handlers
  name     = "${local.name}-${each.key}"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Action    = "sts:AssumeRole"
      Effect    = "Allow"
      Principal = { Service = "lambda.amazonaws.com" }
    }]
  })
}

resource "aws_iam_role_policy" "check" {
  for_each = local.handlers
  role     = aws_iam_role.check[each.key].name
  name     = "discovery-check-logs-only"
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "OwnLogStreams"
        Effect   = "Allow"
        Action   = local.log_actions
        Resource = "${aws_cloudwatch_log_group.check[each.key].arn}:log-stream:*"
      },
      {
        # Explicitly deny secrets, DynamoDB, Lambda invocation and every non-log action.
        Sid       = "DenyEverythingExceptLogWrites"
        Effect    = "Deny"
        NotAction = local.log_actions
        Resource  = "*"
      }
    ]
  })
}

resource "aws_lambda_function" "check" {
  for_each                       = local.handlers
  function_name                  = "${local.name}-${each.key}"
  role                           = aws_iam_role.check[each.key].arn
  runtime                        = "python3.14"
  architectures                  = ["x86_64"]
  filename                       = var.bundle_path
  source_code_hash               = filebase64sha256(var.bundle_path)
  handler                        = each.value
  memory_size                    = 512
  timeout                        = 10
  reserved_concurrent_executions = var.reserve_zero ? 0 : -1
  environment {
    variables = {
      LIVE_ENABLED = "false"
      CHECK_ONLY   = "true"
      PURPOSE      = "daily"
      # Deliberately not an existing table. The worker must stop before opening a client.
      TABLE = local.name
    }
  }
  depends_on = [aws_iam_role_policy.check]
}
