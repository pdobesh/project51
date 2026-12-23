# One tool gateway: AgentCore Gateway (AWS_IAM, MCP) and its Lambda targets. The module of Brief 6,
# generalised (PLAN.md, D2): any rl-data-* name, any number of targets, arrays and objects in the tool
# schema. Roles are not created here: the shared bootstrap defines every IAM role, this module takes ARNs.
#
# Not set on purpose:
#   search_type               no semantic tool search; the agent calls tools by exact name.
#   authorizer_configuration  AWS_IAM needs none; a JWT authorizer would bring Cognito in.
#   exception_level           no debug detail in error responses.
# The policy engine is an input: its policies must name the gateway's ARN and need the targets to exist,
# so the caller creates them after this module.

resource "aws_bedrockagentcore_gateway" "this" {
  name            = var.name
  description     = "Tool gateway ${var.name} (project51). AWS_IAM, MCP ${var.mcp_version}."
  role_arn        = var.gateway_role_arn
  authorizer_type = "AWS_IAM"
  protocol_type   = "MCP"

  protocol_configuration {
    mcp {
      supported_versions = [var.mcp_version]
    }
  }

  dynamic "policy_engine_configuration" {
    for_each = var.policy_engine == null ? [] : [var.policy_engine]
    content {
      arn  = policy_engine_configuration.value.arn
      mode = policy_engine_configuration.value.mode
    }
  }

  tags = var.tags
}

module "target" {
  source   = "../tool-target"
  for_each = var.targets

  gateway_id         = aws_bedrockagentcore_gateway.this.gateway_id
  target_name        = each.key
  function_name      = each.value.function_name
  function_role_arn  = each.value.function_role_arn
  package            = each.value.package
  handler            = each.value.handler
  runtime            = each.value.runtime
  architecture       = each.value.architecture
  memory_size        = each.value.memory_size
  timeout            = each.value.timeout
  environment        = each.value.environment
  tools              = jsondecode(each.value.tools_json).tools
  log_retention_days = var.log_retention_days
  tags               = var.tags
}
