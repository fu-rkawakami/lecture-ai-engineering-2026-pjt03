# Two separate root states. This module owns one scheduled function per root.
variable "account_id" { type = string }
variable "name" {
  type = string
  validation {
    condition     = contains(["pjt03-course-observe-watch", "pjt03-course-candidate"], var.name)
    error_message = "Unexpected intake job."
  }
}
variable "handler" { type = string }
variable "path" { type = string }
variable "settings" { type = map(string) }
variable "enabled" { type = bool }
variable "schedule" { type = string }
variable "start" {
  type    = string
  default = null
}
variable "end" { type = string }
variable "timeout" { type = number }
variable "permissions" { type = string }

resource "aws_cloudwatch_log_group" "job" {
  name              = "/aws/lambda/${var.name}"
  retention_in_days = 30
}

resource "aws_iam_role" "worker" {
  name = "${var.name}-lambda"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow", Action = "sts:AssumeRole", Principal = { Service = "lambda.amazonaws.com" }
    }]
  })
}

resource "aws_iam_role_policy" "worker" {
  name = var.name
  role = aws_iam_role.worker.name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = concat(jsondecode(var.permissions), [{
      Effect   = "Allow", Action = ["logs:CreateLogStream", "logs:PutLogEvents"]
      Resource = "${aws_cloudwatch_log_group.job.arn}:log-stream:*"
    }])
  })
}

resource "aws_lambda_function" "job" {
  function_name    = var.name
  role             = aws_iam_role.worker.arn
  runtime          = "python3.14"
  architectures    = ["x86_64"]
  handler          = var.handler
  filename         = var.path
  source_code_hash = filebase64sha256(var.path)
  memory_size      = 256
  timeout          = var.timeout
  environment { variables = var.settings }
  depends_on = [aws_iam_role_policy.worker]
}

resource "aws_lambda_function_event_invoke_config" "job" {
  function_name                = aws_lambda_function.job.function_name
  maximum_event_age_in_seconds = 60
  maximum_retry_attempts       = 0
}

resource "aws_scheduler_schedule_group" "job" {
  name = var.name
}

resource "aws_iam_role" "scheduler" {
  name = "${var.name}-scheduler"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow", Action = "sts:AssumeRole", Principal = { Service = "scheduler.amazonaws.com" }
      Condition = { StringEquals = {
        "aws:SourceAccount" = var.account_id, "aws:SourceArn" = aws_scheduler_schedule_group.job.arn
      } }
    }]
  })
}

resource "aws_iam_role_policy" "scheduler" {
  name = var.name
  role = aws_iam_role.scheduler.name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow", Action = "lambda:InvokeFunction", Resource = aws_lambda_function.job.arn
    }]
  })
}

resource "aws_scheduler_schedule" "job" {
  name                         = var.name
  group_name                   = aws_scheduler_schedule_group.job.name
  state                        = var.enabled ? "ENABLED" : "DISABLED"
  schedule_expression          = var.schedule
  schedule_expression_timezone = "Asia/Tokyo"
  start_date                   = var.start
  end_date                     = var.end
  flexible_time_window { mode = "OFF" }
  target {
    arn      = aws_lambda_function.job.arn
    role_arn = aws_iam_role.scheduler.arn
    input    = "{}"
    retry_policy {
      maximum_event_age_in_seconds = 60
      maximum_retry_attempts       = 0
    }
  }
  depends_on = [aws_iam_role_policy.scheduler, aws_lambda_function_event_invoke_config.job]
}
