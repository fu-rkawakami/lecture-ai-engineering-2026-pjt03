resource "aws_cloudwatch_log_group" "runtime" {
  for_each          = local.roles
  name              = "/aws/lambda/${local.name}-${each.key}"
  retention_in_days = 7
}

resource "aws_iam_role" "runtime" {
  for_each = local.roles
  name     = "${local.name}-${each.key}"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Action = "sts:AssumeRole", Effect = "Allow", Principal = { Service = "lambda.amazonaws.com" }
    }]
  })
}

locals {
  deadline   = { DateLessThan = { "aws:CurrentTime" = local.stop } }
  database   = aws_dynamodb_table.early[0].arn
  key_prefix = local.december ? "" : "DAILY#"
  scope = local.december ? {} : {
    Null                      = { "dynamodb:LeadingKeys" = "false" }
    "ForAllValues:StringLike" = { "dynamodb:LeadingKeys" = "DAILY#*" }
  }
  web_reads  = ["SETUP", "CONTROL", "NEWS", "ISSUE", "TRIAL", "TRIAL_PROGRESS", "OP", "STATS"]
  web_writes = ["OP", "STATS", "TRIAL_PROGRESS"]
  # The owner rehearsal can read the daily projection and write only answer receipts and usage.
  shared_web_access = [for entry in [
    { actions = ["dynamodb:GetItem", "dynamodb:Query", "dynamodb:ConditionCheckItem"], keys = ["SETUP", "CONTROL", "NEWS", "ISSUE", "OP", "STATS"] },
    { actions = ["dynamodb:PutItem"], keys = ["OP", "STATS"] }
    ] : {
    Effect = "Allow", Action = entry.actions, Resource = local.database
    Condition = merge(local.deadline, {
      Null                      = { "dynamodb:LeadingKeys" = "false" }
      "ForAllValues:StringLike" = { "dynamodb:LeadingKeys" = [for key in entry.keys : "SIM#????????????????????????????????#${key}"] }
    })
  } if local.december]
  feature_access = {
    Effect = "Allow", Action = "dynamodb:GetItem", Resource = local.database
    Condition = merge(local.deadline, {
      Null                        = { "dynamodb:LeadingKeys" = "false" }
      "ForAllValues:StringEquals" = { "dynamodb:LeadingKeys" = ["OWNER_PRODUCTS"] }
    })
  }
  preview_keys = ["DEV_PREVIEW"]
  preview_access = {
    Effect   = "Allow"
    Action   = ["dynamodb:GetItem", "dynamodb:PutItem"]
    Resource = aws_dynamodb_table.operations.arn
    Condition = merge(local.deadline, {
      Null                        = { "dynamodb:LeadingKeys" = "false" }
      "ForAllValues:StringEquals" = { "dynamodb:LeadingKeys" = local.preview_keys }
    })
  }
  secret_window = merge(local.deadline, local.december ? {
    DateGreaterThanEquals = { "aws:CurrentTime" = local.early_start }
  } : {})
  web_access = [
    {
      Effect = "Allow", Action = ["dynamodb:GetItem", "dynamodb:Query", "dynamodb:ConditionCheckItem"], Resource = local.database
      Condition = merge(local.deadline, {
        Null                        = { "dynamodb:LeadingKeys" = "false" }
        "ForAllValues:StringEquals" = { "dynamodb:LeadingKeys" = [for key in local.web_reads : "${local.key_prefix}${key}"] }
      })
    },
    {
      Effect = "Allow", Action = ["dynamodb:PutItem", "dynamodb:DeleteItem", "dynamodb:UpdateItem"], Resource = local.database
      Condition = merge(local.deadline, {
        Null                        = { "dynamodb:LeadingKeys" = "false" }
        "ForAllValues:StringEquals" = { "dynamodb:LeadingKeys" = [for key in local.web_writes : "${local.key_prefix}${key}"] }
      })
    }
  ]
  mutable = ["dynamodb:GetItem", "dynamodb:Query", "dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:DeleteItem", "dynamodb:ConditionCheckItem"]
  probe_access = {
    Effect   = "Allow", Action = "execute-api:Invoke", Condition = local.deadline
    Resource = [for suffix in ["news", "news/*"] : "${aws_apigatewayv2_api.operations.execution_arn}/$default/GET/api/probe/${suffix}"]
  }
  # Morning may also redact expired NEWS evidence. Only the job can delete records.
  morning_keys = {
    GetItem            = ["SETUP", "CONTROL", "SCHEDULED", "NEWS", "NIGHT", "ISSUE", "WEB_CHECK", "MONITOR"]
    Query              = ["NEWS"]
    ConditionCheckItem = ["SETUP"]
    PutItem            = ["SCHEDULED", "NEWS", "ISSUE", "WEB_CHECK", "MONITOR"]
  }
  current_secret = {
    ArnEquals    = { "lambda:SourceFunctionArn" = "arn:aws:lambda:${local.region}:${var.account_id}:function:${local.name}-job" }
    StringEquals = { "secretsmanager:VersionStage" = "AWSCURRENT" }
  }
  # Search slots cover 14 overnight batches. Never outlive the deployment.
  search_stop = timecmp(local.stop, "2027-02-20T21:45:00Z") < 0 ? local.stop : "2027-02-20T21:45:00Z"
  # The cleanup invocation only reads setup, redacts decisions and removes expired material.
  # Only the early ledger needs a scan (legacy DECISION#<id> partitions).
  purge_keys = concat(
    ["CACHE", "QA_HOLD", "QA_SCORE", "INSPECTION", "NEWS", "REVIEW"],
    local.december ? ["INBOX#cs.IR", "EARLY_RECOVERY", "CLOUD_RECOVERY", "CLOUD_NOTES"] : ["INBOX#cs.CL"]
  )
  decisions = local.december ? "DECISION#*" : "DECISION"
  cleanup_keys = {
    GetItem    = concat(["SETUP", local.decisions], local.purge_keys)
    PutItem    = ["SETUP"]
    Query      = concat(local.purge_keys, local.december ? [] : [local.decisions])
    DeleteItem = local.purge_keys
    UpdateItem = [local.decisions]
  }
  cleanup_window = var.cleanup_start == "" ? {} : {
    DateGreaterThanEquals = { "aws:CurrentTime" = var.cleanup_start }
    DateLessThan          = { "aws:CurrentTime" = try(timeadd(var.cleanup_start, "1h"), local.stop) }
  }
  # Revocation during operation and cleanup after stop use the same legacy scan.
  decision_projection = {
    StringEquals                = { "dynamodb:Select" = "SPECIFIC_ATTRIBUTES" }
    Null                        = { "dynamodb:Attributes" = "false" }
    "ForAllValues:StringEquals" = { "dynamodb:Attributes" = ["pk", "sk", "revision"] }
  }
  cleanup_access = concat(
    [for action, keys in local.cleanup_keys : {
      Effect   = "Allow"
      Action   = "dynamodb:${action}"
      Resource = local.database
      Condition = merge(local.cleanup_window, {
        Null                      = { "dynamodb:LeadingKeys" = "false" }
        "ForAllValues:StringLike" = { "dynamodb:LeadingKeys" = [for key in keys : "${local.key_prefix}${key}"] }
      })
    } if var.cleanup_start != ""],
    local.december && var.cleanup_start != "" ? [{
      Effect    = "Allow", Action = "dynamodb:Scan", Resource = local.database
      Condition = merge(local.cleanup_window, local.decision_projection)
    }] : []
  )
  owner_prefix = "SIM#${var.owner_window_id}#"
  owner_scope = {
    web = [
      { actions = ["dynamodb:GetItem", "dynamodb:Query", "dynamodb:ConditionCheckItem"], keys = ["OWNER_SETUP", "OWNER_CONTROL", "SETUP", "CONTROL", "NEWS", "ISSUE", "OP", "STATS"] },
      { actions = ["dynamodb:PutItem"], keys = ["OP", "STATS"] }
    ]
    admin = [
      { actions = ["dynamodb:GetItem", "dynamodb:Query", "dynamodb:ConditionCheckItem"], keys = ["*"] },
      { actions = ["dynamodb:PutItem"], keys = ["NEWS", "REVIEW", "DECISION#*", "DECISION", "INSPECTION", "CACHE", "QA_HOLD", "QA_SCORE"] }
    ]
  }
  owner_access = { for role, entries in local.owner_scope : role => [
    for e in entries : {
      Effect = "Allow", Action = e.actions, Resource = local.database
      Condition = {
        DateLessThan              = { "aws:CurrentTime" = var.extended_owner_window_id != "" ? "2027-01-10T15:00:00Z" : "2026-12-31T15:00:00Z" }
        Null                      = { "dynamodb:LeadingKeys" = "false" }
        "ForAllValues:StringLike" = { "dynamodb:LeadingKeys" = [for k in e.keys : "${local.owner_prefix}${k}"] }
      }
    } if local.december && var.owner_window_id != ""
  ] }
  runtime_access = {
    web = concat(local.web_access, local.december ? [local.feature_access] : [], local.shared_web_access)
    admin = concat(
      [{ Effect = "Allow", Action = local.mutable, Resource = local.database, Condition = merge(local.deadline, local.scope) }],
      local.december ? [local.preview_access] : []
    )
    # All ordinary job access ends at stop, even when the stack is retained.
    job = concat(
      local.december ? [{ Effect = "Allow", Action = local.mutable, Resource = local.database, Condition = local.deadline }] : [],
      local.december ? [{
        Effect    = "Allow", Action = "dynamodb:Scan", Resource = local.database
        Condition = merge(local.deadline, local.decision_projection)
      }] : [],
      local.december ? [] : [{ Effect = "Allow", Action = local.mutable, Resource = local.database, Condition = merge(local.scope, local.deadline) }],
      local.december ? [local.probe_access] : [],
      var.enabled ? [{
        Effect    = "Allow", Action = "secretsmanager:GetSecretValue", Resource = [var.openai_secret_arn, var.gemini_secret_arn]
        Condition = merge(local.secret_window, local.current_secret)
      }] : [],
      local.search_active ? [{
        Effect = "Allow", Action = "secretsmanager:GetSecretValue", Resource = [var.search_secret_arn]
        Condition = merge(local.current_secret, {
          DateGreaterThanEquals = { "aws:CurrentTime" = local.december ? local.early_start : "2027-02-07T09:00:00Z" }
          DateLessThan          = { "aws:CurrentTime" = local.search_stop }
        })
      }] : [],
      local.cleanup_access
    )
    morning = concat([
      local.probe_access,
      { Effect = "Deny", Action = ["secretsmanager:GetSecretValue", "secretsmanager:BatchGetSecretValue", "lambda:InvokeFunction"], Resource = "*" }
      ], [for action, keys in local.morning_keys : {
        Effect   = "Allow"
        Action   = "dynamodb:${action}"
        Resource = local.database
        Condition = merge(local.deadline, {
          Null                        = { "dynamodb:LeadingKeys" = "false" }
          "ForAllValues:StringEquals" = { "dynamodb:LeadingKeys" = [for key in keys : "${local.key_prefix}${key}"] }
        })
      }]
    )
  }
}

resource "aws_iam_role_policy" "runtime" {
  for_each = local.roles
  role     = aws_iam_role.runtime[each.key].name
  name     = "operations-${each.key}"
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = concat([{
      Effect   = "Allow"
      Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
      Resource = "${aws_cloudwatch_log_group.runtime[each.key].arn}:log-stream:*"
    }], local.runtime_access[each.key], try(local.owner_access[each.key], []))
  })
}

locals {
  http_environment = {
    CLIENT_ID = aws_cognito_user_pool_client.browser.id
    LOGIN     = local.login
    ISSUER    = local.issuer
    OWNER_SUB = var.owner_sub
  }
  runtime_environment = {
    admin   = merge(local.http_environment, { LIVE_ENABLED = tostring(var.enabled) })
    web     = merge(local.http_environment, { PROBE_ROLE = aws_iam_role.runtime[local.publisher].name, ACCOUNT_ID = var.account_id })
    morning = { LIVE_ENABLED = tostring(var.enabled) }
    job = merge({
      LIVE_ENABLED      = tostring(var.enabled)
      OPENAI_SECRET_ARN = var.enabled ? var.openai_secret_arn : ""
      GEMINI_SECRET_ARN = var.enabled ? var.gemini_secret_arn : ""
    }, local.december && !local.search_active ? {} : { SEARCH_SECRET_ARN = local.search_active ? var.search_secret_arn : "" })
  }
}

resource "aws_lambda_function" "runtime" {
  for_each         = local.roles
  function_name    = "${local.name}-${each.key}"
  role             = aws_iam_role.runtime[each.key].arn
  runtime          = "python3.14"
  architectures    = ["x86_64"]
  handler          = "bootstrap.${each.key}"
  filename         = local.december && contains(["web", "admin"], each.key) ? coalesce(var.owner_zip_path, var.zip_path) : var.zip_path
  source_code_hash = filebase64sha256(local.december && contains(["web", "admin"], each.key) ? coalesce(var.owner_zip_path, var.zip_path) : var.zip_path)
  layers           = each.key == "job" && var.course_index_layer_arn != "" ? [var.course_index_layer_arn] : []
  memory_size      = 512
  timeout          = each.key == "job" ? 720 : each.key == "morning" ? 120 : 25
  environment {
    variables = merge({
      TABLE   = aws_dynamodb_table.early[0].name
      UNTIL   = local.stop
      PURPOSE = local.december ? "early" : "daily"
      API_ID  = aws_apigatewayv2_api.operations.id
    }, local.runtime_environment[each.key], local.december && contains(["web", "admin"], each.key) && var.owner_window_id != "" ? { OWNER_WINDOW_ID = var.owner_window_id } : {}, each.key == "job" && var.course_index_layer_arn != "" ? { PJT03_COURSE_INDEX = "enabled" } : {})
  }
  depends_on = [aws_iam_role_policy.runtime]
}

# Existing private version only. No grant or permission to share/publish the layer.
variable "course_index_layer_arn" {
  description = "Pinned private course index for the editorial job, with the operator's verified policy."
  type        = string
  default     = ""
  validation {
    condition     = var.course_index_layer_arn == "" || can(regex("^arn:aws:lambda:us-east-1:${var.account_id}:layer:pjt03-course-index:[1-9][0-9]*$", var.course_index_layer_arn))
    error_message = "Use a versioned pjt03-course-index layer in the course account."
  }
}


variable "owner_window_id" {
  description = "One isolated year-end rehearsal in the owner API. Empty leaves the original deadlines intact."
  type        = string
  default     = ""
  nullable    = false
  validation {
    condition     = var.owner_window_id == "" || (var.early && var.owner_sub != "" && can(regex("^[a-f0-9]{32}$", var.owner_window_id)))
    error_message = "An owner and a valid isolated run ID are required in early mode."
  }
}

variable "extended_owner_window_id" {
  description = "Explicit confirmation of the same owner-only run through Jan 10 JST. Does not extend the worker, API keys, or source grants."
  type        = string
  default     = ""
  nullable    = false
  validation {
    condition     = var.extended_owner_window_id == "" || var.extended_owner_window_id == var.owner_window_id
    error_message = "Confirm exactly the existing owner window ID."
  }
}
