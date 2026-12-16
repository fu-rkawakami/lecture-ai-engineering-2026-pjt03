# Mock provider only. The HCL file stands in for an archive; no function runs.
mock_provider "aws" {
  mock_resource "aws_iam_role" {
    defaults = { arn = "arn:aws:iam::000000000000:role/mock-night" }
  }
}

variables {
  account_id  = "000000000000"
  bundle_path = abspath("main.tf")
}

run "stopped_by_default" {
  command = apply

  override_resource {
    target = aws_iam_role.check["morning"]
    values = { arn = "arn:aws:iam::000000000000:role/mock-morning" }
  }

  assert {
    condition = (
      length(aws_lambda_function.check) == 2 &&
      aws_lambda_function.check["night"].handler == "bootstrap.job" &&
      aws_lambda_function.check["morning"].handler == "bootstrap.morning" &&
      aws_lambda_function.check["night"].role != aws_lambda_function.check["morning"].role &&
      alltrue([for lane, fn in aws_lambda_function.check : (
        fn.function_name == "pjt03-course-discovery-check-${lane}" &&
        fn.role == aws_iam_role.check[lane].arn &&
        fn.runtime == "python3.14" &&
        fn.reserved_concurrent_executions == 0 &&
        fn.source_code_hash == filebase64sha256(var.bundle_path) &&
        fn.environment[0].variables == tomap({
          CHECK_ONLY = "true", LIVE_ENABLED = "false", PURPOSE = "daily", TABLE = "pjt03-course-discovery-check"
        })
      )])
    )
    error_message = "Both handlers must be stopped, carry no credentials and have only check-mode configuration."
  }

  assert {
    condition = (
      length(aws_iam_role.check) == 2 && length(aws_iam_role_policy.check) == 2 &&
      alltrue([for lane, iam in aws_iam_role_policy.check : (
        iam.role == aws_iam_role.check[lane].name &&
        aws_cloudwatch_log_group.check[lane].retention_in_days == 1 &&
        aws_cloudwatch_log_group.check[lane].name == "/aws/lambda/${aws_lambda_function.check[lane].function_name}" &&
        length(jsondecode(iam.policy).Statement) == 2 &&
        jsondecode(iam.policy).Statement[0].Effect == "Allow" &&
        toset(jsondecode(iam.policy).Statement[0].Action) == toset(["logs:CreateLogStream", "logs:PutLogEvents"]) &&
        jsondecode(iam.policy).Statement[0].Resource == "${aws_cloudwatch_log_group.check[lane].arn}:log-stream:*" &&
        jsondecode(iam.policy).Statement[1].Effect == "Deny" &&
        jsondecode(iam.policy).Statement[1].Resource == "*" &&
        toset(jsondecode(iam.policy).Statement[1].NotAction) == toset(["logs:CreateLogStream", "logs:PutLogEvents"])
      )])
    )
    error_message = "Only a handler's own log stream writes are allowed; all non-log AWS actions must be explicitly denied."
  }
}

run "concurrency_unavailable" {
  command = plan
  variables { reserve_zero = false }

  assert {
    condition = alltrue([for fn in aws_lambda_function.check : (
      fn.reserved_concurrent_executions == -1 &&
      fn.environment[0].variables["CHECK_ONLY"] == "true" &&
      fn.environment[0].variables["LIVE_ENABLED"] == "false"
    )])
    error_message = "Omitting the concurrency setting must not enable a workload."
  }
}

run "reject_invalid_account" {
  command = plan
  variables { account_id = "invalid" }
  expect_failures = [var.account_id]
}

run "reject_relative_bundle" {
  command = plan
  variables { bundle_path = "main.tf" }
  expect_failures = [var.bundle_path]
}
