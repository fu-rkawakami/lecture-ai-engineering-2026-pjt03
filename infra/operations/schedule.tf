locals {
  job = "${local.name}-daily"
  # Keep the evening resource address. Offset later retries from cs.CL at 18:00.
  schedules = local.december ? tomap({
    ticks   = "cron(3,18,33,48 0-6,18-23 * * ? *)"
    evening = "cron(0,15,30,45 16-17 * * ? *)"
    catchup = "cron(0,5,10,15 7 * * ? *)"
    }) : tomap({
    ticks   = "cron(0,15,30,45 0-6,18-23 * * ? *)"
    morning = "cron(0,15,30,45 7-17 * * ? *)"
    catchup = "cron(5,10 7 * * ? *)"
  })
  targets = { for slot, expression in local.schedules : slot => local.december || slot == "ticks" ? "job" : "morning" }
}

resource "aws_lambda_function_event_invoke_config" "job" {
  function_name                = aws_lambda_function.runtime["job"].function_name
  maximum_event_age_in_seconds = 60
  maximum_retry_attempts       = 0
}

resource "aws_scheduler_schedule_group" "job" {
  name = local.job
}

resource "aws_iam_role" "scheduler" {
  name = "${local.job}-scheduler"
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
  name = local.job
  role = aws_iam_role.scheduler.name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow", Action = "lambda:InvokeFunction", Resource = aws_lambda_function.runtime["job"].arn
    }]
  })
}

# Separate group and invocation role: the morning scheduler cannot start editing.
resource "aws_lambda_function_event_invoke_config" "morning" {
  count                        = local.december ? 0 : 1
  function_name                = aws_lambda_function.runtime["morning"].function_name
  maximum_event_age_in_seconds = 60
  maximum_retry_attempts       = 0
}

resource "aws_scheduler_schedule_group" "morning" {
  count = local.december ? 0 : 1
  name  = "${local.name}-morning"
}

resource "aws_iam_role" "morning_scheduler" {
  count = local.december ? 0 : 1
  name  = "${local.name}-morning-scheduler"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow", Action = "sts:AssumeRole", Principal = { Service = "scheduler.amazonaws.com" }
      Condition = { StringEquals = {
        "aws:SourceAccount" = var.account_id, "aws:SourceArn" = aws_scheduler_schedule_group.morning[0].arn
      } }
    }]
  })
}

resource "aws_iam_role_policy" "morning_scheduler" {
  count = local.december ? 0 : 1
  name  = "${local.name}-morning"
  role  = aws_iam_role.morning_scheduler[0].name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow", Action = "lambda:InvokeFunction", Resource = aws_lambda_function.runtime["morning"].arn
    }]
  })
}

resource "aws_scheduler_schedule" "job" {
  for_each                     = local.schedules
  name                         = "${local.job}-${each.key}"
  group_name                   = local.targets[each.key] == "job" ? aws_scheduler_schedule_group.job.name : aws_scheduler_schedule_group.morning[0].name
  state                        = var.enabled ? "ENABLED" : "DISABLED"
  schedule_expression          = each.value
  schedule_expression_timezone = "Asia/Tokyo"
  start_date                   = local.december ? timeadd(local.early_start, "-1m") : null
  end_date                     = local.stop
  flexible_time_window { mode = "OFF" }
  target {
    arn      = aws_lambda_function.runtime[local.targets[each.key]].arn
    role_arn = local.targets[each.key] == "job" ? aws_iam_role.scheduler.arn : aws_iam_role.morning_scheduler[0].arn
    # Keep angle brackets literal for Scheduler's substitution.
    input = <<-JSON
      {"scheduled_at":"<aws.scheduler.scheduled-time>"}
    JSON
    retry_policy {
      maximum_event_age_in_seconds = 60
      maximum_retry_attempts       = 0
    }
  }
  depends_on = [
    aws_iam_role_policy.scheduler, aws_iam_role_policy.morning_scheduler,
    aws_lambda_function_event_invoke_config.job, aws_lambda_function_event_invoke_config.morning,
    aws_apigatewayv2_stage.live
  ]
}
