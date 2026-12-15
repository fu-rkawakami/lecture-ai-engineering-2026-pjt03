locals { job = "${local.name}-daily" }
resource "aws_cloudwatch_log_group" "job" {
  name              = "/aws/lambda/${local.job}"
  retention_in_days = 30
}

resource "aws_iam_role" "worker" {
  name = "${local.job}-lambda"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow", Action = "sts:AssumeRole", Principal = { Service = "lambda.amazonaws.com" }
    }]
  })
}

resource "aws_iam_role_policy" "worker" {
  name = local.job
  role = aws_iam_role.worker.name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = concat([{ Effect = "Allow", Action = ["dynamodb:GetItem", "dynamodb:Query", "dynamodb:PutItem", "dynamodb:ConditionCheckItem"], Resource = aws_dynamodb_table.sandbox.arn }], [{
      Effect   = "Allow", Action = ["logs:CreateLogStream", "logs:PutLogEvents"]
      Resource = "${aws_cloudwatch_log_group.job.arn}:log-stream:*"
    }])
  })
}

resource "aws_lambda_function" "job" {
  function_name    = local.job
  role             = aws_iam_role.worker.arn
  runtime          = "python3.14"
  architectures    = ["x86_64"]
  handler          = "bootstrap.job"
  filename         = var.zip_path
  source_code_hash = filebase64sha256(var.zip_path)
  memory_size      = 256
  timeout          = 60
  environment { variables = { MODE = "authored" } }
  depends_on = [aws_iam_role_policy.worker]
}

resource "aws_lambda_function_event_invoke_config" "job" {
  function_name                = aws_lambda_function.job.function_name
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
      Effect = "Allow", Action = "lambda:InvokeFunction", Resource = aws_lambda_function.job.arn
    }]
  })
}

resource "aws_scheduler_schedule" "job" {
  for_each                     = { prepare = "cron(0,15 18 * * ? *)", publish = "cron(0,5,10 7 * * ? *)" }
  name                         = "${local.job}-${each.key}"
  group_name                   = aws_scheduler_schedule_group.job.name
  state                        = var.enabled ? "ENABLED" : "DISABLED"
  schedule_expression          = each.value
  schedule_expression_timezone = "Asia/Tokyo"
  end_date                     = "2026-12-27T14:59:00Z"
  flexible_time_window { mode = "OFF" }
  target {
    arn      = aws_lambda_function.job.arn
    role_arn = aws_iam_role.scheduler.arn
    # Keep angle brackets literal for Scheduler's substitution.
    input = <<-JSON
      {"phase":"${each.key}","scheduled_at":"<aws.scheduler.scheduled-time>"}
    JSON
    retry_policy {
      maximum_event_age_in_seconds = 60
      maximum_retry_attempts       = 0
    }
  }
  depends_on = [aws_iam_role_policy.scheduler, aws_lambda_function_event_invoke_config.job]
}
