# No provider credentials, no user invitations, no actual archive or schedule.
mock_provider "aws" {
  override_during = plan
  mock_resource "aws_dynamodb_table" {
    defaults = { arn = "arn:aws:dynamodb:us-east-1:000000000000:table/mock" }
  }
  mock_resource "aws_cloudwatch_log_group" {
    defaults = { arn = "arn:aws:logs:us-east-1:000000000000:log-group:mock" }
  }
  mock_resource "aws_iam_role" {
    defaults = { arn = "arn:aws:iam::000000000000:role/mock" }
  }
  mock_resource "aws_lambda_function" {
    defaults = { arn = "arn:aws:lambda:us-east-1:000000000000:function:mock" }
  }
  mock_resource "aws_apigatewayv2_api" {
    defaults = { execution_arn = "arn:aws:execute-api:us-east-1:000000000000:mockapi" }
  }
  mock_resource "aws_cognito_user_pool" {
    defaults = { id = "us-east-1_Test" }
  }
}

variables {
  account_id = "000000000000"
  zip_path   = "main.tf"
  until      = "2027-02-26T15:00:00Z"
}

run "opt_in_required" {
  command = plan
  assert {
    condition = (
      length(aws_cloudwatch_query_definition.operations) == 0 &&
      length(aws_lambda_function.preflight) == 0 &&
      length(aws_iam_role.preflight) == 0 &&
      length(aws_scheduler_schedule.preflight) == 0 &&
      length(aws_lambda_function.watch) == 0 &&
      length(aws_scheduler_schedule.watch) == 0 &&
      length(aws_iam_role.watch) == 0 &&
      length(aws_cloudwatch_metric_alarm.watch) == 0
    )
    error_message = "No delivery monitor is provisioned by default."
  }
}

# The December grant expired. Even a complete opt-in must fail closed.
run "reject_expired_owner_watch" {
  command = plan
  variables {
    owner_sub         = "00000000-0000-0000-0000-000000000000"
    early             = true
    enabled           = true
    watch_zip_path    = "watch.tf"
    openai_secret_arn = "arn:aws:secretsmanager:us-east-1:000000000000:secret:pjt03-course-editorial/openai-api-key-ABCdef"
    gemini_secret_arn = "arn:aws:secretsmanager:us-east-1:000000000000:secret:pjt03-course-editorial/gemini-api-key-ABCdef"
  }
  expect_failures = [aws_dynamodb_table.operations]
}

run "disabled_owner_watch" {
  command = plan
  variables {
    owner_sub         = "00000000-0000-0000-0000-000000000000"
    early             = true
    enabled           = false
    watch_zip_path    = "watch.tf"
    openai_secret_arn = "arn:aws:secretsmanager:us-east-1:000000000000:secret:pjt03-course-editorial/openai-api-key-ABCdef"
    gemini_secret_arn = "arn:aws:secretsmanager:us-east-1:000000000000:secret:pjt03-course-editorial/gemini-api-key-ABCdef"
  }
  assert {
    condition = (
      length(aws_lambda_function.runtime) == 3 &&
      aws_lambda_function.runtime["job"].filename == "main.tf" &&
      aws_lambda_function.watch[0].filename == "watch.tf" &&
      aws_lambda_function.watch[0].handler == "bootstrap.watch" &&
      aws_lambda_function.watch[0].environment[0].variables["PURPOSE"] == "early" &&
      length(aws_lambda_function.watch[0].environment[0].variables) == 4 &&
      aws_scheduler_schedule.watch["start"].schedule_expression == "cron(15 16 * * ? *)" &&
      aws_scheduler_schedule.watch["delivery"].schedule_expression == "cron(15,18 7 * * ? *)" &&
      alltrue([for task in aws_scheduler_schedule.watch : (
        task.state == "DISABLED" && task.schedule_expression_timezone == "Asia/Tokyo" &&
        task.group_name == aws_scheduler_schedule_group.watch[0].name &&
        task.target[0].arn == aws_lambda_function.watch[0].arn &&
        task.target[0].role_arn == aws_iam_role.watch_scheduler[0].arn &&
        task.target[0].retry_policy[0].maximum_retry_attempts == 0 &&
        task.start_date == null && task.end_date == "2026-12-26T22:21:00Z" &&
        jsondecode(task.target[0].input).scheduled_at == "<aws.scheduler.scheduled-time>"
      )]) &&
      aws_lambda_function_event_invoke_config.watch[0].maximum_retry_attempts == 0 &&
      length(aws_cloudwatch_metric_alarm.watch) == 0
    )
    error_message = "Keep the owner worker unchanged and give the watcher its own schedule."
  }
  assert {
    condition = (
      length(jsondecode(aws_iam_role_policy.watch[0].policy).Statement) == 2 &&
      jsondecode(aws_iam_role_policy.watch[0].policy).Statement[1].Action == "dynamodb:GetItem" &&
      jsondecode(aws_iam_role_policy.watch[0].policy).Statement[1].Resource == local.database &&
      jsondecode(aws_iam_role_policy.watch[0].policy).Statement[1].Condition.DateLessThan["aws:CurrentTime"] == local.watch_stop &&
      toset(jsondecode(aws_iam_role_policy.watch[0].policy).Statement[1].Condition["ForAllValues:StringEquals"]["dynamodb:LeadingKeys"]) == toset(["SETUP", "NIGHT", "SCHEDULED", "ISSUE", "WEB_CHECK", "MONITOR"]) &&
      one(jsondecode(aws_iam_role_policy.watch_scheduler[0].policy).Statement).Resource == aws_lambda_function.watch[0].arn
    )
    error_message = "No article content, writes, outbound requests or credentials for the watcher."
  }
}

run "daily_watch" {
  command = plan
  variables {
    watch_zip_path = "watch.tf"
    watch_alarm    = true
  }
  assert {
    condition = (
      aws_scheduler_schedule.watch["start"].schedule_expression == "cron(15 18 * * ? *)" &&
      aws_scheduler_schedule.watch["start"].state == "DISABLED" &&
      aws_scheduler_schedule.watch["delivery"].end_date == "2027-02-20T22:21:00Z" &&
      aws_lambda_function.watch[0].environment[0].variables["PURPOSE"] == "daily" &&
      alltrue([for key in jsondecode(aws_iam_role_policy.watch[0].policy).Statement[1].Condition["ForAllValues:StringEquals"]["dynamodb:LeadingKeys"] : startswith(key, "DAILY#")]) &&
      aws_cloudwatch_metric_alarm.watch[0].actions_enabled == false &&
      aws_cloudwatch_metric_alarm.watch[0].dimensions.FunctionName == aws_lambda_function.watch[0].function_name
    )
    error_message = "Daily-only partitions. Disabled schedules and no outbound notifications."
  }
}

run "daily_watch_with_active_grant" {
  command = plan
  variables {
    enabled           = true
    owner_sub         = "00000000-0000-0000-0000-000000000000"
    watch_zip_path    = "watch.tf"
    openai_secret_arn = "arn:aws:secretsmanager:us-east-1:000000000000:secret:pjt03-course-editorial/openai-api-key-ABCdef"
    gemini_secret_arn = "arn:aws:secretsmanager:us-east-1:000000000000:secret:pjt03-course-editorial/gemini-api-key-ABCdef"
  }
  assert {
    condition = (
      length(aws_scheduler_schedule.watch) == 2 &&
      alltrue([for task in aws_scheduler_schedule.watch :
        task.state == "ENABLED" && task.end_date == local.watch_stop
      ])
    )
    error_message = "Only the active daily grant may enable both monitoring schedules."
  }
}

run "saved_queries_without_watch" {
  command = plan
  variables { save_log_queries = true }
  assert {
    condition = (
      length(aws_cloudwatch_query_definition.operations) == 3 &&
      length(aws_cloudwatch_query_definition.operations["failures"].log_group_names) == 2 &&
      one(aws_cloudwatch_query_definition.operations["fetch"].log_group_names) == "/aws/lambda/pjt03-course-operations-job" &&
      alltrue([for q in aws_cloudwatch_query_definition.operations :
        strcontains(q.query_string, "stats count(*)") && !strcontains(q.query_string, "@message")
      ])
    )
    error_message = "Save only aggregate queries scoped to existing worker logs."
  }
}

run "saved_queries_with_watch" {
  command = plan
  variables {
    save_log_queries = true
    watch_zip_path   = "watch.tf"
  }
  assert {
    condition = (
      length(aws_cloudwatch_query_definition.operations) == 4 &&
      one(aws_cloudwatch_query_definition.operations["delivery"].log_group_names) == "/aws/lambda/pjt03-course-operations-watch"
    )
    error_message = "Only include the monitor query with its dedicated log group."
  }
}

run "independent_preflight" {
  command = plan
  override_resource {
    target          = aws_dynamodb_table.early[0]
    values          = { arn = "arn:aws:dynamodb:us-east-1:000000000000:table/pjt03-course-operations-early" }
    override_during = plan
  }
  variables {
    deadline_check = {
      zip_path = "preflight.py"
      until    = "2027-02-22T15:00:00Z"
      slots    = ["start", "h72", "h24", "h1"]
    }
  }
  assert {
    condition = (
      length(local.inspect_reads) == 0 &&
      length(jsondecode(aws_iam_role_policy.preflight[0].policy).Statement) == 1 &&
      aws_lambda_function.preflight[0].environment[0].variables.SLOTS == "[]" &&
      aws_lambda_function.preflight[0].handler == "preflight.handler" &&
      aws_lambda_function_event_invoke_config.preflight[0].maximum_retry_attempts == 0 &&
      length(aws_scheduler_schedule.preflight) == 4 &&
      aws_scheduler_schedule.preflight["start"].schedule_expression == "at(2027-02-06T09:00:00)" &&
      aws_scheduler_schedule.preflight["h72"].schedule_expression == "at(2027-02-19T15:00:00)" &&
      aws_scheduler_schedule.preflight["h24"].schedule_expression == "at(2027-02-21T15:00:00)" &&
      aws_scheduler_schedule.preflight["h1"].schedule_expression == "at(2027-02-22T14:00:00)" &&
      alltrue([for task in aws_scheduler_schedule.preflight : (
        task.state == "DISABLED" && task.schedule_expression_timezone == "UTC" &&
        task.flexible_time_window[0].mode == "OFF" &&
        task.target[0].arn == aws_lambda_function.preflight[0].arn &&
        task.target[0].role_arn == aws_iam_role.preflight_clock[0].arn &&
        task.target[0].retry_policy[0].maximum_retry_attempts == 0 &&
        jsondecode(task.target[0].input).scheduled_at == "<aws.scheduler.scheduled-time>"
      )])
    )
    error_message = "Do not grant reads or activate schedules when preparing the inspection."
  }
  assert {
    condition = (
      length(local.inspect_windows) == 4 && alltrue([for statement in local.inspect_windows : (
        statement.Action == "dynamodb:GetItem" && endswith(statement.Resource, ":table/pjt03-course-operations-early") &&
        contains(values(local.inspect_slots), statement.Condition.DateGreaterThanEquals["aws:CurrentTime"]) &&
        statement.Condition.DateLessThan["aws:CurrentTime"] == timeadd(statement.Condition.DateGreaterThanEquals["aws:CurrentTime"], "3m") &&
        one(statement.Condition["ForAllValues:StringEquals"]["dynamodb:LeadingKeys"]) == "DAILY#SETUP" &&
        toset(statement.Condition["ForAllValues:StringEquals"]["dynamodb:Attributes"]) == toset(["pk", "sk", "purpose", "grant", "until", "paused", "revoked"]) &&
        statement.Condition.Null["dynamodb:LeadingKeys"] == "false" &&
        statement.Condition.Null["dynamodb:Attributes"] == "false"
      )])
    )
    error_message = "One time-limited projection per slot, never an entire table or day."
  }
}

run "preflight_beyond_deployment" {
  command = plan
  variables {
    deadline_check = { zip_path = "preflight.py", until = "2027-02-26T15:01:00Z", slots = ["h1"] }
  }
  expect_failures = [var.deadline_check]
}

run "preflight_excludes_owner" {
  command = plan
  variables {
    deadline_check = { zip_path = "preflight.py", until = "2027-01-10T15:00:00Z", slots = ["h1"] }
  }
  expect_failures = [var.deadline_check]
}

run "preflight_unknown_slot" {
  command = plan
  variables {
    deadline_check = { zip_path = "preflight.py", until = "2027-02-22T15:00:00Z", slots = ["other"] }
  }
  expect_failures = [var.deadline_check]
}

# Never make an expired slot a valid plan, even in the provider mock.
run "preflight_activation" {
  command = plan
  variables {
    deadline_check = {
      zip_path = "preflight.py"
      until    = "2027-02-22T15:00:00Z"
      slots    = ["start", "h72", "h24", "h1"]
      enabled  = timecmp(timestamp(), "2027-02-06T08:45:00Z") < 0
    }
  }
  assert {
    condition = (
      length(jsondecode(aws_iam_role_policy.preflight[0].policy).Statement) == (var.deadline_check.enabled ? 5 : 1) &&
      length(jsondecode(aws_lambda_function.preflight[0].environment[0].variables.SLOTS)) == (var.deadline_check.enabled ? 4 : 0) &&
      alltrue([for task in aws_scheduler_schedule.preflight : task.state == (var.deadline_check.enabled ? "ENABLED" : "DISABLED")]) &&
      alltrue([for task in aws_scheduler_schedule.job : task.state == "DISABLED"])
    )
    error_message = "Only the explicit inspection opt-in can enable its four slots. It must not enable editing."
  }
}
