# The approved action of the data incident triage (PLAN.md, B5; docs/interfaces.md, section 9): the state machine
# rl-data-action.
#
# A stack of its own, so that the action can be deployed after the evidence tools, or removed without them.
# It starts Brief 12's rl-data-unpublish and queries in Brief 12's workgroup rl-data-ingest; it manages neither.
#
# No IAM role is created here: the shared bootstrap of Brief 11 owns every role under /rl/data/.
# No account ID is in Git: names that need it take it from the caller identity.

data "aws_caller_identity" "current" {}

locals {
  region     = "eu-north-1"
  partition  = "aws"
  account_id = data.aws_caller_identity.current.account_id

  # Also the provider's default_tags. The resources repeat them as `tags`, because a plan with the mocked
  # provider shows only what is written on the resource, and the tests check the tags.
  tags = {
    Project   = "aws-reliability-lab"
    Repo      = "project51"
    ManagedBy = "15-action"
  }

  name = "rl-data-action"

  # The ARNs are built from the names: an ARN taken from a resource is unknown in the first plan, and then the plan
  # can neither show nor validate the definition.
  definition = templatefile("${path.module}/action.asl.json", {
    unpublish_arn = "arn:${local.partition}:states:${local.region}:${local.account_id}:stateMachine:rl-data-unpublish"
    workgroup     = "rl-data-ingest"
    # The workgroup enforces its own location; this is the same one.
    output_location       = "s3://rl-data-athena-results-${local.account_id}-${local.region}/ingest/"
    write_action_sql_json = jsonencode(trimspace(file("${path.module}/sql/write_action.sql")))
    batch_status_sql_json = jsonencode(trimspace(file("${path.module}/sql/batch_status.sql")))
  })
}

resource "aws_sfn_state_machine" "action" {
  name       = local.name
  type       = "STANDARD"
  role_arn   = "arn:${local.partition}:iam::${local.account_id}:role/rl/data/${local.name}"
  definition = local.definition
  tags       = local.tags

  # No logging: the record of an action is rl_ops.ops_actions and the execution history (90 days), and the role would need
  # account-wide rights on log delivery ("Resource": "*") for it.
}
