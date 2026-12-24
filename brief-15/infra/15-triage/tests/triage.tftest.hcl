# The function rl-data-tool-evidence and the target `evidence`, with a mocked provider: no AWS credentials, no
# network calls to AWS. The asserts read output.target_settings, which holds configuration only, so every value
# is known at plan time.

mock_provider "aws" {
  mock_data "aws_caller_identity" {
    defaults = {
      account_id = "111122223333"
      arn        = "arn:aws:iam::111122223333:user/reader"
      user_id    = "reader"
    }
  }
}

override_data {
  target = data.aws_ssm_parameter.gateway_id
  values = { insecure_value = "rl-data-tools-abcdefghij" }
}

override_data {
  target = data.aws_ssm_parameter.policy_engine_id
  values = { insecure_value = "rl_data_tools-abcdefghij" }
}

variables {
  evidence_package = "tests/fixtures/package.placeholder"
}

run "the_function_settings" {
  command = plan

  # docs/interfaces.md, section 8.
  assert {
    condition = (
      output.target_settings.function.name == "rl-data-tool-evidence"
      && output.target_settings.function.handler == "gateway.functions.evidence.handler.lambda_handler"
      && output.target_settings.function.runtime == "python3.12"
      && jsonencode(output.target_settings.function.architectures) == jsonencode(["arm64"])
      && output.target_settings.function.memory_size == 512
      && output.target_settings.function.timeout == 60
    )
    error_message = "The function is rl-data-tool-evidence, Python 3.12 on arm64 with 512 MB and a 60-second timeout."
  }

  assert {
    condition     = jsonencode(output.target_settings.function.environment) == jsonencode({ WORKGROUP = "rl-data-agent" })
    error_message = "The function gets the name of the workgroup and nothing else."
  }

  assert {
    condition     = output.target_settings.function.vpc == 0 && output.target_settings.function.layers == null
    error_message = "No VPC and no layer: the zip holds everything the function runs."
  }

  assert {
    condition = (
      output.target_settings.log_group.name == "/aws/lambda/rl-data-tool-evidence"
      && output.target_settings.log_group.retention_in_days == 7
      && output.target_settings.function.log_group == output.target_settings.log_group.name
    )
    error_message = "The function logs to its own log group, created here with 7 days of retention."
  }
}

run "the_target_serves_exactly_the_tool_schema" {
  command = plan

  assert {
    condition = (
      output.target_settings.target.name == "evidence"
      && output.target_settings.target.name == jsondecode(file("${path.module}/../../gateway/tools.schema.json")).target
    )
    error_message = "The target is named evidence, so MCP and Cedar see evidence___<tool>."
  }

  assert {
    condition = (
      length(output.target_settings.target.credential_provider.gateway_iam_role) == 1
      && length(output.target_settings.target.credential_provider.caller_iam_credentials) == 0
      && length(output.target_settings.target.credential_provider.api_key) == 0
      && length(output.target_settings.target.credential_provider.oauth) == 0
      && length(output.target_settings.target.credential_provider.jwt_passthrough) == 0
    )
    error_message = "The gateway calls the function with its own role, and with nothing else."
  }

  # The planned blocks written back in the form of the file. Only the order of `required` is lost, so both sides
  # sort it. Every argument is a scalar: a tool with an array or an object fails here until this can compare it.
  assert {
    condition = jsonencode([
      for tool in output.target_settings.target.tools : {
        name        = tool.name
        description = tool.description
        inputSchema = {
          type       = tool.type
          required   = sort([for name, p in tool.properties : name if p.required])
          properties = { for name, p in tool.properties : name => { type = p.type, description = p.description } }
        }
      }
      ]) == jsonencode([
      for tool in jsondecode(file("${path.module}/../../gateway/tools.schema.json")).tools :
      merge(tool, { inputSchema = merge(tool.inputSchema, { required = sort(tool.inputSchema.required) }) })
    ])
    error_message = "The target's tool schema differs from gateway/tools.schema.json."
  }
}

run "the_stack_adds_to_the_gateway_and_never_manages_it" {
  command = plan

  # The mode belongs to the whole gateway: LOG_ONLY for a new tool would let every denied call of Brief 14
  # through. So nothing here may own the gateway, its engine or a mode, and nobody but the gateway may get a way
  # to call the function (a permission, a URL, a trigger). An exact list says all of that.
  assert {
    condition = toset(flatten([
      for name in concat(
        [for f in fileset(path.module, "*.tf") : "${path.module}/${f}"],
        [for f in fileset("${path.module}/../../../brief-14/infra/modules/tool-target", "*.tf") : "${path.module}/../../../brief-14/infra/modules/tool-target/${f}"],
      ) : regexall("(?m)^resource \"([a-z0-9_]+)\"", file(name))
      ])) == toset([
      "aws_bedrockagentcore_gateway_target",
      "aws_bedrockagentcore_policy",
      "aws_cloudwatch_log_group",
      "aws_lambda_function",
    ])
    error_message = "The stack manages one function, its log group, one gateway target and the policies, and no other kind of resource."
  }

  assert {
    condition = alltrue([
      for f in fileset(path.module, "*.tf") :
      length(regexall("(?m)^\\s*(mode|policy_mode|policy_engine_configuration)\\b|terraform_remote_state|^module \"(?:[^\"]*)\" \\{\\s*source\\s*=\\s*\"[^\"]*tool-gateway", file("${path.module}/${f}"))) == 0
    ])
    error_message = "The stack sets a mode, uses the module of the gateway, or reads the state of another stack."
  }
}

run "every_resource_that_takes_tags_carries_the_lab_tags" {
  command = plan

  assert {
    condition = alltrue([
      for tags in [output.target_settings.function.tags, output.target_settings.log_group.tags] :
      tags == tomap({ Project = "aws-reliability-lab", Repo = "project51", ManagedBy = "15-triage" })
    ])
    error_message = "The function or its log group misses one of the three tags of docs/lab-settings.md."
  }
}

run "a_missing_package_stops_the_plan" {
  command = plan

  variables {
    evidence_package = "tests/fixtures/missing.zip"
  }

  expect_failures = [var.evidence_package]
}

run "an_arn_instead_of_an_id_is_refused" {
  command = plan

  override_data {
    target = data.aws_ssm_parameter.gateway_id
    values = { insecure_value = "arn:aws:bedrock-agentcore:eu-north-1:111122223333:gateway/rl-data-tools-abcdefghij" }
  }

  override_data {
    target = data.aws_ssm_parameter.policy_engine_id
    values = { insecure_value = "arn:aws:bedrock-agentcore:eu-north-1:111122223333:policy-engine/rl_data_tools-abcdefghij" }
  }

  expect_failures = [data.aws_ssm_parameter.gateway_id, data.aws_ssm_parameter.policy_engine_id]
}

# Brief 6 has a gateway and an engine in the same account.
run "another_gateway_or_engine_is_refused" {
  command = plan

  override_data {
    target = data.aws_ssm_parameter.gateway_id
    values = { insecure_value = "rl-tools-cases-abcdefghij" }
  }

  override_data {
    target = data.aws_ssm_parameter.policy_engine_id
    values = { insecure_value = "rl_tools-abcdefghij" }
  }

  expect_failures = [data.aws_ssm_parameter.gateway_id, data.aws_ssm_parameter.policy_engine_id]
}

run "the_ids_come_from_the_two_parameters_of_brief_14" {
  command = plan

  assert {
    condition = (
      data.aws_ssm_parameter.gateway_id.name == "/rl/data/gateway/id"
      && data.aws_ssm_parameter.policy_engine_id.name == "/rl/data/gateway/policy-engine-id"
    )
    error_message = "14-serve has to write the same two names, and the CI roles may read exactly these two."
  }
}
