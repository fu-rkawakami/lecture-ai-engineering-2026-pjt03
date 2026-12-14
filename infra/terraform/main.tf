resource "aws_dynamodb_table" "observe" {
  name         = "pjt03-course-observe"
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

resource "aws_dynamodb_table" "observe_materials" {
  count        = var.provision_materials_table ? 1 : 0
  name         = "pjt03-course-observe-materials"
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

  # DynamoDB TTL interprets the named attribute as Unix epoch seconds (Number).
  ttl {
    attribute_name = "ttl"
    enabled        = true
  }

  # Built-in DynamoDB default encryption at rest (AWS-owned key, no custom KMS key).
  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_cloudwatch_log_group" "collect" {
  name              = "/aws/lambda/pjt03-course-observe-collect"
  retention_in_days = 30
}

resource "aws_lambda_function" "collect" {
  function_name    = "pjt03-course-observe-collect"
  role             = aws_iam_role.lambda.arn
  runtime          = "python3.14"
  architectures    = ["x86_64"]
  handler          = "pjt03.entrypoints.collect.handler"
  filename         = var.zip_path
  source_code_hash = filebase64sha256(var.zip_path)
  memory_size      = 256
  timeout          = 720

  environment {
    variables = merge(
      {
        PJT03_ENV              = "course"
        PJT03_PURPOSE          = "observe"
        PJT03_FETCH_ENABLED    = tostring(var.fetch_enabled)
        PJT03_LOCAL_OBSERVE    = "false"
        PJT03_CODE_REV         = var.code_rev
        PJT03_DEPENDENCY_HASH  = var.dependency_hash
        PJT03_OBSERVE_MANIFEST = var.observe_manifest
        PJT03_MANIFEST_SHA256  = sha256(var.observe_manifest)
      },
      var.materials_policy != "" ? {
        PJT03_MATERIALS_POLICY = var.materials_policy
      } : {}
    )
  }

  depends_on = [
    aws_cloudwatch_log_group.collect,
    aws_iam_role_policy.lambda,
  ]
}

resource "aws_lambda_function_event_invoke_config" "collect" {
  function_name                = aws_lambda_function.collect.function_name
  maximum_event_age_in_seconds = 60
  maximum_retry_attempts       = 0
}

resource "aws_scheduler_schedule_group" "observe" {
  name = "pjt03-course-observe"
}

resource "aws_scheduler_schedule" "collect" {
  name                         = "pjt03-course-observe-collect"
  group_name                   = aws_scheduler_schedule_group.observe.name
  state                        = var.enable_schedule ? "ENABLED" : "DISABLED"
  schedule_expression          = "cron(0,15,30,45 * 14-27 12 ? 2026)"
  schedule_expression_timezone = "Asia/Tokyo"
  end_date                     = "2026-12-27T14:59:59Z"

  flexible_time_window {
    mode = "OFF"
  }

  target {
    arn      = aws_lambda_function.collect.arn
    role_arn = aws_iam_role.scheduler.arn
    input    = "{\"scheduled_at\":\"<aws.scheduler.scheduled-time>\"}"

    retry_policy {
      maximum_event_age_in_seconds = 60
      maximum_retry_attempts       = 0
    }
  }

  lifecycle {
    precondition {
      condition     = !var.enable_schedule || var.fetch_enabled
      error_message = "enable_schedule can only be true when fetch_enabled is true."
    }
  }

  depends_on = [
    aws_iam_role_policy.scheduler,
    aws_lambda_function_event_invoke_config.collect,
  ]
}
