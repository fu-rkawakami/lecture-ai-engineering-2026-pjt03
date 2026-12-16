locals {
  job = "${local.name}-daily"
  # Keep the evening resource address. Offset later retries from cs.CL at 18:00.
  schedules = var.early ? tomap({
    ticks   = "cron(3,18,33,48 0-6,15-23 * * ? *)"
    evening = "cron(30,45 14 * * ? *)"
    catchup = "cron(0,5,10,15 7 * * ? *)"
    }) : tomap({
    ticks   = "cron(0,15,30,45 * * * ? *)"
    catchup = "cron(5,10 7 * * ? *)"
  })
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

resource "aws_scheduler_schedule" "job" {
  for_each                     = local.schedules
  name                         = "${local.job}-${each.key}"
  group_name                   = aws_scheduler_schedule_group.job.name
  state                        = var.enabled ? "ENABLED" : "DISABLED"
  schedule_expression          = each.value
  schedule_expression_timezone = "Asia/Tokyo"
  start_date                   = var.early ? timeadd(local.early_start, "-1m") : null
  end_date                     = local.stop
  flexible_time_window { mode = "OFF" }
  target {
    arn      = aws_lambda_function.runtime["job"].arn
    role_arn = aws_iam_role.scheduler.arn
    # Keep angle brackets literal for Scheduler's substitution.
    input = <<-JSON
      {"scheduled_at":"<aws.scheduler.scheduled-time>"}
    JSON
    retry_policy {
      maximum_event_age_in_seconds = 60
      maximum_retry_attempts       = 0
    }
  }
  depends_on = [aws_iam_role_policy.scheduler, aws_lambda_function_event_invoke_config.job, aws_apigatewayv2_stage.live]
}
