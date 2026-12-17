# Opt in with a current build_operations.py artifact. A separately pinned job ZIP
# and all existing scheduler targets, roles and deadlines remain unchanged.
variable "watch_zip_path" {
  description = "Optional separate delivery monitor artifact. Empty disables provisioning."
  type        = string
  default     = ""
  nullable    = false
}

variable "watch_alarm" {
  description = "Optional CloudWatch alarm on monitor errors. No notification targets."
  type        = bool
  default     = false
  nullable    = false
}

locals {
  watch_name  = "${local.name}-watch"
  watch       = var.watch_zip_path != ""
  watch_start = local.december ? local.early_start : "2027-02-07T09:00:00Z"
  watch_until = local.december ? "2026-12-26T22:21:00Z" : "2027-02-20T22:21:00Z"
  watch_stop  = timecmp(local.stop, local.watch_until) < 0 ? local.stop : local.watch_until
  watch_schedule = {
    start    = local.december ? "cron(45 14 * * ? *)" : "cron(15 18 * * ? *)"
    delivery = "cron(15,18 7 * * ? *)"
  }
  watch_keys = ["SETUP", "SCHEDULED", "NIGHT", "ISSUE", "WEB_CHECK", "MONITOR"]
  watch_fields = [
    "pk", "sk", "purpose", "grant", "until", "paused", "revoked", "started", "state",
    "at", "ids", "seals", "partial", "issue", "published"
  ]
}

resource "aws_cloudwatch_log_group" "watch" {
  count             = local.watch ? 1 : 0
  name              = "/aws/lambda/${local.watch_name}"
  retention_in_days = 7
}

resource "aws_iam_role" "watch" {
  count = local.watch ? 1 : 0
  name  = local.watch_name
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Action = "sts:AssumeRole", Effect = "Allow", Principal = { Service = "lambda.amazonaws.com" }
    }]
  })
}

resource "aws_iam_role_policy" "watch" {
  count = local.watch ? 1 : 0
  name  = local.watch_name
  role  = aws_iam_role.watch[0].name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
      Resource = "${aws_cloudwatch_log_group.watch[0].arn}:log-stream:*"
      }, {
      Effect   = "Allow"
      Action   = "dynamodb:GetItem"
      Resource = local.database
      Condition = {
        DateGreaterThanEquals = { "aws:CurrentTime" = local.watch_start }
        DateLessThan          = { "aws:CurrentTime" = local.watch_stop }
        "ForAllValues:StringEquals" = {
          "dynamodb:LeadingKeys" = [for key in local.watch_keys : "${local.key_prefix}${key}"]
          "dynamodb:Attributes"  = local.watch_fields
        }
        Null = { "dynamodb:LeadingKeys" = "false", "dynamodb:Attributes" = "false" }
      }
    }]
  })
}

resource "aws_lambda_function" "watch" {
  count            = local.watch ? 1 : 0
  function_name    = local.watch_name
  role             = aws_iam_role.watch[0].arn
  runtime          = "python3.14"
  architectures    = ["x86_64"]
  handler          = "bootstrap.watch"
  filename         = var.watch_zip_path
  source_code_hash = filebase64sha256(var.watch_zip_path)
  memory_size      = 256
  timeout          = 45
  environment {
    variables = {
      ACCOUNT_ID = var.account_id
      TABLE      = aws_dynamodb_table.early[0].name
      UNTIL      = local.watch_stop
      PURPOSE    = local.december ? "early" : "daily"
    }
  }
  depends_on = [aws_iam_role_policy.watch]
  lifecycle {
    precondition {
      condition     = timecmp(local.watch_stop, local.watch_start) > 0
      error_message = "The monitor must be entirely within the configured delivery window."
    }
  }
}

resource "aws_lambda_function_event_invoke_config" "watch" {
  count                        = local.watch ? 1 : 0
  function_name                = aws_lambda_function.watch[0].function_name
  maximum_event_age_in_seconds = 60
  maximum_retry_attempts       = 0
}

resource "aws_scheduler_schedule_group" "watch" {
  count = local.watch ? 1 : 0
  name  = local.watch_name
}

resource "aws_iam_role" "watch_scheduler" {
  count = local.watch ? 1 : 0
  name  = "${local.watch_name}-scheduler"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow", Action = "sts:AssumeRole", Principal = { Service = "scheduler.amazonaws.com" }
      Condition = { StringEquals = {
        "aws:SourceAccount" = var.account_id, "aws:SourceArn" = aws_scheduler_schedule_group.watch[0].arn
      } }
    }]
  })
}

resource "aws_iam_role_policy" "watch_scheduler" {
  count = local.watch ? 1 : 0
  name  = local.watch_name
  role  = aws_iam_role.watch_scheduler[0].name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow", Action = "lambda:InvokeFunction", Resource = aws_lambda_function.watch[0].arn
    }]
  })
}

resource "aws_scheduler_schedule" "watch" {
  for_each                     = local.watch ? local.watch_schedule : {}
  name                         = "${local.watch_name}-${each.key}"
  group_name                   = aws_scheduler_schedule_group.watch[0].name
  state                        = var.enabled ? "ENABLED" : "DISABLED"
  schedule_expression          = each.value
  schedule_expression_timezone = "Asia/Tokyo"
  # Owner monitoring may be installed after the first collection day.
  start_date = local.december ? null : local.watch_start
  end_date   = local.watch_stop
  flexible_time_window { mode = "OFF" }
  target {
    arn      = aws_lambda_function.watch[0].arn
    role_arn = aws_iam_role.watch_scheduler[0].arn
    input    = <<-JSON
      {"scheduled_at":"<aws.scheduler.scheduled-time>"}
    JSON
    retry_policy {
      maximum_event_age_in_seconds = 60
      maximum_retry_attempts       = 0
    }
  }
  depends_on = [aws_iam_role_policy.watch_scheduler, aws_lambda_function_event_invoke_config.watch]
}

resource "aws_cloudwatch_metric_alarm" "watch" {
  count               = local.watch && var.watch_alarm ? 1 : 0
  alarm_name          = "${local.watch_name}-errors"
  alarm_description   = "Check delivery_watch records in /aws/lambda/${local.watch_name}."
  namespace           = "AWS/Lambda"
  dimensions          = { FunctionName = aws_lambda_function.watch[0].function_name }
  metric_name         = "Errors"
  statistic           = "Sum"
  comparison_operator = "GreaterThanOrEqualToThreshold"
  threshold           = 1
  evaluation_periods  = 1
  period              = 300
  treat_missing_data  = "notBreaching"
  actions_enabled     = false
}
