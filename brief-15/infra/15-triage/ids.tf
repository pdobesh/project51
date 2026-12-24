# The IDs of Brief 14's gateway and policy engine. Both have a random suffix, and provider 6.75.0 has no data source
# for either. So this stack reads them from two SSM parameters (type String): no input, no copy in Git, and a new gateway
# reaches this stack with its next apply.
#
# On 2026-12-24 the parameters do not exist: 14-serve would have to write them, and needs the rights for that. Until then
# the plan of this stack fails.
#
# insecure_value and not value: value is marked sensitive and would hide the Cedar statements from the plan that the
# owner approves. The IDs are no secret; the workflow masks them, like the account ID.

data "aws_ssm_parameter" "gateway_id" {
  name = "/rl/data/gateway/id"

  lifecycle {
    postcondition {
      condition     = can(regex("^rl-data-tools-[0-9a-z]{10}$", self.insecure_value))
      error_message = "/rl/data/gateway/id holds rl-data-tools-<10 lower-case letters or digits>: the ID and not the ARN, and no other gateway."
    }
  }
}

data "aws_ssm_parameter" "policy_engine_id" {
  name = "/rl/data/gateway/policy-engine-id"

  lifecycle {
    postcondition {
      condition     = can(regex("^rl_data_tools-[0-9a-z_]{10}$", self.insecure_value))
      error_message = "/rl/data/gateway/policy-engine-id holds rl_data_tools-<10 characters>: the ID and not the ARN, and no other engine."
    }
  }
}

locals {
  gateway_id       = data.aws_ssm_parameter.gateway_id.insecure_value
  policy_engine_id = data.aws_ssm_parameter.policy_engine_id.insecure_value
}
