# The evidence tools of the data incident triage (PLAN.md, A2; docs/interfaces.md, section 8): the function
# rl-data-tool-evidence and the target `evidence` on Brief 14's gateway rl-data-tools. The Cedar policies are
# in policies.tf.
#
# This stack adds to the gateway and never manages it. The gateway, its mode, the policy engine, the workgroup
# and the switch belong to brief-14/infra/14-serve. The mode is ENFORCE for the tools of both briefs (PLAN.md,
# U1), so a new tool needs no other mode: without a permit it is refused.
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
    ManagedBy = "15-triage"
  }

  brief       = "${path.module}/../.."
  gateway_arn = "arn:${local.partition}:bedrock-agentcore:${local.region}:${local.account_id}:gateway/${local.gateway_id}"
}

module "evidence" {
  source = "../../../brief-14/infra/modules/tool-target"

  gateway_id        = local.gateway_id
  target_name       = "evidence"
  tools             = jsondecode(file("${local.brief}/gateway/tools.schema.json")).tools
  function_name     = "rl-data-tool-evidence"
  function_role_arn = "arn:${local.partition}:iam::${local.account_id}:role/rl/data/rl-data-tool-evidence"
  package           = var.evidence_package
  handler           = "gateway.functions.evidence.handler.lambda_handler"
  memory_size       = 512
  timeout           = 60 # a call waits for Athena, sometimes for more than one query
  environment = {
    WORKGROUP = "rl-data-agent" # of 14-serve; the only workgroup the function's role may use
  }
  tags = local.tags
}
