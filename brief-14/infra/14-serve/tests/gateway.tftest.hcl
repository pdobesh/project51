# The gateway rl-data-tools, its target and its function, with a mocked provider: no AWS credentials, no
# network calls to AWS. The asserts read output.gateway_settings, which holds configuration only.

mock_provider "aws" {
  mock_data "aws_caller_identity" {
    defaults = {
      account_id = "111122223333"
      arn        = "arn:aws:iam::111122223333:user/reader"
      user_id    = "reader"
    }
  }
}

variables {
  metric_package   = "tests/fixtures/package.placeholder"
  boundary_package = "tests/fixtures/package.placeholder"
}

run "the_gateway_is_iam_and_mcp_without_search" {
  command = plan

  assert {
    condition = (
      output.gateway_settings.gateway.name == "rl-data-tools"
      && output.gateway_settings.gateway.authorizer_type == "AWS_IAM"
      && output.gateway_settings.gateway.authorizers == 0
      && output.gateway_settings.gateway.protocol_type == "MCP"
    )
    error_message = "The gateway is rl-data-tools, AWS_IAM without an authorizer configuration, protocol MCP."
  }

  assert {
    condition     = output.gateway_settings.gateway.supported_versions == toset(["2025-11-25"])
    error_message = "The gateway accepts exactly one MCP version, 2025-11-25, the one agent/gateway_client.py speaks."
  }

  assert {
    condition = (
      output.gateway_settings.gateway.search_type == null
      && output.gateway_settings.gateway.interceptors == 0
      && output.gateway_settings.gateway.exception_level == null
    )
    error_message = "No tool search, no interceptor, no debug detail in errors."
  }
}

run "the_function_settings" {
  command = plan

  assert {
    condition = (
      output.gateway_settings.targets.metric.function.name == "rl-data-tool-metric"
      && output.gateway_settings.targets.metric.function.handler == "gateway.functions.metric.handler.lambda_handler"
      && output.gateway_settings.targets.metric.function.runtime == "python3.12"
      && jsonencode(output.gateway_settings.targets.metric.function.architectures) == jsonencode(["arm64"])
      && output.gateway_settings.targets.metric.function.timeout == 30
    )
    error_message = "The function is rl-data-tool-metric, Python 3.12 on arm64 with a 30-second timeout."
  }

  assert {
    condition     = output.gateway_settings.targets.metric.function.memory_size == 1769
    error_message = "The function has a full vCPU: with less the import of sqlglot eats the timeout on a cold start."
  }

  assert {
    condition     = output.gateway_settings.targets.metric.function.vpc == 0 && output.gateway_settings.targets.metric.function.layers == null
    error_message = "No VPC and no layer: the zip holds everything the function runs."
  }

  assert {
    condition = jsonencode(output.gateway_settings.targets.metric.function.environment) == jsonencode({
      BUDGET_TABLE = output.serve_settings.budget.name
      WORKGROUP    = output.serve_settings.workgroup.name
    })
    error_message = "The function gets the budget table and the workgroup of this stack, and nothing else."
  }

  assert {
    condition = (
      output.gateway_settings.targets.metric.log_group.name == "/aws/lambda/rl-data-tool-metric"
      && output.gateway_settings.targets.metric.log_group.retention_in_days == 7
      && output.gateway_settings.targets.metric.function.log_group == output.gateway_settings.targets.metric.log_group.name
    )
    error_message = "The function logs to its own log group, created here with 7 days of retention."
  }
}

run "the_target_serves_exactly_the_tool_schema" {
  command = plan

  assert {
    condition = (
      output.gateway_settings.targets.metric.target.name == "metric"
      && output.gateway_settings.targets.metric.target.name == jsondecode(file("${path.module}/../../gateway/tools.schema.json")).target
    )
    error_message = "The target is named metric, so MCP and Cedar see metric___<tool>."
  }

  assert {
    condition = (
      length(output.gateway_settings.targets.metric.target.credential_provider.gateway_iam_role) == 1
      && length(output.gateway_settings.targets.metric.target.credential_provider.caller_iam_credentials) == 0
      && length(output.gateway_settings.targets.metric.target.credential_provider.api_key) == 0
      && length(output.gateway_settings.targets.metric.target.credential_provider.oauth) == 0
      && length(output.gateway_settings.targets.metric.target.credential_provider.jwt_passthrough) == 0
    )
    error_message = "The gateway calls the function with its own role, and with nothing else."
  }

  # The planned blocks written back in the form of the file. Only the order of `required` is lost, so both
  # sides sort it. Any other difference, on any level, fails.
  assert {
    condition = jsonencode([
      for tool in output.gateway_settings.targets.metric.target.tools : {
        name        = tool.name
        description = tool.description
        inputSchema = {
          type     = tool.type
          required = sort([for name, p in tool.properties : name if p.required])
          properties = {
            for name, p in tool.properties : name => merge(
              { type = p.type, description = p.description },
              { for t in p.item_types : "items" => { type = t } },
              {
                for key in ["properties"] : key => {
                  for nested, q in p.properties : nested => merge(
                    { type = q.type, description = q.description },
                    { for text in compact([q.items_json]) : "items" => jsondecode(text) },
                  )
                } if length(p.properties) > 0
              },
            )
          }
        }
      }
      ]) == jsonencode([
      for tool in jsondecode(file("${path.module}/../../gateway/tools.schema.json")).tools :
      merge(tool, { inputSchema = merge(tool.inputSchema, { required = sort(tool.inputSchema.required) }) })
    ])
    error_message = "The target's tool schema differs from gateway/tools.schema.json."
  }

  # The two shapes Brief 6 did not have, by name, so that a change of the comparison above cannot hide them.
  assert {
    condition = (
      jsonencode(output.gateway_settings.targets.metric.target.tools[1].properties.dimensions.item_types) == jsonencode(["string"])
      && output.gateway_settings.targets.metric.target.tools[1].properties.filters.required == false
      && length(output.gateway_settings.targets.metric.target.tools[1].properties.filters.properties) > 0
      && alltrue([
        for q in values(output.gateway_settings.targets.metric.target.tools[1].properties.filters.properties) :
        q.items_json == jsonencode({ type = "string" }) && q.required == false
      ])
    )
    error_message = "dimensions is an array of strings; filters is an optional object of optional arrays of strings."
  }
}

run "the_names_fit_the_roles_in_bootstrap" {
  command = plan

  assert {
    condition = (
      output.gateway_settings.gateway.role_arn == "arn:aws:iam::111122223333:role/rl/data/rl-data-gateway"
      && output.gateway_settings.targets.metric.function.role == "arn:aws:iam::111122223333:role/rl/data/rl-data-tool-metric"
      && jsondecode(file("${path.module}/../../bootstrap/tests/golden/rl-data-gateway.json")).path == "/rl/data/"
      && jsondecode(file("${path.module}/../../bootstrap/tests/golden/rl-data-tool-metric.json")).path == "/rl/data/"
    )
    error_message = "The gateway and the function use their roles from the shared bootstrap, path /rl/data/."
  }

  # The gateway's role trusts only gateways of this name.
  assert {
    condition = (
      jsondecode(file("${path.module}/../../bootstrap/tests/golden/rl-data-gateway.json")).trust_policy.Statement[0].Condition.ArnLike["aws:SourceArn"]
      == "arn:aws:bedrock-agentcore:eu-north-1:111122223333:gateway/${output.gateway_settings.gateway.name}-*"
    )
    error_message = "The role rl-data-gateway trusts another gateway than the stack creates."
  }
}

run "the_deliveries_can_be_turned_off" {
  command = plan

  variables {
    gateway_deliveries = false
  }

  assert {
    condition     = output.gateway_deliveries == null
    error_message = "gateway_deliveries = false leaves no log group of the gateway and no delivery."
  }
}
