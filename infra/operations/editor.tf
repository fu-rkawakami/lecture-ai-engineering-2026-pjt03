# Synchronous IAM invocation only. No scheduler, API route or function URL.
variable "editor_zip_path" {
  description = "Operations bundle for the manual editor. Empty leaves paid processing disabled."
  type        = string
  default     = ""
  nullable    = false
  validation {
    condition     = var.editor_zip_path == "" || (var.manual_enabled && !var.enabled && var.openai_secret_arn != "")
    error_message = "Enable only for the manual run with the editorial OpenAI secret and schedules disabled."
  }
}

locals {
  editor_name = "${local.name}-editor"
  editor      = var.editor_zip_path != ""
  editor_secret = {
    Effect   = "Allow"
    Action   = "secretsmanager:GetSecretValue"
    Resource = var.openai_secret_arn
    Condition = {
      ArnEquals    = { "lambda:SourceFunctionArn" = "arn:aws:lambda:${local.region}:${var.account_id}:function:${local.editor_name}" }
      StringEquals = { "secretsmanager:VersionStage" = "AWSCURRENT" }
    }
  }
}

resource "aws_cloudwatch_log_group" "editor" {
  count             = local.editor ? 1 : 0
  name              = "/aws/lambda/${local.editor_name}"
  retention_in_days = 7
}

resource "aws_iam_role" "editor" {
  count = local.editor ? 1 : 0
  name  = local.editor_name
  assume_role_policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Action = "sts:AssumeRole", Principal = { Service = "lambda.amazonaws.com" } }]
  })
}

resource "aws_iam_role_policy" "editor" {
  count = local.editor ? 1 : 0
  role  = aws_iam_role.editor[0].name
  name  = "manual-editor"
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = concat([{
      Effect   = "Allow"
      Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
      Resource = "${aws_cloudwatch_log_group.editor[0].arn}:log-stream:*"
    }], local.manual_access.editor, [local.editor_secret])
  })
}

resource "aws_lambda_function" "editor" {
  count            = local.editor ? 1 : 0
  function_name    = local.editor_name
  role             = aws_iam_role.editor[0].arn
  runtime          = "python3.14"
  handler          = "bootstrap.editor"
  filename         = var.editor_zip_path
  source_code_hash = filebase64sha256(var.editor_zip_path)
  memory_size      = 512
  timeout          = 900
  environment {
    variables = merge(local.manual_environment, {
      TABLE             = aws_dynamodb_table.early[0].name
      PURPOSE           = "early"
      LIVE_ENABLED      = "false"
      OWNER_SUB         = var.owner_sub
      OPENAI_SECRET_ARN = var.openai_secret_arn
    })
  }
  depends_on = [aws_cloudwatch_log_group.editor, aws_iam_role_policy.editor]
}

resource "aws_lambda_function_event_invoke_config" "editor" {
  count                  = local.editor ? 1 : 0
  function_name          = aws_lambda_function.editor[0].function_name
  maximum_retry_attempts = 0
}
