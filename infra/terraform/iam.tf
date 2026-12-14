resource "aws_iam_role" "lambda" {
  name = "pjt03-course-observe-lambda"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "AllowLambdaAssumeRole"
        Effect = "Allow"
        Principal = {
          Service = "lambda.amazonaws.com"
        }
        Action = "sts:AssumeRole"
      }
    ]
  })

  lifecycle {
    precondition {
      condition     = var.role_mode == "managed"
      error_message = "Only role_mode = \"managed\" is supported in this first scope."
    }
  }
}

resource "aws_iam_role_policy" "lambda" {
  name = "pjt03-course-observe-lambda"
  role = aws_iam_role.lambda.name

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "ObserveTableAccess"
        Effect = "Allow"
        Action = [
          "dynamodb:GetItem",
          "dynamodb:Query",
          "dynamodb:PutItem",
          "dynamodb:UpdateItem",
          "dynamodb:ConditionCheckItem",
        ]
        Resource = aws_dynamodb_table.observe.arn
      },
      {
        Sid    = "CollectLogStreamWrite"
        Effect = "Allow"
        Action = [
          "logs:CreateLogStream",
          "logs:PutLogEvents",
        ]
        Resource = "${aws_cloudwatch_log_group.collect.arn}:log-stream:*"
      }
    ]
  })
}

resource "aws_iam_role" "scheduler" {
  name = "pjt03-course-observe-scheduler"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "AllowSchedulerAssumeRole"
        Effect = "Allow"
        Principal = {
          Service = "scheduler.amazonaws.com"
        }
        Action = "sts:AssumeRole"
        Condition = {
          StringEquals = {
            "aws:SourceAccount" = var.account_id
            "aws:SourceArn"     = aws_scheduler_schedule_group.observe.arn
          }
        }
      }
    ]
  })

  lifecycle {
    precondition {
      condition     = var.role_mode == "managed"
      error_message = "Only role_mode = \"managed\" is supported in this first scope."
    }
  }
}

resource "aws_iam_role_policy" "scheduler" {
  name = "pjt03-course-observe-scheduler"
  role = aws_iam_role.scheduler.name

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "InvokeCollectFunction"
        Effect   = "Allow"
        Action   = "lambda:InvokeFunction"
        Resource = aws_lambda_function.collect.arn
      }
    ]
  })
}
