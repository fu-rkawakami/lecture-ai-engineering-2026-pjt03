variable "save_log_queries" {
  description = "Save aggregate-only Logs Insights queries. Never run them automatically."
  type        = bool
  nullable    = false
  default     = false
}

locals {
  job_logs = [for role in sort(tolist(setintersection(local.roles, toset(["job", "morning"])))) : aws_cloudwatch_log_group.runtime[role].name]
  queries = merge({
    fetch = {
      groups = [aws_cloudwatch_log_group.runtime["job"].name]
      query  = <<-QUERY
        filter stage = "fetch"
        | fields coalesce(source_id, "unspecified") as src, coalesce(reason, "-") as why
        | stats count(*) as attempts, pct(elapsed_ms, 95) as p95_ms by src, status, why
        | sort attempts desc
      QUERY
    }
    failures = {
      groups = local.job_logs
      query  = <<-QUERY
        filter stage in ["job", "morning"] and status = "FAILED"
        | stats count(*) as failures by stage, reason
        | sort failures desc
      QUERY
    }
    duration = {
      groups = [aws_cloudwatch_log_group.runtime["job"].name]
      query  = <<-QUERY
        filter @type = "REPORT"
        | stats count(*) as runs, pct(@duration, 95) as p95_ms, max(@duration) as max_ms
      QUERY
    }
    }, local.watch ? {
    delivery = {
      groups = [aws_cloudwatch_log_group.watch[0].name]
      query  = <<-QUERY
        filter check = "delivery_watch"
        | fields coalesce(phase, "unknown") as step, coalesce(scheduled_at, "unknown") as slot
        | stats count(*) as checks by slot, step, reason
        | sort slot asc
      QUERY
    }
  } : {})
}

resource "aws_cloudwatch_query_definition" "operations" {
  for_each        = { for key, value in local.queries : key => value if var.save_log_queries }
  name            = "${local.name}/${each.key}"
  log_group_names = each.value.groups
  query_string    = trimspace(each.value.query)
}
