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
    error_message = "Supply the absolute path of the reviewed search archive."
  }
}

variable "search_secret_arn" {
  type     = string
  nullable = false
  validation {
    condition     = can(regex("^arn:aws:secretsmanager:us-east-1:${var.account_id}:secret:pjt03-course-editorial/search-api-key-[A-Za-z0-9]{6}$", var.search_secret_arn))
    error_message = "Only the dedicated search secret in the verified course account is allowed."
  }
}

variable "expires_at" {
  type     = string
  nullable = false
  validation {
    condition = can(regex("^2026-12-1[67]T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$", var.expires_at)) && try(
      timecmp(var.expires_at, "2026-12-16T15:00:00Z") > 0 &&
      timecmp(var.expires_at, "2026-12-17T04:00:00Z") <= 0, false
    )
    error_message = "Use YYYY-MM-DDTHH:MM:SSZ after 00:00 and through 13:00 JST on 2026-12-17."
  }
}

provider "aws" {
  region              = "us-east-1"
  allowed_account_ids = [var.account_id]
}

locals {
  name = "pjt03-course-search-once"
  window = {
    ArnEquals             = { "lambda:SourceFunctionArn" = "arn:aws:lambda:us-east-1:${var.account_id}:function:${local.name}" }
    DateGreaterThanEquals = { "aws:CurrentTime" = "2026-12-16T15:00:00Z" }
    DateLessThan          = { "aws:CurrentTime" = var.expires_at }
  }
}

resource "aws_dynamodb_table" "once" {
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

resource "aws_cloudwatch_log_group" "once" {
  name              = "/aws/lambda/${local.name}"
  retention_in_days = 1
}

resource "aws_iam_role" "once" {
  name = local.name
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Action    = "sts:AssumeRole"
      Effect    = "Allow"
      Principal = { Service = "lambda.amazonaws.com" }
    }]
  })
}

resource "aws_iam_role_policy" "once" {
  role = aws_iam_role.once.name
  name = "search-once"
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "OwnLogStreams"
        Effect   = "Allow"
        Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = "${aws_cloudwatch_log_group.once.arn}:log-stream:*"
      },
      {
        Sid      = "CurrentSearchKey"
        Effect   = "Allow"
        Action   = "secretsmanager:GetSecretValue"
        Resource = var.search_secret_arn
        Condition = merge(local.window, {
          StringEquals = { "secretsmanager:VersionStage" = "AWSCURRENT" }
        })
      },
      {
        Sid      = "OwnOnceLedger"
        Effect   = "Allow"
        Action   = ["dynamodb:GetItem", "dynamodb:PutItem"]
        Resource = aws_dynamodb_table.once.arn
        Condition = merge(local.window, {
          Null                        = { "dynamodb:LeadingKeys" = "false" }
          "ForAllValues:StringEquals" = { "dynamodb:LeadingKeys" = ["ONCE"] }
        })
      }
    ]
  })
}

resource "aws_lambda_function" "once" {
  function_name    = local.name
  role             = aws_iam_role.once.arn
  runtime          = "python3.14"
  architectures    = ["x86_64"]
  filename         = var.bundle_path
  source_code_hash = filebase64sha256(var.bundle_path)
  handler          = "bootstrap.search_once"
  memory_size      = 512
  timeout          = 90
  environment {
    variables = {
      TABLE             = aws_dynamodb_table.once.name
      SEARCH_SECRET_ARN = var.search_secret_arn
      EXPIRES_AT        = var.expires_at
    }
  }
  depends_on = [aws_iam_role_policy.once]
}
