# What starts the state machines. Nothing here starts rl-data-unpublish: data is removed only after the owner's approval (PLAN.md D17).

locals {
  # PLAN.md D25. One wildcard per source: a prefix and a suffix as two entries would be joined by OR and let
  # the copies under quarantine/ through.
  ingest_event_pattern = templatefile("${path.module}/event_pattern.json.tftpl", {
    raw_bucket       = data.aws_s3_bucket.raw.bucket
    max_object_bytes = local.limits.max_object_bytes
    key_patterns_json = jsonencode([
      for s in local.limits.allowed_sources : { wildcard = replace(local.limits.landing_key_pattern, "{source}", s) }
    ])
  })
}

resource "aws_cloudwatch_event_rule" "ingest" {
  name          = "rl-data-ingest"
  description   = "Brief 12: a batch landed under incoming/."
  event_pattern = local.ingest_event_pattern
  state         = var.ingest_rule_enabled ? "ENABLED" : "DISABLED"
}

# The machine gets the whole event as its input.
resource "aws_cloudwatch_event_target" "ingest" {
  rule      = aws_cloudwatch_event_rule.ingest.name
  target_id = "rl-data-ingest"
  arn       = aws_sfn_state_machine.pipeline["rl-data-ingest"].arn
  role_arn  = data.aws_iam_role.runtime["rl-data-events-ingest"].arn
}

resource "aws_scheduler_schedule" "freshness" {
  count = var.freshness_trigger == "scheduler" ? 1 : 0

  name                = "rl-data-freshness"
  group_name          = "default"
  description         = "Brief 12: did every watched source land a batch lately."
  schedule_expression = "rate(5 minutes)"
  state               = var.freshness_enabled ? "ENABLED" : "DISABLED"

  flexible_time_window {
    mode = "OFF"
  }

  target {
    arn      = aws_sfn_state_machine.pipeline["rl-data-freshness"].arn
    role_arn = data.aws_iam_role.runtime["rl-data-events-ingest"].arn
  }
}

# The fallback of PLAN.md D14: the same job without EventBridge Scheduler.
resource "aws_cloudwatch_event_rule" "freshness" {
  count = var.freshness_trigger == "rule" ? 1 : 0

  name                = "rl-data-freshness"
  description         = "Brief 12: did every watched source land a batch lately."
  schedule_expression = "rate(5 minutes)"
  state               = var.freshness_enabled ? "ENABLED" : "DISABLED"
}

resource "aws_cloudwatch_event_target" "freshness" {
  count = var.freshness_trigger == "rule" ? 1 : 0

  rule      = aws_cloudwatch_event_rule.freshness[0].name
  target_id = "rl-data-freshness"
  arn       = aws_sfn_state_machine.pipeline["rl-data-freshness"].arn
  role_arn  = data.aws_iam_role.runtime["rl-data-events-ingest"].arn
}
