# No provider credentials, no user invitations, no actual archive or schedule.
mock_provider "aws" {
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

run "default_disabled" {
  command = plan
  assert {
    condition = (
      aws_dynamodb_table.operations.name == "pjt03-course-operations" &&
      length(aws_dynamodb_table.early) == 1 &&
      aws_dynamodb_table.operations.ttl[0].attribute_name == "expires_at" &&
      aws_dynamodb_table.operations.ttl[0].enabled &&
      length(aws_lambda_function.editor) == 0 &&
      length(aws_cloudwatch_log_group.editor) == 0 &&
      length(aws_lambda_function.runtime) == 4 &&
      aws_lambda_function.runtime["job"].environment[0].variables["SEARCH_SECRET_ARN"] == "" &&
      aws_lambda_function.runtime["job"].environment[0].variables["LIVE_ENABLED"] == "false" &&
      aws_lambda_function.runtime["job"].environment[0].variables["GEMINI_SECRET_ARN"] == "" &&
      aws_lambda_function.runtime["job"].environment[0].variables["OPENAI_SECRET_ARN"] == "" &&
      alltrue([for name in ["web", "admin", "morning"] :
        length([for k in keys(local.runtime_environment[name]) : k if endswith(k, "_SECRET_ARN")]) == 0
      ]) &&
      alltrue([for name in ["web", "admin"] : local.runtime_environment[name]["OWNER_SUB"] == ""]) &&
      length(local.runtime_access.job) == 1 &&
      !contains(local.runtime_access.job[0].Action, "dynamodb:Scan") &&
      !contains(local.runtime_access.admin[0].Action, "dynamodb:Scan") &&
      toset(local.runtime_access.web[1].Condition["ForAllValues:StringEquals"]["dynamodb:LeadingKeys"]) == toset(["DAILY#OP", "DAILY#STATS", "DAILY#TRIAL_PROGRESS"])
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
      length(aws_scheduler_schedule.job) == 3 &&
      aws_lambda_function_event_invoke_config.morning[0].maximum_retry_attempts == 0 &&
      aws_lambda_function_event_invoke_config.morning[0].maximum_event_age_in_seconds == 60 &&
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

run "isolated_early" {
  command = plan
  variables {
    early     = true
    owner_sub = "00000000-0000-0000-0000-000000000000"
  }
  assert {
    condition = (
      aws_dynamodb_table.operations.name == "pjt03-course-operations" &&
      aws_dynamodb_table.early[0].name == "pjt03-course-operations-early" &&
      length(aws_lambda_function.runtime) == 3 &&
      length(aws_iam_role.morning_scheduler) == 0 &&
      length(aws_lambda_function_event_invoke_config.morning) == 0 &&
      local.publisher == "job" &&
      !contains(keys(local.runtime_environment.job), "SEARCH_SECRET_ARN") &&
      alltrue([for target in values(local.targets) : target == "job"]) &&
      aws_dynamodb_table.early[0].ttl[0].attribute_name == "expires_at" &&
      aws_dynamodb_table.early[0].ttl[0].enabled &&
      alltrue([for fn in aws_lambda_function.runtime : (
        fn.environment[0].variables["TABLE"] == "pjt03-course-operations-early" &&
        fn.environment[0].variables["PURPOSE"] == "early" &&
        fn.environment[0].variables["UNTIL"] == "2026-12-27T15:00:00Z"
      )]) &&
      length(local.runtime_access.admin) == 2 &&
      toset(local.runtime_access.admin[1].Action) == toset(["dynamodb:GetItem", "dynamodb:PutItem"]) &&
      toset(local.runtime_access.admin[1].Condition["ForAllValues:StringEquals"]["dynamodb:LeadingKeys"]) == toset(["DEV_PREVIEW"]) &&
      length(local.runtime_access.web) == 5 &&
      toset(local.runtime_access.web[3].Action) == toset(["dynamodb:GetItem", "dynamodb:Query", "dynamodb:ConditionCheckItem"]) &&
      toset(local.runtime_access.web[3].Condition["ForAllValues:StringLike"]["dynamodb:LeadingKeys"]) == toset([for k in ["SETUP", "CONTROL", "NEWS", "ISSUE", "OP", "STATS"] : "SIM#????????????????????????????????#${k}"]) &&
      one(local.runtime_access.web[4].Action) == "dynamodb:PutItem" &&
      toset(local.runtime_access.web[4].Condition["ForAllValues:StringLike"]["dynamodb:LeadingKeys"]) == toset(["SIM#????????????????????????????????#OP", "SIM#????????????????????????????????#STATS"]) &&
      local.runtime_access.web[2].Action == "dynamodb:GetItem" &&
      one(local.runtime_access.web[2].Condition["ForAllValues:StringEquals"]["dynamodb:LeadingKeys"]) == "OWNER_PRODUCTS" &&
      local.runtime_access.admin[1].Condition.Null["dynamodb:LeadingKeys"] == "false" &&
      local.runtime_access.admin[1].Condition.DateLessThan["aws:CurrentTime"] == "2026-12-27T15:00:00Z" &&
      local.secret_window.DateGreaterThanEquals["aws:CurrentTime"] == "2026-12-16T05:30:00Z" &&
      local.secret_window.DateLessThan["aws:CurrentTime"] == "2026-12-27T15:00:00Z" &&
      length(local.runtime_access.job) == 3 &&
      local.decision_projection.StringEquals["dynamodb:Select"] == "SPECIFIC_ATTRIBUTES" &&
      local.decision_projection.Null["dynamodb:Attributes"] == "false" &&
      toset(local.decision_projection["ForAllValues:StringEquals"]["dynamodb:Attributes"]) == toset(["pk", "sk", "revision"])
    )
    error_message = "Isolate early data and bound legacy preview and model permissions."
  }
  assert {
    condition = (
      length(aws_scheduler_schedule.job) == 3 &&
      aws_scheduler_schedule.job["ticks"].schedule_expression == "cron(3,18,33,48 0-6,18-23 * * ? *)" &&
      aws_scheduler_schedule.job["evening"].schedule_expression == "cron(0,15,30,45 16-17 * * ? *)" &&
      aws_scheduler_schedule.job["catchup"].schedule_expression == "cron(0,5,10,15 7 * * ? *)" &&
      alltrue([for job in aws_scheduler_schedule.job : (
        job.state == "DISABLED" &&
        job.start_date == null &&
        job.end_date == "2026-12-27T15:00:00Z" &&
        job.schedule_expression_timezone == "Asia/Tokyo" &&
        job.target[0].retry_policy[0].maximum_retry_attempts == 0
      )])
    )
    error_message = "Early collection must stay off until opted in, with no overlap with cs.CL requests."
  }
  assert {
    condition = [
      for stmt in local.runtime_access.job : jsonencode(stmt.Condition)
      if contains([for action in flatten([stmt.Action]) : lower(action)], "dynamodb:scan")
    ] == [jsonencode(merge(local.deadline, local.decision_projection))]
    error_message = "Every owner Scan must have the restricted projection and its own time window."
  }
  assert {
    condition = alltrue([for action in flatten(local.runtime_access.job[*].Action) :
      !strcontains(action, "*") && !strcontains(action, "?")
    ])
    error_message = "List job actions explicitly so wildcards cannot bypass Scan restrictions."
  }
}

run "retain_early_after_switch" {
  command = plan
  variables { keep_early = true }
  assert {
    condition = (
      length(aws_dynamodb_table.early) == 1 &&
      length(local.runtime_access.admin) == 1 &&
      local.runtime_access.admin[0].Condition["ForAllValues:StringLike"]["dynamodb:LeadingKeys"] == "DAILY#*" &&
      length(local.runtime_access.web) == 2 &&
      length(aws_scheduler_schedule.job) == 3 &&
      alltrue([for fn in aws_lambda_function.runtime : (
        fn.environment[0].variables["PURPOSE"] == "daily" &&
        fn.environment[0].variables["TABLE"] == "pjt03-course-operations-early"
      )])
    )
    error_message = "Retaining the early table must not reroute normal traffic."
  }
}

run "separate_owner_bundle" {
  command = plan
  variables {
    early          = true
    owner_sub      = "00000000-0000-0000-0000-000000000000"
    owner_zip_path = "runtime.tf"
    manual_enabled = true
  }
  assert {
    condition = (
      aws_lambda_function.runtime["job"].filename == var.zip_path &&
      alltrue([for k in ["web", "admin"] : aws_lambda_function.runtime[k].filename == var.owner_zip_path])
    )
    error_message = "Owner feature builds must not replace the scheduled worker."
  }
}

run "early_without_owner" {
  command = plan
  variables { early = true }
  expect_failures = [aws_dynamodb_table.early]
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

run "course_deadline_is_only_a_ceiling" {
  command = plan
  variables { until = "2027-03-01T03:00:00Z" }
  assert {
    condition = (
      local.stop == "2027-03-01T03:00:00Z" &&
      local.watch_start == "2027-02-07T09:00:00Z" &&
      local.search_stop == "2027-02-20T21:45:00Z" &&
      local.watch_stop == "2027-02-20T22:21:00Z" &&
      alltrue([for role in ["web", "admin"] : length(local.manual_access[role]) == 0]) &&
      !local.search_active && !var.enabled
    )
    error_message = "The submission deadline cannot extend search, watch or owner access."
  }
}

run "manual_does_not_extend_the_december_grants" {
  command = plan
  variables {
    early          = true
    owner_sub      = "00000000-0000-0000-0000-000000000000"
    manual_enabled = true
    until          = "2027-03-01T03:00:00Z"
  }
  assert {
    condition = (
      local.stop == "2026-12-27T15:00:00Z" &&
      local.secret_window.DateLessThan["aws:CurrentTime"] == local.stop &&
      alltrue([for entry in concat(local.runtime_access.web, local.runtime_access.admin, local.runtime_access.job) :
        entry.Condition.DateLessThan["aws:CurrentTime"] == local.stop
      ])
    )
    error_message = "The December schedule, secrets and ordinary grants keep their own deadline."
  }
}

run "outside_course" {
  command = plan
  variables { until = "2027-03-01T03:00:01Z" }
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
  expect_failures = [aws_dynamodb_table.operations, aws_dynamodb_table.early]
}

run "daily_split" {
  # Use synthesized ARNs from the mock provider to inspect the final IAM JSON.
  command = apply
  override_resource {
    target = aws_iam_role.runtime["morning"]
    values = { arn = "arn:aws:iam::000000000000:role/test-morning" }
  }
  override_resource {
    target = aws_iam_role.morning_scheduler[0]
    values = { arn = "arn:aws:iam::000000000000:role/test-morning-scheduler" }
  }
  override_resource {
    target = aws_lambda_function.runtime["morning"]
    values = { arn = "arn:aws:lambda:us-east-1:000000000000:function:test-morning" }
  }
  variables {
    enabled           = true
    owner_sub         = "00000000-0000-0000-0000-000000000000"
    openai_secret_arn = "arn:aws:secretsmanager:us-east-1:000000000000:secret:pjt03-course-editorial/openai-api-key-ABCdef"
    gemini_secret_arn = "arn:aws:secretsmanager:us-east-1:000000000000:secret:pjt03-course-editorial/gemini-api-key-ABCdef"
    search_secret_arn = "arn:aws:secretsmanager:us-east-1:000000000000:secret:pjt03-course-editorial/search-api-key-ABCdef"
  }
  assert {
    condition = (
      aws_lambda_function.runtime["morning"].timeout == 120 &&
      aws_lambda_function.runtime["job"].timeout == 720 &&
      aws_lambda_function.runtime["morning"].handler == "bootstrap.morning" &&
      aws_lambda_function.runtime["morning"].role != aws_lambda_function.runtime["job"].role &&
      aws_lambda_function.runtime["web"].environment[0].variables["PROBE_ROLE"] == aws_iam_role.runtime["morning"].name &&
      aws_lambda_function.runtime["job"].environment[0].variables["SEARCH_SECRET_ARN"] == "" &&
      length(local.runtime_access.job) == 2 &&
      !strcontains(aws_iam_role_policy.runtime["job"].policy, var.search_secret_arn) &&
      !strcontains(aws_iam_role_policy.runtime["job"].policy, "execute-api:Invoke") &&
      strcontains(aws_iam_role_policy.runtime["morning"].policy, "execute-api:Invoke") &&
      jsondecode(aws_iam_role_policy.runtime["morning"].policy).Statement[2].Effect == "Deny" &&
      toset(jsondecode(aws_iam_role_policy.runtime["morning"].policy).Statement[2].Action) == toset(["secretsmanager:GetSecretValue", "secretsmanager:BatchGetSecretValue", "lambda:InvokeFunction"])
    )
    error_message = "Daily publishing needs only the probe and storage, with secret reads and function invocation denied. An ARN alone must not enable search."
  }
  assert {
    condition = (
      length(jsondecode(aws_iam_role_policy.runtime["web"].policy).Statement) == 3 &&
      anytrue([for rule in jsondecode(aws_iam_role_policy.runtime["web"].policy).Statement :
        toset(rule.Action) == toset(["logs:CreateLogStream", "logs:PutLogEvents"])
      ]) &&
      { for rule in jsondecode(aws_iam_role_policy.runtime["web"].policy).Statement :
        join(",", sort(rule.Action)) => toset(rule.Condition["ForAllValues:StringEquals"]["dynamodb:LeadingKeys"])
        if try(rule.Resource == local.database && rule.Effect == "Allow" &&
          rule.Condition.Null["dynamodb:LeadingKeys"] == "false" &&
        rule.Condition.DateLessThan["aws:CurrentTime"] == local.stop, false)
        } == {
        "dynamodb:ConditionCheckItem,dynamodb:GetItem,dynamodb:Query" = toset(["DAILY#SETUP", "DAILY#CONTROL", "DAILY#NEWS", "DAILY#ISSUE", "DAILY#TRIAL", "DAILY#TRIAL_PROGRESS", "DAILY#OP", "DAILY#STATS"])
        "dynamodb:DeleteItem,dynamodb:PutItem,dynamodb:UpdateItem"    = toset(["DAILY#OP", "DAILY#STATS", "DAILY#TRIAL_PROGRESS"])
      }
    )
    error_message = "The daily reader must not gain access to the owner's ledger or write editorial records."
  }
  assert {
    condition = (
      length(jsondecode(aws_iam_role_policy.runtime["morning"].policy).Statement) == 7 &&
      { for rule in jsondecode(aws_iam_role_policy.runtime["morning"].policy).Statement :
        rule.Action => toset(rule.Condition["ForAllValues:StringEquals"]["dynamodb:LeadingKeys"])
        if try(rule.Resource == local.database && rule.Effect == "Allow" &&
          rule.Condition.Null["dynamodb:LeadingKeys"] == "false" &&
        rule.Condition.DateLessThan["aws:CurrentTime"] == local.stop, false)
        } == {
        "dynamodb:GetItem"            = toset(["DAILY#SETUP", "DAILY#CONTROL", "DAILY#SCHEDULED", "DAILY#NEWS", "DAILY#NIGHT", "DAILY#ISSUE", "DAILY#WEB_CHECK", "DAILY#MONITOR"])
        "dynamodb:Query"              = toset(["DAILY#NEWS"])
        "dynamodb:ConditionCheckItem" = toset(["DAILY#SETUP"])
        "dynamodb:PutItem"            = toset(["DAILY#SCHEDULED", "DAILY#NEWS", "DAILY#ISSUE", "DAILY#WEB_CHECK", "DAILY#MONITOR"])
      }
    )
    error_message = "Morning must not scan, access budgets, edit permissions or write to SETUP, CONTROL or NIGHT."
  }
  assert {
    condition = (
      aws_scheduler_schedule.job["ticks"].schedule_expression == "cron(0,15,30,45 0-6,18-23 * * ? *)" &&
      aws_scheduler_schedule.job["ticks"].target[0].arn == aws_lambda_function.runtime["job"].arn &&
      aws_scheduler_schedule.job["ticks"].target[0].role_arn == aws_iam_role.scheduler.arn &&
      aws_scheduler_schedule.job["ticks"].group_name == aws_scheduler_schedule_group.job.name &&
      aws_scheduler_schedule_group.job.name != aws_scheduler_schedule_group.morning[0].name &&
      aws_iam_role.scheduler.arn != aws_iam_role.morning_scheduler[0].arn &&
      aws_lambda_function.runtime["job"].arn != aws_lambda_function.runtime["morning"].arn &&
      aws_iam_role_policy.scheduler.role == aws_iam_role.scheduler.name &&
      one(jsondecode(aws_iam_role_policy.scheduler.policy).Statement) == {
        Effect = "Allow", Action = "lambda:InvokeFunction", Resource = aws_lambda_function.runtime["job"].arn
      } &&
      aws_scheduler_schedule.job["morning"].schedule_expression == "cron(0,15,30,45 7-17 * * ? *)" &&
      aws_scheduler_schedule.job["catchup"].schedule_expression == "cron(5,10 7 * * ? *)" &&
      alltrue([for name in ["morning", "catchup"] : (
        aws_scheduler_schedule.job[name].target[0].arn == aws_lambda_function.runtime["morning"].arn &&
        aws_scheduler_schedule.job[name].target[0].role_arn == aws_iam_role.morning_scheduler[0].arn &&
        aws_scheduler_schedule.job[name].group_name == aws_scheduler_schedule_group.morning[0].name
      )]) &&
      aws_iam_role_policy.morning_scheduler[0].role == aws_iam_role.morning_scheduler[0].name &&
      one(jsondecode(aws_iam_role_policy.morning_scheduler[0].policy).Statement) == {
        Effect = "Allow", Action = "lambda:InvokeFunction", Resource = aws_lambda_function.runtime["morning"].arn
      } &&
      jsondecode(aws_iam_role.morning_scheduler[0].assume_role_policy).Statement[0].Condition.StringEquals["aws:SourceArn"] == aws_scheduler_schedule_group.morning[0].arn &&
      jsondecode(aws_iam_role.scheduler.assume_role_policy).Statement[0].Condition.StringEquals["aws:SourceArn"] == aws_scheduler_schedule_group.job.arn
    )
    error_message = "Morning and catch-up schedules must use their own group, scheduler role and target."
  }
}

run "explicit_daily_search" {
  command = plan
  variables {
    enabled           = true
    search_enabled    = true
    owner_sub         = "00000000-0000-0000-0000-000000000000"
    openai_secret_arn = "arn:aws:secretsmanager:us-east-1:000000000000:secret:pjt03-course-editorial/openai-api-key-ABCdef"
    gemini_secret_arn = "arn:aws:secretsmanager:us-east-1:000000000000:secret:pjt03-course-editorial/gemini-api-key-ABCdef"
    search_secret_arn = "arn:aws:secretsmanager:us-east-1:000000000000:secret:pjt03-course-editorial/search-api-key-ABCdef"
  }
  assert {
    condition = (
      length(local.runtime_access.job) == 3 &&
      local.runtime_access.job[2].Action == "secretsmanager:GetSecretValue" &&
      one(local.runtime_access.job[2].Resource) == var.search_secret_arn &&
      local.runtime_access.job[2].Condition.ArnEquals["lambda:SourceFunctionArn"] == "arn:aws:lambda:us-east-1:000000000000:function:pjt03-course-operations-job" &&
      local.runtime_access.job[2].Condition.StringEquals["secretsmanager:VersionStage"] == "AWSCURRENT" &&
      local.runtime_access.job[2].Condition.DateGreaterThanEquals["aws:CurrentTime"] == "2027-02-07T09:00:00Z" &&
      local.runtime_access.job[2].Condition.DateLessThan["aws:CurrentTime"] == "2027-02-20T21:45:00Z" &&
      aws_lambda_function.runtime["job"].environment[0].variables["SEARCH_SECRET_ARN"] == var.search_secret_arn &&
      alltrue([for name in ["web", "admin", "morning"] : !contains(keys(local.runtime_environment[name]), "SEARCH_SECRET_ARN")])
    )
    error_message = "Search is limited to the editing role, the designated key and the 14 daily batches."
  }
}

run "no_search_during_early" {
  command = plan
  variables {
    early             = true
    owner_sub         = "00000000-0000-0000-0000-000000000000"
    search_enabled    = true
    search_secret_arn = "arn:aws:secretsmanager:us-east-1:000000000000:secret:pjt03-course-editorial/search-api-key-ABCdef"
  }
  expect_failures = [var.search_enabled]
}

run "no_search_without_secret" {
  command = plan
  variables { search_enabled = true }
  expect_failures = [var.search_enabled]
}

run "no_editorial_key_reuse" {
  command = plan
  variables { search_secret_arn = "arn:aws:secretsmanager:us-east-1:000000000000:secret:pjt03-course-editorial/openai-api-key-ABCdef" }
  expect_failures = [var.search_secret_arn]
}

run "disabled_daily_search" {
  command = plan
  variables {
    enabled           = false
    search_enabled    = true
    search_secret_arn = "arn:aws:secretsmanager:us-east-1:000000000000:secret:pjt03-course-editorial/search-api-key-ABCdef"
  }
  assert {
    condition = (
      length(local.runtime_access.job) == 1 &&
      local.runtime_environment.job["SEARCH_SECRET_ARN"] == "" &&
      alltrue([for s in aws_scheduler_schedule.job : s.state == "DISABLED"])
    )
    error_message = "Disabling scheduled jobs must also remove search access."
  }
}

run "foreign_search_secret" {
  command = plan
  variables { search_secret_arn = "arn:aws:secretsmanager:us-east-1:111111111111:secret:pjt03-course-editorial/search-api-key-ABCdef" }
  expect_failures = [var.search_secret_arn]
}

# The December grant expired. Even a complete opt-in must fail closed.
run "reject_expired_owner_discovery_opt_in" {
  command = plan
  variables {
    owner_discovery   = true
    enabled           = true
    early             = true
    owner_sub         = "00000000-0000-0000-0000-000000000000"
    search_enabled    = true
    openai_secret_arn = "arn:aws:secretsmanager:us-east-1:000000000000:secret:pjt03-course-editorial/openai-api-key-ABCdef"
    gemini_secret_arn = "arn:aws:secretsmanager:us-east-1:000000000000:secret:pjt03-course-editorial/gemini-api-key-ABCdef"
    search_secret_arn = "arn:aws:secretsmanager:us-east-1:000000000000:secret:pjt03-course-editorial/search-api-key-ABCdef"
  }
  expect_failures = [aws_dynamodb_table.operations]
}

run "disabled_owner_discovery_opt_in" {
  command = plan
  variables {
    owner_discovery   = true
    enabled           = false
    early             = true
    owner_sub         = "00000000-0000-0000-0000-000000000000"
    search_enabled    = true
    openai_secret_arn = "arn:aws:secretsmanager:us-east-1:000000000000:secret:pjt03-course-editorial/openai-api-key-ABCdef"
    gemini_secret_arn = "arn:aws:secretsmanager:us-east-1:000000000000:secret:pjt03-course-editorial/gemini-api-key-ABCdef"
    search_secret_arn = "arn:aws:secretsmanager:us-east-1:000000000000:secret:pjt03-course-editorial/search-api-key-ABCdef"
  }
  assert {
    condition = (
      !local.search_active && local.search_stop == local.stop &&
      alltrue([for fn in aws_lambda_function.runtime :
        !contains(keys(fn.environment[0].variables), "SEARCH_SECRET_ARN")
      ]) &&
      alltrue([for stmt in local.runtime_access.job :
        !contains(flatten([stmt.Action]), "secretsmanager:GetSecretValue")
      ])
    )
    error_message = "The retired owner job must have no search or editorial key access."
  }
  assert {
    condition = [
      for stmt in local.runtime_access.job : jsonencode(stmt.Condition)
      if contains([for action in flatten([stmt.Action]) : lower(action)], "dynamodb:scan")
    ] == [jsonencode(merge(local.deadline, local.decision_projection))]
    error_message = "Every owner Scan must have the restricted projection and its own time window."
  }
  assert {
    condition = alltrue([for action in flatten(local.runtime_access.job[*].Action) :
      !strcontains(action, "*") && !strcontains(action, "?")
    ])
    error_message = "List job actions explicitly so wildcards cannot bypass Scan restrictions."
  }
}

run "private_index_job_only" {
  command = plan
  variables {
    course_index_layer_arn = "arn:aws:lambda:us-east-1:000000000000:layer:pjt03-course-index:3"
  }
  assert {
    condition = alltrue([for name, fn in aws_lambda_function.runtime :
      name == "job" ? (one(fn.layers) == var.course_index_layer_arn && fn.environment[0].variables["PJT03_COURSE_INDEX"] == "enabled") :
      (length(fn.layers) == 0 && !contains(keys(fn.environment[0].variables), "PJT03_COURSE_INDEX"))
    ])
    error_message = "The private index must be isolated from web, admin and morning."
  }
}

run "reject_external_course_index" {
  command = plan
  variables {
    course_index_layer_arn = "arn:aws:lambda:us-east-1:111111111111:layer:pjt03-course-index:3"
  }
  expect_failures = [var.course_index_layer_arn]
}

run "cleanup_after_early_stop" {
  command = plan
  variables {
    owner_sub     = "00000000-0000-0000-0000-000000000000"
    early         = true
    cleanup_start = "2026-12-27T16:00:00Z"
  }
  assert {
    condition = (
      local.runtime_access.job[0].Condition.DateLessThan["aws:CurrentTime"] == local.early_stop &&
      length(local.cleanup_access) == 6 &&
      alltrue([for stmt in local.cleanup_access : (
        stmt.Condition.DateGreaterThanEquals["aws:CurrentTime"] == var.cleanup_start &&
        stmt.Condition.DateLessThan["aws:CurrentTime"] == "2026-12-27T17:00:00Z" &&
        startswith(stmt.Action, "dynamodb:")
      )]) &&
      length(local.runtime_access.job) == 9 &&
      one(local.cleanup_keys.PutItem) == "SETUP" &&
      one(local.cleanup_keys.UpdateItem) == "DECISION#*" &&
      !contains(local.cleanup_keys.DeleteItem, "SETUP") &&
      contains(local.cleanup_keys.DeleteItem, "INBOX#cs.IR")
    )
    error_message = "Limit legacy cleanup to scoped access for one hour without secret access."
  }
  assert {
    condition = sort([
      for stmt in local.runtime_access.job : jsonencode(stmt.Condition)
      if contains([for action in flatten([stmt.Action]) : lower(action)], "dynamodb:scan")
      ]) == sort([
      jsonencode(merge(local.deadline, local.decision_projection)),
      jsonencode(merge(local.cleanup_window, local.decision_projection)),
    ])
    error_message = "Every owner Scan must have the restricted projection and its own time window."
  }
  assert {
    condition = alltrue([for action in flatten(local.runtime_access.job[*].Action) :
      !strcontains(action, "*") && !strcontains(action, "?")
    ])
    error_message = "List job actions explicitly so wildcards cannot bypass Scan restrictions."
  }
}

run "cleanup_after_daily_stop" {
  command = plan
  variables {
    cleanup_start = "2027-02-26T15:00:00Z"
  }
  assert {
    condition = (
      local.runtime_access.job[0].Condition.DateLessThan["aws:CurrentTime"] == var.until &&
      length(local.runtime_access.job) == 6 &&
      alltrue([for stmt in local.cleanup_access : (
        stmt.Action != "dynamodb:Scan" &&
        stmt.Condition.DateLessThan["aws:CurrentTime"] == "2027-02-26T16:00:00Z" &&
        alltrue([for key in stmt.Condition["ForAllValues:StringLike"]["dynamodb:LeadingKeys"] : startswith(key, "DAILY#")])
      )]) &&
      contains(local.cleanup_keys.Query, "DECISION") &&
      contains(local.cleanup_keys.DeleteItem, "INBOX#cs.CL")
    )
    error_message = "Daily cleanup must never scan or touch owner data."
  }
}

run "reject_cleanup_before_stop" {
  command = plan
  variables {
    cleanup_start = "2027-02-26T14:59:59Z"
  }
  expect_failures = [var.cleanup_start]
}

run "reject_cleanup_with_live_job" {
  command = plan
  variables {
    enabled           = true
    owner_sub         = "00000000-0000-0000-0000-000000000000"
    cleanup_start     = "2027-02-26T15:00:00Z"
    openai_secret_arn = "arn:aws:secretsmanager:us-east-1:000000000000:secret:pjt03-course-editorial/openai-api-key-ABCdef"
    gemini_secret_arn = "arn:aws:secretsmanager:us-east-1:000000000000:secret:pjt03-course-editorial/gemini-api-key-ABCdef"
  }
  expect_failures = [var.cleanup_start]
}

run "manual_is_off_by_default" {
  command = plan
  variables {
    early     = true
    owner_sub = "00000000-0000-0000-0000-000000000000"
  }
  assert {
    condition = (
      alltrue([for fn in aws_lambda_function.runtime : !contains(keys(fn.environment[0].variables), "MANUAL_ENABLED")]) &&
      alltrue([for entries in values(local.manual_access) : length(entries) == 0])
    )
    error_message = "The manual run needs an explicit opt-in."
  }
}

run "manual_has_no_end_date_and_only_its_own_keys" {
  command = plan
  variables {
    early          = true
    owner_sub      = "00000000-0000-0000-0000-000000000000"
    manual_enabled = true
  }
  assert {
    condition = (
      !contains(keys(aws_lambda_function.runtime["job"].environment[0].variables), "MANUAL_ENABLED") &&
      alltrue([for fn in aws_lambda_function.runtime : !contains(keys(fn.environment[0].variables), "EDITORIAL_LEDGER_ID")]) &&
      local.manual_run == "SIM#????????????????????????????????#" &&
      alltrue([for name in ["web", "admin"] : aws_lambda_function.runtime[name].environment[0].variables["MANUAL_ENABLED"] == "true"]) &&
      toset(keys(local.manual_access)) == toset(["web", "admin"]) &&
      alltrue([for entry in flatten(values(local.manual_access)) : (
        entry.Condition.Null["dynamodb:LeadingKeys"] == "false" && (
          (
            toset(keys(entry.Condition)) == toset(["Null", "ForAllValues:StringLike"]) &&
            alltrue([for action in entry.Action : contains(["GetItem", "Query", "ConditionCheckItem", "PutItem"], trimprefix(action, "dynamodb:"))]) &&
            alltrue([for key in entry.Condition["ForAllValues:StringLike"]["dynamodb:LeadingKeys"] :
              startswith(key, local.manual_run) || (!contains(entry.Action, "dynamodb:PutItem") && contains(["MANUAL#*", "PROBE_DAY#*"], key))
            ])
          ) ||
          (
            toset(keys(entry.Condition)) == toset(["Null", "ForAllValues:StringLike", "ForAllValues:StringEquals"]) &&
            entry.Condition.Null["dynamodb:Attributes"] == "false" &&
            (
              (
                toset(entry.Action) == toset(["dynamodb:UpdateItem"]) &&
                entry.Condition["ForAllValues:StringLike"]["dynamodb:LeadingKeys"] == ["${local.manual_run}OWNER_SETUP"] &&
                toset(entry.Condition["ForAllValues:StringEquals"]["dynamodb:Attributes"]) == toset(["pk", "sk", "revision", "paused"])
              ) ||
              (
                toset(entry.Action) == toset(["dynamodb:PutItem"]) &&
                entry.Condition["ForAllValues:StringLike"]["dynamodb:LeadingKeys"] == ["${local.manual_run}CONTROL_AUDIT"] &&
                toset(entry.Condition["ForAllValues:StringEquals"]["dynamodb:Attributes"]) == toset(["pk", "sk", "revision", "enabled", "at"])
              )
            )
          )
        )
      )])
    )
    error_message = "The two HTTP roles can write only inside a run (with strict attribute scopes on OWNER_SETUP and CONTROL_AUDIT), never the current-run or cost rows."
  }
  assert {
    condition = (
      toset(flatten([for e in local.manual_scope.web : e.keys if contains(e.actions, "dynamodb:PutItem")])) == toset([for k in ["OP", "STATS"] : "${local.manual_run}${k}"]) &&
      !contains(flatten(local.manual_scope.web[*].keys), "PROBE_DAY#*") &&
      toset(local.manual_scope.admin[3].keys) == toset([for k in ["SETUP", "SOURCES", "DISCOVERY_BOARD", "NEWS", "REVIEW", "DECISION#*", "DECISION", "INSPECTION", "CACHE", "QA_HOLD", "QA_SCORE"] : "${local.manual_run}${k}"])
    )
    error_message = "The reader role writes only answers and usage, cannot read costs, and admin PutItem stays scoped to editable run partitions."
  }
}

run "manual_requires_an_owner" {
  command = plan
  variables {
    early          = true
    manual_enabled = true
  }
  expect_failures = [var.manual_enabled, aws_dynamodb_table.early]
}

run "manual_cannot_share_daily_functions" {
  command = plan
  variables {
    owner_sub      = "00000000-0000-0000-0000-000000000000"
    manual_enabled = true
  }
  expect_failures = [var.manual_enabled]
}

run "manual_editor_requires_permission" {
  command = plan
  variables {
    early           = true
    manual_enabled  = true
    owner_sub       = "00000000-0000-0000-0000-000000000000"
    editor_zip_path = "editor.tf"
  }
  expect_failures = [var.editor_zip_path]
}

run "private_manual_editor" {
  command = apply
  variables {
    early             = true
    manual_enabled    = true
    owner_sub         = "00000000-0000-0000-0000-000000000000"
    editor_zip_path   = "editor.tf"
    openai_secret_arn = "arn:aws:secretsmanager:us-east-1:000000000000:secret:pjt03-course-editorial/openai-api-key-ABCdef"
  }
  assert {
    condition = (
      aws_lambda_function.editor[0].handler == "bootstrap.editor" &&
      aws_lambda_function_event_invoke_config.editor[0].maximum_retry_attempts == 0 &&
      length(aws_cloudwatch_log_group.editor) == 1 &&
      aws_cloudwatch_log_group.editor[0].name == "/aws/lambda/pjt03-course-operations-editor" &&
      aws_cloudwatch_log_group.editor[0].retention_in_days == 7 &&
      try(
        one([
          for rule in jsondecode(aws_iam_role_policy.editor[0].policy).Statement : {
            effect   = rule.Effect
            actions  = toset(rule.Action)
            resource = rule.Resource
          } if try(toset(rule.Action) == toset(["logs:CreateLogStream", "logs:PutLogEvents"]), false)
          ]) == {
          effect   = "Allow"
          actions  = toset(["logs:CreateLogStream", "logs:PutLogEvents"])
          resource = "${aws_cloudwatch_log_group.editor[0].arn}:log-stream:*"
        },
        false
      ) &&
      aws_lambda_function.editor[0].environment[0].variables["LIVE_ENABLED"] == "false" &&
      !contains(keys(aws_lambda_function.editor[0].environment[0].variables), "EDITORIAL_LEDGER_ID") &&
      aws_lambda_function.runtime["job"].environment[0].variables["OPENAI_SECRET_ARN"] == "" &&
      local.editor_secret.Condition.StringEquals["secretsmanager:VersionStage"] == "AWSCURRENT" &&
      endswith(local.editor_secret.Condition.ArnEquals["lambda:SourceFunctionArn"], ":function:pjt03-course-operations-editor") &&
      toset(flatten([for e in local.manual_scope.editor : e.keys if contains(e.actions, "dynamodb:PutItem")])) == setunion(
        toset(["PROBE_DAY#????-??-??"]),
        toset([for k in ["NIGHT", "PROBE#*", "PROBE_PENDING", "PROBE_STOP", "CACHE", "NEWS", "REVIEW", "QA_HOLD", "DISCOVERY_BOARD"] : "${local.manual_run}${k}"])
      ) &&
      alltrue([for e in local.manual_scope.editor : alltrue([for k in e.keys :
        startswith(k, local.manual_run) || k == "PROBE_DAY#????-??-??" ||
        (k == "MANUAL#SETUP" && !contains(e.actions, "dynamodb:PutItem"))
      ])]) &&
      !strcontains(aws_iam_role_policy.runtime["web"].policy, "READ#") &&
      !strcontains(aws_iam_role_policy.runtime["admin"].policy, "READ#") &&
      !strcontains(aws_iam_role_policy.editor[0].policy, "READ#")
    )
    error_message = "The editor must stay isolated from the schedule, cannot grant itself permission, and unpinned roles must have no READ# grant."
  }
}

run "pinned_owner_ledger" {
  command = apply
  # The default mock gives every role the same ARN, hiding a miswired reader.
  override_resource {
    target = aws_iam_role.runtime["web"]
    values = { arn = "arn:aws:iam::000000000000:role/test-web" }
  }
  variables {
    early               = true
    manual_enabled      = true
    owner_sub           = "00000000-0000-0000-0000-000000000000"
    editorial_ledger_id = "0123456789abcdef0123456789abcdef"
    editor_zip_path     = "editor.tf"
    openai_secret_arn   = "arn:aws:secretsmanager:us-east-1:000000000000:secret:pjt03-course-editorial/openai-api-key-ABCdef"
  }
  assert {
    condition = (
      alltrue([for fn in [aws_lambda_function.runtime["web"], aws_lambda_function.runtime["admin"], aws_lambda_function.editor[0]] :
        lookup(fn.environment[0].variables, "EDITORIAL_LEDGER_ID", "") == var.editorial_ledger_id
      ]) &&
      !contains(keys(aws_lambda_function.runtime["job"].environment[0].variables), "EDITORIAL_LEDGER_ID") &&
      try(toset(one(jsondecode(aws_iam_role_policy.runtime["job"].policy).Statement).Action) == toset(["logs:CreateLogStream", "logs:PutLogEvents"]), false) &&
      alltrue([for role, p in aws_iam_role_policy.runtime :
        try(toset(one(jsondecode(p.policy).Statement).Action) == toset(["logs:CreateLogStream", "logs:PutLogEvents"]), false)
        if !contains(["web", "admin"], role)
      ]) &&
      alltrue([for job in aws_scheduler_schedule.job : job.state == "DISABLED"])
    )
    error_message = "Only the three owner functions may receive the pinned ledger. The former workers must retain only logging."
  }
  assert {
    condition = alltrue([for policy in [
      aws_iam_role_policy.runtime["web"].policy, aws_iam_role_policy.runtime["admin"].policy, aws_iam_role_policy.editor[0].policy
      ] : strcontains(policy, "SIM#${var.editorial_ledger_id}#") && alltrue([
        for rule in jsondecode(policy).Statement : try(
          rule.Resource == local.database && rule.Condition.Null["dynamodb:LeadingKeys"] == "false" && (
            try(alltrue([for key in rule.Condition["ForAllValues:StringLike"]["dynamodb:LeadingKeys"] :
              startswith(key, "SIM#${var.editorial_ledger_id}#") || contains(["MANUAL#SETUP", "PROBE_DAY#*", "PROBE_DAY#????-??-??"], key)
            ]), false) ||
            try(
              length(rule.Condition["ForAllValues:StringEquals"]["dynamodb:LeadingKeys"]) > 0 &&
              alltrue([for key in rule.Condition["ForAllValues:StringEquals"]["dynamodb:LeadingKeys"] :
                contains([
                  "SIM#${var.editorial_ledger_id}#OWNER_SETUP",
                  "SIM#${var.editorial_ledger_id}#CONTROL_AUDIT",
                  "READ#${var.editorial_ledger_id}#owner#STOP",
                  "READ#${var.editorial_ledger_id}#owner#ISSUE",
                  "READ#${var.editorial_ledger_id}#owner#NEWS",
                ], key)
              ]) &&
              !contains(keys(rule.Condition), "ForAllValues:StringLike"),
              false
            )
          ), false
        ) if rule.Action != "secretsmanager:GetSecretValue" && !try(toset(rule.Action) == toset(["logs:CreateLogStream", "logs:PutLogEvents"]), false)
      ])
    ])
    error_message = "No owner role may retain an unscoped table grant, a wildcard across old ledgers, or any StringEquals key other than exact owner control or STOP/ISSUE/NEWS."
  }
  assert {
    condition = (
      length(aws_cloudwatch_log_group.editor) == 1 &&
      aws_cloudwatch_log_group.editor[0].name == "/aws/lambda/pjt03-course-operations-editor" &&
      aws_cloudwatch_log_group.editor[0].retention_in_days == 7 &&
      try(
        one([
          for rule in jsondecode(aws_iam_role_policy.editor[0].policy).Statement : {
            effect   = rule.Effect
            actions  = toset(rule.Action)
            resource = rule.Resource
            has_cond = contains(keys(rule), "Condition")
          } if try(toset(rule.Action) == toset(["logs:CreateLogStream", "logs:PutLogEvents"]), false)
          ]) == {
          effect   = "Allow"
          actions  = toset(["logs:CreateLogStream", "logs:PutLogEvents"])
          resource = "${aws_cloudwatch_log_group.editor[0].arn}:log-stream:*"
          has_cond = false
        },
        false
      ) &&
      length([
        for rule in jsondecode(aws_iam_role_policy.editor[0].policy).Statement : rule
        if anytrue([for a in flatten([rule.Action]) : startswith(a, "logs:")])
      ]) == 1
    )
    error_message = "Pinned editor must retain a 7-day log group and a single narrow log-stream policy."
  }
  assert {
    condition = (
      aws_apigatewayv2_route.http["ANY /api/admin/{proxy+}"].target == "integrations/${aws_apigatewayv2_integration.http["admin"].id}" &&
      alltrue([for path, route in aws_apigatewayv2_route.http :
        route.target == "integrations/${aws_apigatewayv2_integration.http["web"].id}" if path != "ANY /api/admin/{proxy+}"
      ]) &&
      alltrue([for role in ["web", "admin"] :
        aws_apigatewayv2_integration.http[role].integration_uri == aws_lambda_function.runtime[role].invoke_arn
      ])
    )
    error_message = "The owner APIs must call the current web and admin functions directly."
  }
  assert {
    condition = (
      aws_lambda_function.runtime["web"].handler == "bootstrap.web" &&
      aws_lambda_function.runtime["web"].role == aws_iam_role.runtime["web"].arn &&
      alltrue([for name, policy in aws_iam_role_policy.runtime : policy.role == aws_iam_role.runtime[name].name]) &&
      aws_iam_role_policy.editor[0].role == aws_iam_role.editor[0].name
    )
    error_message = "The web function must use the reader role, and each inline policy must stay on its own role."
  }
  # A ledger prefix alone would also permit editing articles. Check each action and key together.
  assert {
    condition = try(toset(flatten([
      for rule in jsondecode(aws_iam_role_policy.runtime["web"].policy).Statement : [
        for pair in setproduct(
          rule.Action,
          coalesce(
            try(rule.Condition["ForAllValues:StringLike"]["dynamodb:LeadingKeys"], null),
            try(rule.Condition["ForAllValues:StringEquals"]["dynamodb:LeadingKeys"], null)
          )
        ) : "${pair[0]} ${pair[1]}"
      ] if rule.Effect == "Allow" && toset(rule.Action) != toset(["logs:CreateLogStream", "logs:PutLogEvents"])
      ])) == toset(concat(
      ["dynamodb:GetItem MANUAL#SETUP", "dynamodb:ConditionCheckItem MANUAL#SETUP"],
      [
        "dynamodb:GetItem READ#${var.editorial_ledger_id}#owner#STOP",
        "dynamodb:ConditionCheckItem READ#${var.editorial_ledger_id}#owner#STOP",
      ],
      [for pair in setproduct(
        ["GetItem", "Query", "ConditionCheckItem"],
        ["ISSUE", "NEWS"]
      ) : "dynamodb:${pair[0]} READ#${var.editorial_ledger_id}#owner#${pair[1]}"],
      [for pair in setproduct(
        ["GetItem", "Query", "ConditionCheckItem"],
        ["OWNER_SETUP", "OWNER_CONTROL", "SETUP", "CONTROL", "NEWS", "ISSUE", "OP", "STATS"]
      ) : "dynamodb:${pair[0]} SIM#${var.editorial_ledger_id}#${pair[1]}"],
      [for key in ["OP", "STATS"] : "dynamodb:PutItem SIM#${var.editorial_ledger_id}#${key}"]
    )), false)
    error_message = "The pinned reader may write only receipts and usage, and may read only the listed owner keys plus exact STOP/ISSUE/NEWS."
  }
  # Editor may only GetItem on exact owner STOP (no ISSUE or NEWS access).
  assert {
    condition = try(
      one([
        for rule in jsondecode(aws_iam_role_policy.editor[0].policy).Statement : {
          effect    = rule.Effect
          resource  = rule.Resource
          actions   = toset(rule.Action)
          cond_keys = toset(keys(rule.Condition))
          null_keys = toset(keys(rule.Condition.Null))
          null_key  = rule.Condition.Null["dynamodb:LeadingKeys"]
          eq_keys   = toset(keys(rule.Condition["ForAllValues:StringEquals"]))
          keys      = rule.Condition["ForAllValues:StringEquals"]["dynamodb:LeadingKeys"]
          } if anytrue([for k in coalesce(
            try(rule.Condition["ForAllValues:StringEquals"]["dynamodb:LeadingKeys"], null),
            try(rule.Condition["ForAllValues:StringLike"]["dynamodb:LeadingKeys"], null),
            []
        ) : startswith(k, "READ#")])
        ]) == {
        effect    = "Allow"
        resource  = local.database
        actions   = toset(["dynamodb:GetItem"])
        cond_keys = toset(["Null", "ForAllValues:StringEquals"])
        null_keys = toset(["dynamodb:LeadingKeys"])
        null_key  = "false"
        eq_keys   = toset(["dynamodb:LeadingKeys"])
        keys      = ["READ#${var.editorial_ledger_id}#owner#STOP"]
      },
      false
    )
    error_message = "Pinned editor READ# access must match exact Allow GetItem on exact owner STOP only."
  }
  # Web READ# access must match exact Allow GetItem/ConditionCheckItem on STOP and GetItem/Query/ConditionCheckItem on ISSUE/NEWS (never writes).
  assert {
    condition = (
      try(length([
        for rule in jsondecode(aws_iam_role_policy.runtime["web"].policy).Statement : rule
        if anytrue([for k in coalesce(
          try(rule.Condition["ForAllValues:StringEquals"]["dynamodb:LeadingKeys"], null),
          try(rule.Condition["ForAllValues:StringLike"]["dynamodb:LeadingKeys"], null),
          []
        ) : startswith(k, "READ#")])
      ]) == 2, false) &&
      try(
        one([
          for rule in jsondecode(aws_iam_role_policy.runtime["web"].policy).Statement : {
            effect    = rule.Effect
            resource  = rule.Resource
            actions   = toset(rule.Action)
            cond_keys = toset(keys(rule.Condition))
            null_keys = toset(keys(rule.Condition.Null))
            null_key  = rule.Condition.Null["dynamodb:LeadingKeys"]
            eq_keys   = toset(keys(rule.Condition["ForAllValues:StringEquals"]))
            keys      = rule.Condition["ForAllValues:StringEquals"]["dynamodb:LeadingKeys"]
            } if !contains(rule.Action, "dynamodb:Query") && anytrue([for k in coalesce(
              try(rule.Condition["ForAllValues:StringEquals"]["dynamodb:LeadingKeys"], null),
              try(rule.Condition["ForAllValues:StringLike"]["dynamodb:LeadingKeys"], null),
              []
          ) : startswith(k, "READ#")])
          ]) == {
          effect    = "Allow"
          resource  = local.database
          actions   = toset(["dynamodb:GetItem", "dynamodb:ConditionCheckItem"])
          cond_keys = toset(["Null", "ForAllValues:StringEquals"])
          null_keys = toset(["dynamodb:LeadingKeys"])
          null_key  = "false"
          eq_keys   = toset(["dynamodb:LeadingKeys"])
          keys      = ["READ#${var.editorial_ledger_id}#owner#STOP"]
        },
        false
      ) &&
      try(
        one([
          for rule in jsondecode(aws_iam_role_policy.runtime["web"].policy).Statement : {
            effect    = rule.Effect
            resource  = rule.Resource
            actions   = toset(rule.Action)
            cond_keys = toset(keys(rule.Condition))
            null_keys = toset(keys(rule.Condition.Null))
            null_key  = rule.Condition.Null["dynamodb:LeadingKeys"]
            eq_keys   = toset(keys(rule.Condition["ForAllValues:StringEquals"]))
            keys      = toset(rule.Condition["ForAllValues:StringEquals"]["dynamodb:LeadingKeys"])
            } if contains(rule.Action, "dynamodb:Query") && anytrue([for k in coalesce(
              try(rule.Condition["ForAllValues:StringEquals"]["dynamodb:LeadingKeys"], null),
              try(rule.Condition["ForAllValues:StringLike"]["dynamodb:LeadingKeys"], null),
              []
          ) : startswith(k, "READ#")])
          ]) == {
          effect    = "Allow"
          resource  = local.database
          actions   = toset(["dynamodb:GetItem", "dynamodb:Query", "dynamodb:ConditionCheckItem"])
          cond_keys = toset(["Null", "ForAllValues:StringEquals"])
          null_keys = toset(["dynamodb:LeadingKeys"])
          null_key  = "false"
          eq_keys   = toset(["dynamodb:LeadingKeys"])
          keys      = toset(["READ#${var.editorial_ledger_id}#owner#ISSUE", "READ#${var.editorial_ledger_id}#owner#NEWS"])
        },
        false
      )
    )
    error_message = "Pinned web READ# statements must match exact Allow GetItem/ConditionCheckItem on STOP and GetItem/Query/ConditionCheckItem on ISSUE/NEWS."
  }
  # Admin READ# access must match exact STOP statements plus read-only GetItem/Query on ISSUE/NEWS (never writes ISSUE/NEWS).
  assert {
    condition = (
      try(length([
        for rule in jsondecode(aws_iam_role_policy.runtime["admin"].policy).Statement : rule
        if anytrue([for k in coalesce(
          try(rule.Condition["ForAllValues:StringEquals"]["dynamodb:LeadingKeys"], null),
          try(rule.Condition["ForAllValues:StringLike"]["dynamodb:LeadingKeys"], null),
          []
        ) : startswith(k, "READ#")])
      ]) == 3, false) &&
      try(
        one([
          for rule in jsondecode(aws_iam_role_policy.runtime["admin"].policy).Statement : {
            effect    = rule.Effect
            resource  = rule.Resource
            actions   = toset(rule.Action)
            cond_keys = toset(keys(rule.Condition))
            null_keys = toset(keys(rule.Condition.Null))
            null_key  = rule.Condition.Null["dynamodb:LeadingKeys"]
            eq_keys   = toset(keys(rule.Condition["ForAllValues:StringEquals"]))
            keys      = rule.Condition["ForAllValues:StringEquals"]["dynamodb:LeadingKeys"]
            } if contains(rule.Action, "dynamodb:ConditionCheckItem") && anytrue([for k in coalesce(
              try(rule.Condition["ForAllValues:StringEquals"]["dynamodb:LeadingKeys"], null),
              try(rule.Condition["ForAllValues:StringLike"]["dynamodb:LeadingKeys"], null),
              []
          ) : startswith(k, "READ#")])
          ]) == {
          effect    = "Allow"
          resource  = local.database
          actions   = toset(["dynamodb:GetItem", "dynamodb:ConditionCheckItem"])
          cond_keys = toset(["Null", "ForAllValues:StringEquals"])
          null_keys = toset(["dynamodb:LeadingKeys"])
          null_key  = "false"
          eq_keys   = toset(["dynamodb:LeadingKeys"])
          keys      = ["READ#${var.editorial_ledger_id}#owner#STOP"]
        },
        false
      ) &&
      try(
        one([
          for rule in jsondecode(aws_iam_role_policy.runtime["admin"].policy).Statement : {
            effect    = rule.Effect
            resource  = rule.Resource
            actions   = toset(rule.Action)
            cond_keys = toset(keys(rule.Condition))
            null_keys = toset(keys(rule.Condition.Null))
            null_key  = rule.Condition.Null["dynamodb:LeadingKeys"]
            null_att  = rule.Condition.Null["dynamodb:Attributes"]
            eq_keys   = toset(keys(rule.Condition["ForAllValues:StringEquals"]))
            keys      = rule.Condition["ForAllValues:StringEquals"]["dynamodb:LeadingKeys"]
            attrs     = toset(rule.Condition["ForAllValues:StringEquals"]["dynamodb:Attributes"])
            } if contains(rule.Action, "dynamodb:PutItem") && anytrue([for k in coalesce(
              try(rule.Condition["ForAllValues:StringEquals"]["dynamodb:LeadingKeys"], null),
              try(rule.Condition["ForAllValues:StringLike"]["dynamodb:LeadingKeys"], null),
              []
          ) : startswith(k, "READ#")])
          ]) == {
          effect    = "Allow"
          resource  = local.database
          actions   = toset(["dynamodb:PutItem"])
          cond_keys = toset(["Null", "ForAllValues:StringEquals"])
          null_keys = toset(["dynamodb:LeadingKeys", "dynamodb:Attributes"])
          null_key  = "false"
          null_att  = "false"
          eq_keys   = toset(["dynamodb:LeadingKeys", "dynamodb:Attributes"])
          keys      = ["READ#${var.editorial_ledger_id}#owner#STOP"]
          attrs     = toset(["pk", "sk", "revision", "stopped_at"])
        },
        false
      ) &&
      try(
        one([
          for rule in jsondecode(aws_iam_role_policy.runtime["admin"].policy).Statement : {
            effect    = rule.Effect
            resource  = rule.Resource
            actions   = toset(rule.Action)
            cond_keys = toset(keys(rule.Condition))
            null_keys = toset(keys(rule.Condition.Null))
            null_key  = rule.Condition.Null["dynamodb:LeadingKeys"]
            eq_keys   = toset(keys(rule.Condition["ForAllValues:StringEquals"]))
            keys      = toset(rule.Condition["ForAllValues:StringEquals"]["dynamodb:LeadingKeys"])
            } if contains(rule.Action, "dynamodb:Query") && anytrue([for k in coalesce(
              try(rule.Condition["ForAllValues:StringEquals"]["dynamodb:LeadingKeys"], null),
              try(rule.Condition["ForAllValues:StringLike"]["dynamodb:LeadingKeys"], null),
              []
          ) : startswith(k, "READ#")])
          ]) == {
          effect    = "Allow"
          resource  = local.database
          actions   = toset(["dynamodb:GetItem", "dynamodb:Query"])
          cond_keys = toset(["Null", "ForAllValues:StringEquals"])
          null_keys = toset(["dynamodb:LeadingKeys"])
          null_key  = "false"
          eq_keys   = toset(["dynamodb:LeadingKeys"])
          keys      = toset(["READ#${var.editorial_ledger_id}#owner#ISSUE", "READ#${var.editorial_ledger_id}#owner#NEWS"])
        },
        false
      )
    )
    error_message = "Pinned admin READ# statements must match exact STOP read/4-attr PutItem plus read-only GetItem/Query on ISSUE/NEWS."
  }
  # Admin SIM#/MANUAL#/PROBE_DAY# access must match exact statements, isolating OWNER_SETUP (4-attr UpdateItem only)
  # and CONTROL_AUDIT (5-attr PutItem only) while forbidding writes to MANUAL#SETUP, OWNER_CONTROL, and PROBE_DAY#*.
  assert {
    condition = (
      try(length(jsondecode(aws_iam_role_policy.runtime["admin"].policy).Statement) == 10, false) &&
      try(toset(flatten([
        for rule in jsondecode(aws_iam_role_policy.runtime["admin"].policy).Statement : [
          for pair in setproduct(
            rule.Action,
            coalesce(
              try(rule.Condition["ForAllValues:StringLike"]["dynamodb:LeadingKeys"], null),
              try(rule.Condition["ForAllValues:StringEquals"]["dynamodb:LeadingKeys"], null)
            )
          ) : "${pair[0]} ${pair[1]}"
          ] if rule.Effect == "Allow" && toset(rule.Action) != toset(["logs:CreateLogStream", "logs:PutLogEvents"]) && !anytrue([
            for k in coalesce(
              try(rule.Condition["ForAllValues:StringEquals"]["dynamodb:LeadingKeys"], null),
              try(rule.Condition["ForAllValues:StringLike"]["dynamodb:LeadingKeys"], null),
              []
            ) : startswith(k, "READ#")
        ])
        ])) == toset(concat(
        ["dynamodb:GetItem MANUAL#SETUP", "dynamodb:ConditionCheckItem MANUAL#SETUP"],
        ["dynamodb:GetItem PROBE_DAY#*"],
        [for a in ["GetItem", "Query", "ConditionCheckItem"] : "dynamodb:${a} SIM#${var.editorial_ledger_id}#*"],
        [for k in ["SETUP", "SOURCES", "DISCOVERY_BOARD", "NEWS", "REVIEW", "DECISION#*", "DECISION", "INSPECTION", "CACHE", "QA_HOLD", "QA_SCORE"] : "dynamodb:PutItem SIM#${var.editorial_ledger_id}#${k}"],
        [
          "dynamodb:UpdateItem SIM#${var.editorial_ledger_id}#OWNER_SETUP",
          "dynamodb:PutItem SIM#${var.editorial_ledger_id}#CONTROL_AUDIT",
        ]
      )), false) &&
      try(
        one([
          for rule in jsondecode(aws_iam_role_policy.runtime["admin"].policy).Statement : {
            effect    = rule.Effect
            resource  = rule.Resource
            actions   = toset(rule.Action)
            cond_keys = toset(keys(rule.Condition))
            null_keys = toset(keys(rule.Condition.Null))
            null_key  = rule.Condition.Null["dynamodb:LeadingKeys"]
            null_att  = rule.Condition.Null["dynamodb:Attributes"]
            eq_keys   = toset(keys(rule.Condition["ForAllValues:StringEquals"]))
            keys      = rule.Condition["ForAllValues:StringEquals"]["dynamodb:LeadingKeys"]
            attrs     = toset(rule.Condition["ForAllValues:StringEquals"]["dynamodb:Attributes"])
          } if contains(rule.Action, "dynamodb:UpdateItem")
          ]) == {
          effect    = "Allow"
          resource  = local.database
          actions   = toset(["dynamodb:UpdateItem"])
          cond_keys = toset(["Null", "ForAllValues:StringEquals"])
          null_keys = toset(["dynamodb:LeadingKeys", "dynamodb:Attributes"])
          null_key  = "false"
          null_att  = "false"
          eq_keys   = toset(["dynamodb:LeadingKeys", "dynamodb:Attributes"])
          keys      = ["SIM#${var.editorial_ledger_id}#OWNER_SETUP"]
          attrs     = toset(["pk", "sk", "revision", "paused"])
        },
        false
      ) &&
      try(
        one([
          for rule in jsondecode(aws_iam_role_policy.runtime["admin"].policy).Statement : {
            effect    = rule.Effect
            resource  = rule.Resource
            actions   = toset(rule.Action)
            cond_keys = toset(keys(rule.Condition))
            null_keys = toset(keys(rule.Condition.Null))
            null_key  = rule.Condition.Null["dynamodb:LeadingKeys"]
            null_att  = rule.Condition.Null["dynamodb:Attributes"]
            eq_keys   = toset(keys(rule.Condition["ForAllValues:StringEquals"]))
            keys      = rule.Condition["ForAllValues:StringEquals"]["dynamodb:LeadingKeys"]
            attrs     = toset(rule.Condition["ForAllValues:StringEquals"]["dynamodb:Attributes"])
          } if contains(rule.Action, "dynamodb:PutItem") && contains(try(rule.Condition["ForAllValues:StringEquals"]["dynamodb:LeadingKeys"], []), "SIM#${var.editorial_ledger_id}#CONTROL_AUDIT")
          ]) == {
          effect    = "Allow"
          resource  = local.database
          actions   = toset(["dynamodb:PutItem"])
          cond_keys = toset(["Null", "ForAllValues:StringEquals"])
          null_keys = toset(["dynamodb:LeadingKeys", "dynamodb:Attributes"])
          null_key  = "false"
          null_att  = "false"
          eq_keys   = toset(["dynamodb:LeadingKeys", "dynamodb:Attributes"])
          keys      = ["SIM#${var.editorial_ledger_id}#CONTROL_AUDIT"]
          attrs     = toset(["pk", "sk", "revision", "enabled", "at"])
        },
        false
      )
    )
    error_message = "Pinned admin must stay strictly scoped on SIM#/MANUAL#/PROBE_DAY# with 4-attr UpdateItem on OWNER_SETUP and 5-attr PutItem on CONTROL_AUDIT only."
  }
}

run "reject_ledger_wildcard" {
  command = plan
  variables {
    early               = true
    manual_enabled      = true
    owner_sub           = "00000000-0000-0000-0000-000000000000"
    editorial_ledger_id = "0123456789abcdef0123456789abcde*"
  }
  expect_failures = [var.editorial_ledger_id]
}

run "reject_ledger_on_daily_stack" {
  command = plan
  variables {
    editorial_ledger_id = "0123456789abcdef0123456789abcdef"
  }
  expect_failures = [var.editorial_ledger_id]
}

run "reject_ledger_during_cleanup" {
  command = plan
  variables {
    early               = true
    manual_enabled      = true
    owner_sub           = "00000000-0000-0000-0000-000000000000"
    editorial_ledger_id = "0123456789abcdef0123456789abcdef"
    cleanup_start       = "2026-12-27T15:00:00Z"
  }
  expect_failures = [var.editorial_ledger_id]
}

run "reject_ledger_with_schedule" {
  command = plan
  variables {
    early               = true
    enabled             = true
    manual_enabled      = true
    owner_sub           = "00000000-0000-0000-0000-000000000000"
    editorial_ledger_id = "0123456789abcdef0123456789abcdef"
  }
  expect_failures = [var.editorial_ledger_id, aws_dynamodb_table.operations]
}
