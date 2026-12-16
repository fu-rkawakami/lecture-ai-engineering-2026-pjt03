# Synthesized resources only. No secret lookup, upload, invocation or AWS profile.
mock_provider "aws" {
  mock_resource "aws_iam_role" {
    defaults = { arn = "arn:aws:iam::000000000000:role/mock" }
  }
  mock_resource "aws_dynamodb_table" {
    defaults = { arn = "arn:aws:dynamodb:us-east-1:000000000000:table/pjt03-course-search-once" }
  }
}

variables {
  account_id        = "000000000000"
  bundle_path       = abspath("main.tf")
  search_secret_arn = "arn:aws:secretsmanager:us-east-1:000000000000:secret:pjt03-course-editorial/search-api-key-aBc123"
  expires_at        = "2026-12-17T03:00:00Z"
}

run "manual_only" {
  command = apply
  assert {
    condition = (
      aws_lambda_function.once.function_name == "pjt03-course-search-once" &&
      aws_lambda_function.once.role == aws_iam_role.once.arn &&
      aws_lambda_function.once.runtime == "python3.14" &&
      aws_lambda_function.once.handler == "bootstrap.search_once" &&
      aws_lambda_function.once.memory_size == 512 &&
      aws_lambda_function.once.timeout == 90 &&
      aws_lambda_function.once.source_code_hash == filebase64sha256(var.bundle_path) &&
      aws_lambda_function.once.environment[0].variables == tomap({
        TABLE = "pjt03-course-search-once", SEARCH_SECRET_ARN = var.search_secret_arn, EXPIRES_AT = var.expires_at
      })
    )
    error_message = "The manual handler must use exactly the isolated verification settings."
  }
  assert {
    condition = (
      aws_dynamodb_table.once.name == "pjt03-course-search-once" &&
      aws_dynamodb_table.once.billing_mode == "PAY_PER_REQUEST" &&
      aws_dynamodb_table.once.hash_key == "pk" && aws_dynamodb_table.once.range_key == "sk" &&
      alltrue([for a in aws_dynamodb_table.once.attribute : a.type == "S"]) &&
      aws_dynamodb_table.once.ttl[0].attribute_name == "expires_at" &&
      aws_dynamodb_table.once.ttl[0].enabled &&
      aws_cloudwatch_log_group.once.name == "/aws/lambda/pjt03-course-search-once" &&
      aws_cloudwatch_log_group.once.retention_in_days == 1
    )
    error_message = "Use only the short-lived private ledger and a one-day log group."
  }
  assert {
    condition = (
      aws_iam_role_policy.once.role == aws_iam_role.once.name &&
      length(jsondecode(aws_iam_role_policy.once.policy).Statement) == 3 &&
      jsondecode(aws_iam_role_policy.once.policy).Statement[0].Resource == "${aws_cloudwatch_log_group.once.arn}:log-stream:*" &&
      toset(jsondecode(aws_iam_role_policy.once.policy).Statement[0].Action) == toset(["logs:CreateLogStream", "logs:PutLogEvents"]) &&
      jsondecode(aws_iam_role_policy.once.policy).Statement[1].Action == "secretsmanager:GetSecretValue" &&
      jsondecode(aws_iam_role_policy.once.policy).Statement[1].Resource == var.search_secret_arn &&
      jsondecode(aws_iam_role_policy.once.policy).Statement[1].Condition.StringEquals["secretsmanager:VersionStage"] == "AWSCURRENT" &&
      jsondecode(aws_iam_role_policy.once.policy).Statement[2].Resource == aws_dynamodb_table.once.arn &&
      toset(jsondecode(aws_iam_role_policy.once.policy).Statement[2].Action) == toset(["dynamodb:GetItem", "dynamodb:PutItem"]) &&
      jsondecode(aws_iam_role_policy.once.policy).Statement[2].Condition.Null["dynamodb:LeadingKeys"] == "false" &&
      one(jsondecode(aws_iam_role_policy.once.policy).Statement[2].Condition["ForAllValues:StringEquals"]["dynamodb:LeadingKeys"]) == "ONCE" &&
      alltrue([for s in slice(jsondecode(aws_iam_role_policy.once.policy).Statement, 1, 3) : (
        s.Effect == "Allow" &&
        s.Condition.ArnEquals["lambda:SourceFunctionArn"] == "arn:aws:lambda:us-east-1:000000000000:function:pjt03-course-search-once" &&
        s.Condition.DateGreaterThanEquals["aws:CurrentTime"] == "2026-12-16T15:00:00Z" &&
        s.Condition.DateLessThan["aws:CurrentTime"] == var.expires_at
      )])
    )
    error_message = "Grant only the dedicated function temporary access to ONCE and its current search secret."
  }
}

run "allow_deadline" {
  command = plan
  variables { expires_at = "2026-12-17T04:00:00Z" }
}

run "reject_late" {
  command = plan
  variables { expires_at = "2026-12-17T04:00:01Z" }
  expect_failures = [var.expires_at]
}

run "reject_earlier_day" {
  command = plan
  variables { expires_at = "2026-12-16T15:00:00Z" }
  expect_failures = [var.expires_at]
}

run "reject_bad_timestamp" {
  command = plan
  variables { expires_at = "2026-12-16T25:20:00Z" }
  expect_failures = [var.expires_at]
}

run "reject_editorial_secret" {
  command = plan
  variables { search_secret_arn = "arn:aws:secretsmanager:us-east-1:000000000000:secret:pjt03-course-editorial/openai-api-key-aBc123" }
  expect_failures = [var.search_secret_arn]
}

run "reject_foreign_secret" {
  command = plan
  variables { search_secret_arn = "arn:aws:secretsmanager:us-east-1:999999999999:secret:pjt03-course-editorial/search-api-key-aBc123" }
  expect_failures = [var.search_secret_arn]
}

run "reject_wildcard" {
  command = plan
  variables { search_secret_arn = "arn:aws:secretsmanager:us-east-1:000000000000:secret:pjt03-course-editorial/search-api-key-*" }
  expect_failures = [var.search_secret_arn]
}
