# Table care (B12): OPTIMIZE and VACUUM on the core tables. It is part of this stack because it needs nothing
# but the workgroup and the databases above, and is created and destroyed with them.
#
# Only rl_core (reference-data-stack.md, section 7.2, decision 6): VACUUM ends time travel to snapshots older than
# 5 days, and the recovery drill of Brief 12 and the evaluation of Brief 14 need the old snapshots of other tables.

# The bootstrap creates the roles.
data "aws_iam_role" "care" {
  for_each = toset(["rl-data-table-care", "rl-data-events-care"])

  name = each.key

  lifecycle {
    postcondition {
      condition     = self.path == "/rl/data/"
      error_message = "The role ${each.key} is not under /rl/data/, so it is not the one the bootstrap creates."
    }
  }
}

resource "aws_sfn_state_machine" "table_care" {
  name     = "rl-data-table-care"
  type     = "STANDARD"
  role_arn = data.aws_iam_role.care["rl-data-table-care"].arn
  definition = templatefile("${path.module}/table_care.asl.json.tftpl", {
    workgroup   = aws_athena_workgroup.this["rl-data-etl"].name
    tables_json = jsonencode(var.care_tables)
  })
}

resource "aws_scheduler_schedule" "table_care" {
  name                         = "rl-data-table-care"
  group_name                   = "default"
  description                  = "Brief 11: weekly OPTIMIZE and VACUUM of rl_core."
  schedule_expression          = "cron(0 3 ? * SUN *)"
  schedule_expression_timezone = "UTC"
  state                        = var.care_schedule_enabled ? "ENABLED" : "DISABLED"

  flexible_time_window {
    mode = "OFF"
  }

  target {
    arn      = aws_sfn_state_machine.table_care.arn
    role_arn = data.aws_iam_role.care["rl-data-events-care"].arn
  }
}
