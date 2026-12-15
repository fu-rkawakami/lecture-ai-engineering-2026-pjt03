# No provider credentials, no user invitations, no actual archive or schedule.
mock_provider "aws" {}

variables {
  account_id = "000000000000"
  zip_path   = "main.tf"
  until      = "2027-02-26T15:00:00Z"
}

run "default_disabled" {
  command = plan
  assert {
    condition = (
      aws_dynamodb_table.operations.name == "pjt03-course-operations" &&
      aws_dynamodb_table.operations.ttl[0].attribute_name == "expires_at" &&
      aws_dynamodb_table.operations.ttl[0].enabled &&
      length(aws_lambda_function.runtime) == 3 &&
      aws_lambda_function.runtime["job"].environment[0].variables["LIVE_ENABLED"] == "false" &&
      aws_lambda_function.runtime["job"].environment[0].variables["GEMINI_SECRET_ARN"] == "" &&
      aws_lambda_function.runtime["job"].environment[0].variables["OPENAI_SECRET_ARN"] == "" &&
      alltrue([for name in ["web", "admin"] : (
        !contains(keys(local.runtime_environment[name]), "OPENAI_SECRET_ARN") &&
        !contains(keys(local.runtime_environment[name]), "GEMINI_SECRET_ARN") &&
        local.runtime_environment[name]["OWNER_SUB"] == ""
      )]) &&
      length(local.runtime_access.job) == 2 &&
      contains(local.runtime_access.job[0].Action, "dynamodb:Scan") &&
      !contains(local.runtime_access.admin[0].Action, "dynamodb:Scan") &&
      toset(local.runtime_access.web[1].Condition["ForAllValues:StringEquals"]["dynamodb:LeadingKeys"]) == toset(["OP", "STATS", "TRIAL_PROGRESS"])
    )
    error_message = "Keep secrets and activation out of the initial deployment and both web roles."
  }
  assert {
    condition = (
      aws_cognito_user_pool.operations.admin_create_user_config[0].allow_admin_create_user_only &&
      aws_cognito_user_group.readers.name == "readers" &&
      !aws_cognito_user_pool_client.browser.generate_secret &&
      one(aws_cognito_user_pool_client.browser.allowed_oauth_flows) == "code" &&
      aws_apigatewayv2_route.http["ANY /api/{proxy+}"].authorization_type == "JWT" &&
      aws_apigatewayv2_route.http["ANY /api/admin/{proxy+}"].authorization_type == "JWT" &&
      aws_apigatewayv2_route.http["GET /api/probe/{proxy+}"].authorization_type == "AWS_IAM" &&
      alltrue([for path, route in local.routes : !strcontains(path, "/api/") || route[1] != "NONE"])
    )
    error_message = "Only public login assets can be served without authorization."
  }
  assert {
    condition = (
      aws_lambda_function_event_invoke_config.job.maximum_retry_attempts == 0 &&
      aws_lambda_function_event_invoke_config.job.maximum_event_age_in_seconds == 60 &&
      length(aws_scheduler_schedule.job) == 2 &&
      alltrue([for job in aws_scheduler_schedule.job : (
        job.state == "DISABLED" &&
        job.end_date == var.until &&
        job.schedule_expression_timezone == "Asia/Tokyo" &&
        job.target[0].retry_policy[0].maximum_retry_attempts == 0 &&
        jsondecode(job.target[0].input).scheduled_at == "<aws.scheduler.scheduled-time>"
      )])
    )
    error_message = "Scheduled or retry invocations must not start automatically."
  }
}

run "missing_read_grant" {
  command = plan
  variables { enabled = true }
  expect_failures = [aws_dynamodb_table.operations]
}

run "foreign_secret" {
  command = plan
  variables { openai_secret_arn = "arn:aws:secretsmanager:us-east-1:111111111111:secret:pjt03-course-editorial/openai-api-key-ABCdef" }
  expect_failures = [var.openai_secret_arn]
}

run "outside_course" {
  command = plan
  variables { until = "2027-03-02T03:00:00Z" }
  expect_failures = [var.until]
}

run "expired_grant" {
  command = plan
  variables {
    enabled           = true
    until             = "2020-01-01T00:00:00Z"
    owner_sub         = "00000000-0000-0000-0000-000000000000"
    openai_secret_arn = "arn:aws:secretsmanager:us-east-1:000000000000:secret:pjt03-course-editorial/openai-api-key-ABCdef"
    gemini_secret_arn = "arn:aws:secretsmanager:us-east-1:000000000000:secret:pjt03-course-editorial/gemini-api-key-ABCdef"
  }
  expect_failures = [aws_dynamodb_table.operations]
}
