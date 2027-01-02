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
  search_stop = timecmp(local.stop, local.search_end) < 0 ? local.stop : local.search_end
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
  # Until cutover the current run selects the ledger. Afterwards IAM pins that same prefix.
  pinned                         = var.editorial_ledger_id != null
  manual_run                     = "SIM#${coalesce(var.editorial_ledger_id, "????????????????????????????????")}#"
  manual_setup                   = local.pinned ? "MANUAL#SETUP" : "MANUAL#*"
  owner_stop                     = local.pinned ? "READ#${var.editorial_ledger_id}#owner#STOP" : null
  owner_read_models              = local.pinned ? ["READ#${var.editorial_ledger_id}#owner#ISSUE", "READ#${var.editorial_ledger_id}#owner#NEWS"] : []
  owner_stop_attributes          = ["pk", "sk", "revision", "stopped_at"]
  owner_control_attributes       = ["pk", "sk", "revision", "paused"]
  owner_control_audit_attributes = ["pk", "sk", "revision", "enabled", "at"]
  manual_environment = merge(
    { MANUAL_ENABLED = "true" },
    local.pinned ? { EDITORIAL_LEDGER_ID = var.editorial_ledger_id } : {}
  )
  manual_scope = {
    editor = [
      { actions = ["dynamodb:GetItem", "dynamodb:ConditionCheckItem"], keys = ["MANUAL#SETUP"] },
      { actions = ["dynamodb:GetItem", "dynamodb:Query", "dynamodb:ConditionCheckItem"], keys = ["${local.manual_run}*"] },
      { actions = ["dynamodb:GetItem", "dynamodb:PutItem"], keys = ["PROBE_DAY#????-??-??"] },
      { actions = ["dynamodb:PutItem"], keys = [for k in [
        "NIGHT", "PROBE#*", "PROBE_PENDING", "PROBE_STOP", "CACHE", "NEWS", "REVIEW", "QA_HOLD", "DISCOVERY_BOARD"
      ] : "${local.manual_run}${k}"] }
    ]
    web = [
      { actions = ["dynamodb:GetItem", "dynamodb:ConditionCheckItem"], keys = [local.manual_setup] },
      { actions = ["dynamodb:GetItem", "dynamodb:Query", "dynamodb:ConditionCheckItem"], keys = [for k in ["OWNER_SETUP", "OWNER_CONTROL", "SETUP", "CONTROL", "NEWS", "ISSUE", "OP", "STATS"] : "${local.manual_run}${k}"] },
      { actions = ["dynamodb:PutItem"], keys = [for k in ["OP", "STATS"] : "${local.manual_run}${k}"] }
    ]
    admin = [
      { actions = ["dynamodb:GetItem", "dynamodb:ConditionCheckItem"], keys = [local.manual_setup] },
      { actions = ["dynamodb:GetItem"], keys = ["PROBE_DAY#*"] },
      { actions = ["dynamodb:GetItem", "dynamodb:Query", "dynamodb:ConditionCheckItem"], keys = ["${local.manual_run}*"] },
      { actions = ["dynamodb:PutItem"], keys = [for k in ["SETUP", "SOURCES", "DISCOVERY_BOARD", "NEWS", "REVIEW", "DECISION#*", "DECISION", "INSPECTION", "CACHE", "QA_HOLD", "QA_SCORE"] : "${local.manual_run}${k}"] }
    ]
  }
  # Manual control pause/resume isolates OWNER_SETUP to 4 attributes (no PutItem/DeleteItem)
  # and writes audit entries to dedicated CONTROL_AUDIT so OWNER_CONTROL/PERMISSION,
  # MANUAL#SETUP (including SEND), and PROBE_DAY#* remain strictly non-writable by admin.
  manual_admin_control_access = var.manual_enabled ? [
    {
      Effect   = "Allow"
      Action   = ["dynamodb:UpdateItem"]
      Resource = local.database
      Condition = merge(
        {
          Null = {
            "dynamodb:LeadingKeys" = "false"
            "dynamodb:Attributes"  = "false"
          }
          "ForAllValues:StringEquals" = merge(
            { "dynamodb:Attributes" = local.owner_control_attributes },
            local.pinned ? { "dynamodb:LeadingKeys" = ["${local.manual_run}OWNER_SETUP"] } : {}
          )
        },
        local.pinned ? {} : {
          "ForAllValues:StringLike" = {
            "dynamodb:LeadingKeys" = ["${local.manual_run}OWNER_SETUP"]
          }
        }
      )
    },
    {
      Effect   = "Allow"
      Action   = ["dynamodb:PutItem"]
      Resource = local.database
      Condition = merge(
        {
          Null = {
            "dynamodb:LeadingKeys" = "false"
            "dynamodb:Attributes"  = "false"
          }
          "ForAllValues:StringEquals" = merge(
            { "dynamodb:Attributes" = local.owner_control_audit_attributes },
            local.pinned ? { "dynamodb:LeadingKeys" = ["${local.manual_run}CONTROL_AUDIT"] } : {}
          )
        },
        local.pinned ? {} : {
          "ForAllValues:StringLike" = {
            "dynamodb:LeadingKeys" = ["${local.manual_run}CONTROL_AUDIT"]
          }
        }
      )
    }
  ] : []
  # Pinned owner read-model permissions:
  # - STOP forbids UpdateItem/DeleteItem and TTL attributes via IAM; overwrite prevention
  #   (attribute_not_exists) and sk format are enforced in application code.
  # - ISSUE/NEWS are strictly read-only for web and admin (admin may never write reader projections
  #   except STOP), and editor receives no ISSUE/NEWS access.
  owner_read_access = local.pinned && var.manual_enabled ? {
    editor = [{
      Effect = "Allow", Action = ["dynamodb:GetItem"], Resource = local.database
      Condition = {
        Null                        = { "dynamodb:LeadingKeys" = "false" }
        "ForAllValues:StringEquals" = { "dynamodb:LeadingKeys" = [local.owner_stop] }
      }
    }]
    web = [
      {
        Effect = "Allow", Action = ["dynamodb:GetItem", "dynamodb:ConditionCheckItem"], Resource = local.database
        Condition = {
          Null                        = { "dynamodb:LeadingKeys" = "false" }
          "ForAllValues:StringEquals" = { "dynamodb:LeadingKeys" = [local.owner_stop] }
        }
      },
      {
        Effect = "Allow", Action = ["dynamodb:GetItem", "dynamodb:Query", "dynamodb:ConditionCheckItem"], Resource = local.database
        Condition = {
          Null                        = { "dynamodb:LeadingKeys" = "false" }
          "ForAllValues:StringEquals" = { "dynamodb:LeadingKeys" = local.owner_read_models }
        }
      }
    ]
    admin = [
      {
        Effect = "Allow", Action = ["dynamodb:GetItem", "dynamodb:ConditionCheckItem"], Resource = local.database
        Condition = {
          Null                        = { "dynamodb:LeadingKeys" = "false" }
          "ForAllValues:StringEquals" = { "dynamodb:LeadingKeys" = [local.owner_stop] }
        }
      },
      {
        Effect = "Allow", Action = ["dynamodb:PutItem"], Resource = local.database
        Condition = {
          Null = {
            "dynamodb:LeadingKeys" = "false"
            "dynamodb:Attributes"  = "false"
          }
          "ForAllValues:StringEquals" = {
            "dynamodb:LeadingKeys" = [local.owner_stop]
            "dynamodb:Attributes"  = local.owner_stop_attributes
          }
        }
      },
      {
        Effect = "Allow", Action = ["dynamodb:GetItem", "dynamodb:Query"], Resource = local.database
        Condition = {
          Null                        = { "dynamodb:LeadingKeys" = "false" }
          "ForAllValues:StringEquals" = { "dynamodb:LeadingKeys" = local.owner_read_models }
        }
      }
    ]
  } : {}
  manual_access = { for role, entries in local.manual_scope : role => concat([
    for e in entries : {
      Effect = "Allow", Action = e.actions, Resource = local.database
      Condition = {
        Null                      = { "dynamodb:LeadingKeys" = "false" }
        "ForAllValues:StringLike" = { "dynamodb:LeadingKeys" = e.keys }
      }
    } if var.manual_enabled
  ], role == "admin" ? local.manual_admin_control_access : [], try(local.owner_read_access[role], [])) if role != "editor" || local.editor }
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
          DateGreaterThanEquals = { "aws:CurrentTime" = local.december ? local.early_start : local.daily_start }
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
    }], [for rule in local.runtime_access[each.key] : rule if !local.pinned], try(local.manual_access[each.key], []))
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
  filename         = var.manual_enabled && contains(["web", "admin"], each.key) ? coalesce(var.owner_zip_path, var.zip_path) : var.zip_path
  source_code_hash = filebase64sha256(var.manual_enabled && contains(["web", "admin"], each.key) ? coalesce(var.owner_zip_path, var.zip_path) : var.zip_path)
  layers           = each.key == "job" && var.course_index_layer_arn != "" ? [var.course_index_layer_arn] : []
  memory_size      = 512
  timeout          = each.key == "job" ? 720 : each.key == "morning" ? 120 : 25
  environment {
    variables = merge({
      TABLE   = aws_dynamodb_table.early[0].name
      UNTIL   = local.stop
      PURPOSE = local.december ? "early" : "daily"
      API_ID  = aws_apigatewayv2_api.operations.id
    }, local.runtime_environment[each.key], var.manual_enabled && contains(["web", "admin"], each.key) ? local.manual_environment : {}, each.key == "job" && var.course_index_layer_arn != "" ? { PJT03_COURSE_INDEX = "enabled" } : {})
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


variable "manual_enabled" {
  description = "Explicit opt-in for the owner's manual run. It has no end date."
  type        = bool
  default     = false
  nullable    = false
  validation {
    # The two HTTP functions serve one purpose at a time, so daily delivery needs separate ones.
    condition     = !var.manual_enabled || (var.owner_sub != "" && local.december)
    error_message = "The manual run requires an owner and cannot share functions with daily delivery."
  }
}

variable "editorial_ledger_id" {
  description = "Existing editorial ledger to pin after the owner-only cutover checks. Omit before cutover."
  type        = string
  default     = null
  validation {
    condition = var.editorial_ledger_id == null || (
      can(regex("^[a-f0-9]{32}$", var.editorial_ledger_id)) &&
      var.manual_enabled && !var.enabled && var.cleanup_start == ""
    )
    error_message = "Pin only a 32-character lowercase hexadecimal owner ledger with schedules and cleanup disabled."
  }
}
