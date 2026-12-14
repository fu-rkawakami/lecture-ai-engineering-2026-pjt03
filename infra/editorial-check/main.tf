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

variable "zip_path" {
  type     = string
  nullable = false
  validation {
    condition     = startswith(var.zip_path, "/")
    error_message = "Supply the absolute path of the editorial check archive."
  }
}

variable "read_until" {
  description = "UTC expiry for the check role's temporary access. No secret access by default."
  type        = string
  default     = null
  validation {
    condition     = var.read_until == null || can(timecmp(var.read_until, var.read_until))
    error_message = "Use an RFC 3339 timestamp."
  }
}

locals {
  region   = "us-east-1"
  function = "pjt03-course-editorial-check"
  role     = "pjt03-course-editorial-lambda"
}

provider "aws" {
  region              = local.region
  allowed_account_ids = [var.account_id]
}

# Reference metadata only. Never import a secret version or pass a key as a variable.
data "aws_secretsmanager_secret" "editorial" {
  for_each = toset(["openai", "gemini"])
  name     = "pjt03-course-editorial/${each.key}-api-key"
}

resource "aws_cloudwatch_log_group" "check" {
  name              = "/aws/lambda/${local.function}"
  retention_in_days = 7
}

resource "aws_iam_role" "editorial" {
  name = local.role
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "lambda.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy" "check" {
  name = local.function
  role = aws_iam_role.editorial.name

  lifecycle {
    precondition {
      condition = var.read_until == null ? true : (
        timecmp(var.read_until, plantimestamp()) > 0 &&
        timecmp(var.read_until, timeadd(plantimestamp(), "30m")) <= 0
      )
      error_message = "Set read_until within the next 30 minutes, or omit it to remove access."
    }
  }

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = concat([{
      Sid      = "OwnLogStreams"
      Effect   = "Allow"
      Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
      Resource = "${aws_cloudwatch_log_group.check.arn}:log-stream:*"
      }], var.read_until == null ? [] : [{
      Sid      = "ReadForCheckOnly"
      Effect   = "Allow"
      Action   = ["secretsmanager:GetSecretValue"]
      Resource = [for s in data.aws_secretsmanager_secret.editorial : s.arn]
      Condition = {
        ArnEquals = {
          "lambda:SourceFunctionArn" = "arn:aws:lambda:${local.region}:${var.account_id}:function:${local.function}"
        }
        DateLessThan = { "aws:CurrentTime" = var.read_until }
        StringEquals = { "secretsmanager:VersionStage" = "AWSCURRENT" }
      }
    }])
  })
}

resource "aws_lambda_function" "check" {
  function_name    = local.function
  role             = aws_iam_role.editorial.arn
  filename         = var.zip_path
  source_code_hash = filebase64sha256(var.zip_path)
  handler          = "pjt03.entrypoints.editorial_check.handler"
  runtime          = "python3.14"
  architectures    = ["x86_64"]
  memory_size      = 256
  timeout          = 30
  environment {
    variables = {
      PJT03_ENV     = "course"
      PJT03_PURPOSE = "editorial-check"
    }
  }
  depends_on = [aws_iam_role_policy.check]
}

resource "aws_lambda_function_event_invoke_config" "check" {
  function_name                = aws_lambda_function.check.function_name
  maximum_event_age_in_seconds = 60
  maximum_retry_attempts       = 0
}
