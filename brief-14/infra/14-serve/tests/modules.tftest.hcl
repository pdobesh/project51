# The modules on their own, with a mocked provider: a second target beside `metric` (arm F), a target that
# another root adds to an existing gateway (Brief 15), and the inputs the modules refuse.

mock_provider "aws" {}

variables {
  gateway_role_arn = "arn:aws:iam::111122223333:role/rl/data/rl-data-gateway"
  mcp_version      = "2025-11-25"
  tags             = { Project = "aws-reliability-lab" }
}

run "a_gateway_can_have_two_targets" {
  command = plan

  module {
    source = "../modules/tool-gateway"
  }

  variables {
    name          = "rl-data-tools"
    policy_engine = { arn = "arn:aws:bedrock-agentcore:eu-north-1:111122223333:policy-engine/rl_data_tools-abcdefghij", mode = "ENFORCE" }
    targets = {
      metric = {
        function_name     = "rl-data-tool-metric"
        function_role_arn = "arn:aws:iam::111122223333:role/rl/data/rl-data-tool-metric"
        package           = "tests/fixtures/package.placeholder"
        handler           = "gateway.functions.metric.handler.lambda_handler"
        tools_json        = file("../../gateway/tools.schema.json")
      }
      sql = {
        function_name     = "rl-data-tool-sql"
        function_role_arn = "arn:aws:iam::111122223333:role/rl/data/rl-data-tool-sql"
        package           = "tests/fixtures/package.placeholder"
        handler           = "gateway.functions.sql.handler.lambda_handler"
        runtime           = "python3.13"
        memory_size       = 512
        environment       = { WORKGROUP = "rl-data-agent" }
        tools_json = jsonencode({
          target = "sql"
          tools = [{
            name        = "run_sql"
            description = "Run one SELECT statement."
            inputSchema = { type = "object", properties = { sql = { type = "string", description = "The statement." } }, required = ["sql"] }
          }]
        })
      }
    }
  }

  assert {
    condition = (
      jsonencode(keys(output.settings.targets)) == jsonencode(["metric", "sql"])
      && output.settings.targets.sql.target.tools[0].name == "run_sql"
      && output.settings.targets.sql.target.tools[0].properties.sql.required == true
      && output.settings.targets.sql.function.name == "rl-data-tool-sql"
      && output.settings.targets.sql.function.runtime == "python3.13"
      && output.settings.targets.sql.function.memory_size == 512
      && output.settings.targets.sql.log_group.name == "/aws/lambda/rl-data-tool-sql"
    )
    error_message = "Each target has its own function, settings and log group."
  }

  assert {
    condition = (
      output.settings.targets.metric.function.runtime == "python3.12"
      && jsonencode(output.settings.targets.metric.function.architectures) == jsonencode(["arm64"])
      && output.settings.targets.metric.function.memory_size == 256
      && output.settings.targets.metric.function.timeout == 30
      && output.deliveries == null
    )
    error_message = "The defaults are Python 3.12 on arm64, 256 MB, 30 seconds, and no deliveries."
  }

  assert {
    condition     = jsonencode(output.settings.gateway.policy_engine) == jsonencode([{ arn = "arn:aws:bedrock-agentcore:eu-north-1:111122223333:policy-engine/rl_data_tools-abcdefghij", mode = "ENFORCE" }])
    error_message = "A given policy engine is attached with its mode."
  }
}

run "another_root_can_add_a_target" {
  command = plan

  module {
    source = "../modules/tool-target"
  }

  variables {
    gateway_id        = "rl-data-tools-abcdefghij"
    target_name       = "evidence"
    function_name     = "rl-data-tool-evidence"
    function_role_arn = "arn:aws:iam::111122223333:role/rl/data/rl-data-tool-evidence"
    package           = "tests/fixtures/package.placeholder"
    handler           = "triage_tools.handler.lambda_handler"
    tools = [{
      name        = "get_recent_batches"
      description = "List the batches of one source."
      inputSchema = {
        type       = "object"
        properties = { source = { type = "string", description = "The source." }, days = { type = "integer", description = "From 1 to 14." } }
        required   = ["source", "days"]
      }
    }]
  }

  assert {
    condition = (
      output.settings.target.name == "evidence"
      && output.settings.target.tools[0].properties.days.type == "integer"
      && output.settings.function.name == "rl-data-tool-evidence"
    )
    error_message = "The module tool-target works with nothing but the ID of a gateway it does not own."
  }
}

run "the_gateway_module_refuses_names_versions_and_modes_outside_the_rules" {
  command = plan

  module {
    source = "../modules/tool-gateway"
  }

  variables {
    name          = "rl-tools-cases"
    mcp_version   = "2024-11-05"
    policy_engine = { arn = "arn:aws:bedrock-agentcore:eu-north-1:111122223333:policy-engine/rl_data_tools-abcdefghij", mode = "AUDIT" }
    targets = {
      other = {
        function_name     = "rl-data-tool-metric"
        function_role_arn = "arn:aws:iam::111122223333:role/rl/data/rl-data-tool-metric"
        package           = "tests/fixtures/package.placeholder"
        handler           = "gateway.functions.metric.handler.lambda_handler"
        tools_json        = file("../../gateway/tools.schema.json")
      }
    }
  }

  expect_failures = [var.name, var.mcp_version, var.policy_engine, var.targets]
}

run "the_target_module_refuses_names_and_runtimes_outside_the_rules" {
  command = plan

  module {
    source = "../modules/tool-target"
  }

  variables {
    gateway_id        = "rl-data-tools-abcdefghij"
    target_name       = "metric_x"
    function_name     = "rl-tool-cases"
    function_role_arn = "arn:aws:iam::111122223333:role/rl/data/rl-data-tool-metric"
    package           = "tests/fixtures/package.placeholder"
    handler           = "gateway.functions.metric.handler.lambda_handler"
    runtime           = "nodejs22.x"
    architecture      = "arm"
    tools             = jsondecode(file("../../gateway/tools.schema.json")).tools
  }

  expect_failures = [var.target_name, var.function_name, var.runtime, var.architecture]
}

# One run per rule: expect_failures names the variable, not the rule, so one bad schema with three faults
# would pass with a single rule left.
run "an_enum_in_the_tool_schema_is_refused" {
  command = plan

  module {
    source = "../modules/tool-target"
  }

  variables {
    gateway_id        = "rl-data-tools-abcdefghij"
    target_name       = "sql"
    function_name     = "rl-data-tool-sql"
    function_role_arn = "arn:aws:iam::111122223333:role/rl/data/rl-data-tool-sql"
    package           = "tests/fixtures/package.placeholder"
    handler           = "gateway.functions.sql.handler.lambda_handler"
    tools = [{
      name        = "run_sql"
      description = "Run one SELECT statement."
      inputSchema = { type = "object", properties = { mode = { type = "string", description = "The mode.", enum = ["a", "b"] } }, required = ["mode"] }
    }]
  }

  expect_failures = [var.tools]
}

run "an_object_inside_an_object_is_refused" {
  command = plan

  module {
    source = "../modules/tool-target"
  }

  variables {
    gateway_id        = "rl-data-tools-abcdefghij"
    target_name       = "sql"
    function_name     = "rl-data-tool-sql"
    function_role_arn = "arn:aws:iam::111122223333:role/rl/data/rl-data-tool-sql"
    package           = "tests/fixtures/package.placeholder"
    handler           = "gateway.functions.sql.handler.lambda_handler"
    tools = [{
      name        = "run_sql"
      description = "Run one SELECT statement."
      inputSchema = {
        type = "object"
        properties = {
          options = { type = "object", description = "Options.", properties = { deep = { type = "object", description = "Too deep." } } }
        }
        required = []
      }
    }]
  }

  expect_failures = [var.tools]
}

run "a_required_argument_that_is_not_declared_is_refused" {
  command = plan

  module {
    source = "../modules/tool-target"
  }

  variables {
    gateway_id        = "rl-data-tools-abcdefghij"
    target_name       = "sql"
    function_name     = "rl-data-tool-sql"
    function_role_arn = "arn:aws:iam::111122223333:role/rl/data/rl-data-tool-sql"
    package           = "tests/fixtures/package.placeholder"
    handler           = "gateway.functions.sql.handler.lambda_handler"
    tools = [{
      name        = "run_sql"
      description = "Run one SELECT statement."
      inputSchema = { type = "object", properties = { sql = { type = "string", description = "The statement." } }, required = ["statement"] }
    }]
  }

  expect_failures = [var.tools]
}
