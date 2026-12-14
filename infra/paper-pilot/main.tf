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
    error_message = "Supply the absolute path of the pilot archive."
  }
}

variable "manifest_sha256" {
  description = "SHA-256 of the exact approved paper list, without any source data."
  type        = string
  nullable    = false
  validation {
    condition     = can(regex("^[0-9a-f]{64}$", var.manifest_sha256))
    error_message = "Use a lowercase SHA-256 digest."
  }
}

variable "read_until" {
  description = "UTC expiry for the pilot role's temporary access. No secret access by default."
  type        = string
  default     = null
  validation {
    condition     = var.read_until == null || can(timecmp(var.read_until, var.read_until))
    error_message = "Use an RFC 3339 timestamp."
  }
}

locals {
  region   = "us-east-1"
  function = "pjt03-course-paper-pilot"
  role     = "pjt03-course-paper-pilot"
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

resource "aws_cloudwatch_log_group" "pilot" {
  name              = "/aws/lambda/${local.function}"
  retention_in_days = 7
}

resource "aws_dynamodb_table" "ledger" {
  name         = local.function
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

resource "aws_iam_role_policy" "pilot" {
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
      Resource = "${aws_cloudwatch_log_group.pilot.arn}:log-stream:*"
      }, {
      Sid      = "OwnBudgetOnly"
      Effect   = "Allow"
      Action   = ["dynamodb:GetItem", "dynamodb:PutItem"]
      Resource = aws_dynamodb_table.ledger.arn
      Condition = {
        ArnEquals = {
          "lambda:SourceFunctionArn" = "arn:aws:lambda:${local.region}:${var.account_id}:function:${local.function}"
        }
      }
      }], var.read_until == null ? [] : [{
      Sid      = "ReadForPilotOnly"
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

resource "aws_lambda_function" "pilot" {
  function_name    = local.function
  role             = aws_iam_role.editorial.arn
  filename         = var.zip_path
  source_code_hash = filebase64sha256(var.zip_path)
  handler          = "pjt03.entrypoints.paper_pilot.handler"
  runtime          = "python3.14"
  architectures    = ["x86_64"]
  memory_size      = 256
  timeout          = 720
  environment {
    variables = {
      PJT03_ENV        = "course"
      PYTHONPATH       = "/var/task/src:/var/task"
      PJT03_MANIFEST   = var.manifest_sha256
      PJT03_CODE_HASH  = filesha256(var.zip_path)
      PJT03_READ_UNTIL = var.read_until == null ? "" : var.read_until
      PJT03_PURPOSE    = "paper-pilot"
    }
  }
  depends_on = [aws_iam_role_policy.pilot]
}

resource "aws_lambda_function_event_invoke_config" "pilot" {
  function_name                = aws_lambda_function.pilot.function_name
  maximum_event_age_in_seconds = 60
  maximum_retry_attempts       = 0
}
