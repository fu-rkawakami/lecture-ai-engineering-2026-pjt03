# Independent, read-only inspection. Does not enable a delivery worker.
variable "deadline_check" {
  type = object({
    zip_path = string
    until    = string
    slots    = set(string)
    enabled  = optional(bool, false)
  })
  description = "Optional daily READY inspection. Select only approved future UTC slots."
  default     = null

  validation {
    condition = var.deadline_check == null || try(
      length(trimspace(var.deadline_check.zip_path)) > 0 &&
      length(var.deadline_check.slots) > 0 &&
      length(setsubtract(var.deadline_check.slots, ["start", "h72", "h24", "h1"])) == 0 &&
      can(regex("^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:00Z$", var.deadline_check.until)) &&
      timecmp(var.deadline_check.until, "2027-02-22T15:00:00Z") >= 0 &&
      timecmp(var.deadline_check.until, local.stop) <= 0 && var.cleanup_start == "", false
    )
    error_message = "Select start/h72/h24/h1, a dedicated ZIP and a minute-aligned daily permit end within the deployment. No cleanup overlap."
  }
}

locals {
  inspect_name    = "${local.name}-preflight"
  inspect_count   = var.deadline_check == null ? 0 : 1
  inspect_enabled = try(var.deadline_check.enabled, false)
  inspect_slots = { for key, at in {
    start = timeadd(local.daily_start, "-24h")
    h72   = try(timeadd(var.deadline_check.until, "-72h"), null)
    h24   = try(timeadd(var.deadline_check.until, "-24h"), null)
    h1    = try(timeadd(var.deadline_check.until, "-1h"), null)
  } : key => at if try(contains(var.deadline_check.slots, key), false) }
  inspect_windows = [for at in values(local.inspect_slots) : {
    Effect   = "Allow"
    Action   = "dynamodb:GetItem"
    Resource = local.database
    Condition = {
      DateGreaterThanEquals = { "aws:CurrentTime" = at }
      DateLessThan          = { "aws:CurrentTime" = timeadd(at, "3m") }
      "ForAllValues:StringEquals" = {
        "dynamodb:LeadingKeys" = ["DAILY#SETUP"]
        "dynamodb:Attributes"  = ["pk", "sk", "purpose", "grant", "until", "paused", "revoked"]
      }
      Null = { "dynamodb:LeadingKeys" = "false", "dynamodb:Attributes" = "false" }
    }
  }]
  inspect_reads = [for window in local.inspect_windows : window if local.inspect_enabled]
}

resource "aws_cloudwatch_log_group" "preflight" {
  count             = local.inspect_count
  name              = "/aws/lambda/${local.inspect_name}"
  retention_in_days = 7
}

resource "aws_iam_role" "preflight" {
  count = local.inspect_count
  name  = local.inspect_name
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow", Action = "sts:AssumeRole", Principal = { Service = "lambda.amazonaws.com" }
    }]
  })
}

resource "aws_iam_role_policy" "preflight" {
  count = local.inspect_count
  name  = local.inspect_name
  role  = aws_iam_role.preflight[0].name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = concat([{
      Effect   = "Allow"
      Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
      Resource = "${aws_cloudwatch_log_group.preflight[0].arn}:log-stream:*"
    }], local.inspect_reads)
  })
}

resource "aws_lambda_function" "preflight" {
  count            = local.inspect_count
  function_name    = local.inspect_name
  role             = aws_iam_role.preflight[0].arn
  runtime          = "python3.14"
  handler          = "preflight.handler"
  filename         = var.deadline_check.zip_path
  source_code_hash = filebase64sha256(var.deadline_check.zip_path)
  memory_size      = 128
  timeout          = 10
  environment {
    variables = {
      ACCOUNT_ID = var.account_id
      TABLE      = aws_dynamodb_table.early[0].name
      UNTIL      = var.deadline_check.until
      SLOTS      = jsonencode(local.inspect_enabled ? values(local.inspect_slots) : [])
    }
  }
  lifecycle {
    precondition {
      condition     = !local.inspect_enabled || alltrue([for at in values(local.inspect_slots) : timecmp(at, timeadd(plantimestamp(), "10m")) > 0])
      error_message = "Remove elapsed slots before replanning. Leave more than ten minutes for IAM propagation."
    }
  }
  depends_on = [aws_iam_role_policy.preflight]
}

resource "aws_lambda_function_event_invoke_config" "preflight" {
  count                        = local.inspect_count
  function_name                = aws_lambda_function.preflight[0].function_name
  maximum_event_age_in_seconds = 60
  maximum_retry_attempts       = 0
}

resource "aws_scheduler_schedule_group" "preflight" {
  count = local.inspect_count
  name  = local.inspect_name
}

resource "aws_iam_role" "preflight_clock" {
  count = local.inspect_count
  name  = "${local.inspect_name}-scheduler"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow", Action = "sts:AssumeRole", Principal = { Service = "scheduler.amazonaws.com" }
      Condition = { StringEquals = {
        "aws:SourceAccount" = var.account_id, "aws:SourceArn" = aws_scheduler_schedule_group.preflight[0].arn
      } }
    }]
  })
}

resource "aws_iam_role_policy" "preflight_clock" {
  count = local.inspect_count
  name  = local.inspect_name
  role  = aws_iam_role.preflight_clock[0].name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow", Action = "lambda:InvokeFunction", Resource = aws_lambda_function.preflight[0].arn
    }]
  })
}

resource "aws_scheduler_schedule" "preflight" {
  for_each                     = local.inspect_slots
  name                         = "${local.inspect_name}-${each.key}"
  group_name                   = aws_scheduler_schedule_group.preflight[0].name
  state                        = local.inspect_enabled ? "ENABLED" : "DISABLED"
  schedule_expression_timezone = "UTC"
  schedule_expression          = "at(${trimsuffix(each.value, "Z")})"
  flexible_time_window { mode = "OFF" }
  target {
    arn      = aws_lambda_function.preflight[0].arn
    role_arn = aws_iam_role.preflight_clock[0].arn
    input    = "{\"scheduled_at\":\"<aws.scheduler.scheduled-time>\"}"
    retry_policy {
      maximum_event_age_in_seconds = 60
      maximum_retry_attempts       = 0
    }
  }
  depends_on = [aws_iam_role_policy.preflight_clock, aws_lambda_function_event_invoke_config.preflight]
}
