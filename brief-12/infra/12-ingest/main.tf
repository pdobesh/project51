# The ingestion pipeline of Brief 12. Here: names, buckets and the three state machines. The rest is in
# lambda.tf, events.tf, dynamodb.tf, athena.tf and glue.tf.
#
# No account ID is in Git: names that need it take it from the caller identity.

data "aws_caller_identity" "current" {}

# The buckets belong to the stack 11-lake. Data sources and not built names, so that a plan before
# 11-lake exists stops here and not half-way through an apply.
data "aws_s3_bucket" "raw" {
  bucket = "rl-data-raw-${local.account_id}-${local.region}"
}

data "aws_s3_bucket" "results" {
  bucket = "rl-data-athena-results-${local.account_id}-${local.region}"
}

locals {
  region     = "eu-north-1"
  account_id = data.aws_caller_identity.current.account_id

  tags = {
    Project   = "aws-reliability-lab"
    Repo      = "project51"
    ManagedBy = "12-ingest"
  }

  # The numbers the checks and the validator use. The event filter and the freshness check read the same file.
  limits = yamldecode(file("${path.module}/../../checks/limits.yaml"))

  # The state machines name this location in every query and the workgroup enforces it, so both read it here.
  output_location = "s3://${data.aws_s3_bucket.results.bucket}/ingest/"

  machines = {
    "rl-data-ingest"    = "statemachine.asl.json"
    "rl-data-freshness" = "freshness.asl.json"
    "rl-data-unpublish" = "unpublish.asl.json"
  }

  # All placeholders of the three templates; each template uses some of them.
  # The function ARNs are built from the names: an ARN taken from the resource is unknown in the first plan,
  # and then the plan can neither show nor validate a definition.
  machine_values = {
    validate_fn_arn          = "arn:aws:lambda:${local.region}:${local.account_id}:function:rl-data-fn-validate"
    diagnose_fn_arn          = "arn:aws:lambda:${local.region}:${local.account_id}:function:rl-data-fn-diagnose"
    workgroup                = aws_athena_workgroup.ingest.name
    output_location          = local.output_location
    locks_table              = aws_dynamodb_table.locks.name
    stg_db                   = var.stg_database
    stg_table                = "stg_events"
    raw_bucket               = data.aws_s3_bucket.raw.bucket
    freshness_window_seconds = local.limits.freshness_window_seconds
    freshness_sources_json   = jsonencode(local.limits.freshness_sources)
  }
}

resource "aws_sfn_state_machine" "pipeline" {
  for_each = local.machines

  name       = each.key
  type       = "STANDARD"
  role_arn   = data.aws_iam_role.runtime["rl-data-sfn-ingest"].arn
  definition = templatefile("${path.module}/${each.value}", local.machine_values)

  depends_on = [aws_lambda_function.pipeline]
}
