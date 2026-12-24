# The serving side of the data product (PLAN.md, A7): the database rl_serve, the workgroup the tool
# queries in, the query budget, the switch and the release record. The gateway is in gateway.tf, its
# policies in policy_engine.tf, the boundary function in boundary.tf.
#
# No IAM role is created here: the shared bootstrap of Brief 11 owns every role under /rl/data/.
# No account ID is in Git: names that need it take it from the caller identity.

data "aws_caller_identity" "current" {}

# The lake bucket belongs to the stack 11-lake. A data source and not a built name, so that a plan before
# 11-lake exists stops here and not half-way through an apply.
data "aws_s3_bucket" "lake" {
  bucket = "rl-data-lake-${local.account_id}-${local.region}"
}

locals {
  region     = "eu-north-1"
  partition  = "aws"
  account_id = data.aws_caller_identity.current.account_id

  # Also the provider's default_tags. The resources repeat them as `tags`, because a plan with the mocked
  # provider shows only what is written on the resource, and the tests check the tags.
  tags = {
    Project   = "aws-reliability-lab"
    Repo      = "project51"
    ManagedBy = "14-serve"
  }

  brief    = "${path.module}/../.."
  semantic = yamldecode(file("${local.brief}/semantic/rl_semantic.yaml"))

  role_arn_prefix = "arn:${local.partition}:iam::${local.account_id}:role/rl/data"

  # The most one query can scan. The budget reserves this number before a query runs (RESERVE_BYTES in
  # gateway/functions/metric/budget.py); a test keeps the two equal. If the workgroup allowed more, a
  # session could pass its byte limit.
  scan_limit_bytes = 100000000
}

# dbt creates the tables. The stack creates the database, so it runs before the first build of the
# serving layer (PLAN.md, section 9).
resource "aws_glue_catalog_database" "serve" {
  name         = local.semantic.database
  description  = "Serving tables of the data product (project51, Brief 14). The only database the metric tool may read."
  location_uri = "s3://${data.aws_s3_bucket.lake.bucket}/serve/"
  tags         = local.tags
}

resource "aws_athena_workgroup" "agent" {
  name        = "rl-data-agent"
  description = "Queries of the data agent's tools (project51, Brief 14)."
  state       = "ENABLED"
  # A workgroup with query history cannot be deleted without this.
  force_destroy = true

  configuration {
    # Without this a caller could name its own settings and leave the scan limit behind.
    enforce_workgroup_configuration    = true
    publish_cloudwatch_metrics_enabled = true
    bytes_scanned_cutoff_per_query     = local.scan_limit_bytes

    # Results stay in Athena's own storage: no result bucket, so the tool role needs no S3 write at all.
    managed_query_results_configuration {
      enabled = true
    }

    engine_version {
      selected_engine_version = "Athena engine version 3"
    }
  }

  tags = local.tags
}

# One item per session and per day (gateway/functions/metric/budget.py). Nothing here is worth a backup:
# an item expires after two days.
resource "aws_dynamodb_table" "budget" {
  name         = "rl-data-agent-budget"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "pk"

  attribute {
    name = "pk"
    type = "S"
  }

  ttl {
    attribute_name = "expires_at"
    enabled        = true
  }

  tags = local.tags
}

# The switch. It starts as "false", so nothing answers until the owner turns it on, also while the gateway
# is still in LOG_ONLY. Terraform sets the value once and never again: an apply must not switch a stopped
# agent back on. allowed_pattern makes SSM refuse a typing mistake.
resource "aws_ssm_parameter" "enabled" {
  name            = "/rl/data/agent/enabled"
  description     = "Switch of the data agent's tools (project51, Brief 14): true or false."
  type            = "String"
  tier            = "Standard"
  allowed_pattern = "^(true|false)$"
  insecure_value  = "false" # not a secret; shown in plans and tests
  tags            = local.tags

  lifecycle {
    ignore_changes = [insecure_value]
  }
}

# The release record. The dbt deployment writes it after each build (PLAN.md, D9); until then the tool
# reads no release ID here and query_metric answers release_unknown.
resource "aws_ssm_parameter" "release" {
  name           = "/rl/data/serve/release"
  description    = "Release of the serving tables (project51, Brief 14), JSON. Written by the dbt deployment."
  type           = "String"
  tier           = "Standard"
  insecure_value = jsonencode({ serve_release_id = null, snapshots = {} })
  tags           = local.tags

  lifecycle {
    ignore_changes = [insecure_value]
  }
}

# The two IDs AWS chooses. The stack 15-triage of Brief 15 reads them by name for its own target and policies, so that
# nobody copies an ID by hand. They are no secret, and Terraform keeps them current: no ignore_changes here.
resource "aws_ssm_parameter" "shared_id" {
  for_each = {
    "/rl/data/gateway/id"               = module.data_gateway.gateway_id
    "/rl/data/gateway/policy-engine-id" = aws_bedrockagentcore_policy_engine.data_tools.policy_engine_id
  }

  name           = each.key
  description    = "ID of the shared gateway rl-data-tools or of its policy engine (project51, Brief 14). Read by Brief 15."
  type           = "String"
  tier           = "Standard"
  insecure_value = each.value
  tags           = local.tags
}
