# The policy engine, its Cedar policies, the log deliveries, and the names against the roles of the
# shared bootstrap, with a mocked provider: no AWS credentials, no network calls to AWS.
#
# AWS computes the gateway ARN and the engine ARN, so the plan gets the same fixed values as
# gateway/policies/render.py. Each statement Terraform renders must then equal its golden file in
# gateway/tests/rendered/, which gateway/tests/test_policies.py compares with the Python render.

mock_provider "aws" {
  mock_data "aws_caller_identity" {
    defaults = {
      account_id = "111122223333"
      arn        = "arn:aws:iam::111122223333:user/reader"
      user_id    = "reader"
    }
  }
}

override_resource {
  target          = module.data_gateway.aws_bedrockagentcore_gateway.this
  override_during = plan
  values = {
    gateway_id  = "rl-data-tools-abcdefghij"
    gateway_arn = "arn:aws:bedrock-agentcore:eu-north-1:111122223333:gateway/rl-data-tools-abcdefghij"
  }
}

override_resource {
  target          = module.data_gateway.aws_cloudwatch_log_group.gateway[0]
  override_during = plan
  values = {
    arn = "arn:aws:logs:eu-north-1:111122223333:log-group:/aws/vendedlogs/bedrock-agentcore/gateway/APPLICATION_LOGS/rl-data-tools"
  }
}

override_resource {
  target          = aws_bedrockagentcore_policy_engine.data_tools
  override_during = plan
  values = {
    policy_engine_arn = "arn:aws:bedrock-agentcore:eu-north-1:111122223333:policy-engine/rl_data_tools-abcdefghij"
    policy_engine_id  = "rl_data_tools-abcdefghij"
  }
}

variables {
  metric_package   = "tests/fixtures/package.placeholder"
  boundary_package = "tests/fixtures/package.placeholder"
  sql_package      = "tests/fixtures/package.placeholder"
}

run "free_sql_is_off_by_default" {
  command = plan

  assert {
    condition = (
      keys(output.gateway_settings.targets) == ["metric"]
      && sort(keys(output.policy_documents.policies)) == sort(["metric_describe_dataset", "metric_query_metric_agent", "metric_query_metric_eval"])
    )
    error_message = "Without sql_target_enabled there is no target, no function and no policy for run_sql."
  }
}

run "free_sql_needs_enforce" {
  command = plan

  variables {
    sql_target_enabled = true
    policy_mode        = "LOG_ONLY"
  }

  expect_failures = [var.sql_target_enabled]
}

run "free_sql_uses_the_role_the_workgroup_and_the_budget_of_the_metric_tool" {
  command = plan

  variables {
    sql_target_enabled = true
    policy_mode        = "ENFORCE"
  }

  assert {
    condition = (
      output.gateway_settings.targets.sql.function.name == "rl-data-tool-sql"
      && output.gateway_settings.targets.sql.function.handler == "gateway.functions.sql.handler.lambda_handler"
      && output.gateway_settings.targets.sql.function.timeout == 60
      && output.gateway_settings.targets.sql.function.role == output.gateway_settings.targets.metric.function.role
      && jsonencode(output.gateway_settings.targets.sql.function.environment) == jsonencode(output.gateway_settings.targets.metric.function.environment)
      && output.gateway_settings.targets.sql.log_group.name == "/aws/lambda/rl-data-tool-sql"
      && output.gateway_settings.targets.sql.log_group.retention_in_days == 7
      && output.gateway_settings.targets.sql.target.name == "sql"
      && [for tool in output.gateway_settings.targets.sql.target.tools : tool.name] == ["run_sql"]
    )
    error_message = "The function of run_sql has its own name and log group; its role, workgroup and budget are those of the metric tool."
  }
}

run "each_statement_is_its_golden_render" {
  command = plan

  variables {
    sql_target_enabled = true
    policy_mode        = "ENFORCE"
  }

  assert {
    condition = (
      length(output.policy_documents.policies) == 4
      && sort(keys(output.policy_documents.policies)) == sort([
        for name in fileset("${path.module}/../../gateway/policies", "*.cedar.tftpl") : trimsuffix(name, ".cedar.tftpl")
      ])
    )
    error_message = "Every template in gateway/policies/ is one policy, and every policy has its template."
  }

  assert {
    condition = alltrue([
      for name, policy in output.policy_documents.policies :
      jsonencode(policy.statements) == jsonencode([[file("${path.module}/../../gateway/tests/rendered/${name}.cedar")]])
    ])
    error_message = "A rendered statement differs from gateway/tests/rendered/<name>.cedar: run python -m gateway.policies.render --check."
  }

  assert {
    condition = alltrue([
      for name, policy in output.policy_documents.policies :
      policy.name == name && policy.validation_mode == "FAIL_ON_ANY_FINDINGS" && length(policy.description) > 0
    ])
    error_message = "Every policy has the name of its template, a description, and the strict validation."
  }
}

run "the_engine_is_attached_in_log_only_by_default" {
  command = plan

  assert {
    condition     = output.policy_documents.engine.name == "rl_data_tools"
    error_message = "The engine is rl_data_tools: the roles name it."
  }

  assert {
    condition = jsonencode(output.gateway_settings.gateway.policy_engine) == jsonencode([{
      arn  = "arn:aws:bedrock-agentcore:eu-north-1:111122223333:policy-engine/rl_data_tools-abcdefghij"
      mode = "LOG_ONLY"
    }])
    error_message = "The gateway uses the engine in LOG_ONLY until the live matrix passes. After the switch to ENFORCE, change this test in the same pull request."
  }
}

run "the_mode_can_be_enforce" {
  command = plan

  variables {
    policy_mode = "ENFORCE"
  }

  assert {
    condition     = output.gateway_settings.gateway.policy_engine[0].mode == "ENFORCE"
    error_message = "policy_mode reaches the gateway."
  }
}

run "the_mode_takes_only_the_two_modes" {
  command = plan

  variables {
    policy_mode = "AUDIT"
  }

  expect_failures = [var.policy_mode]
}

run "the_gateway_delivers_application_logs_and_traces" {
  command = plan

  assert {
    condition = (
      output.gateway_deliveries.log_group.name == "/aws/vendedlogs/bedrock-agentcore/gateway/APPLICATION_LOGS/rl-data-tools"
      && output.gateway_deliveries.log_group.retention_in_days == 7
      && output.gateway_deliveries.sources.logs.name == "rl-data-tools-logs"
      && output.gateway_deliveries.sources.logs.log_type == "APPLICATION_LOGS"
      && output.gateway_deliveries.sources.traces.name == "rl-data-tools-traces"
      && output.gateway_deliveries.sources.traces.log_type == "TRACES"
      && output.gateway_deliveries.destinations.logs.type == "CWL"
      && output.gateway_deliveries.destinations.traces.type == "XRAY"
      && output.gateway_deliveries.deliveries.logs.source == "rl-data-tools-logs"
      && output.gateway_deliveries.deliveries.traces.source == "rl-data-tools-traces"
    )
    error_message = "A 7-day log group, an APPLICATION_LOGS source into it and a TRACES source into X-Ray, paired by one delivery each."
  }

  assert {
    condition = (
      alltrue([for s in values(output.gateway_deliveries.sources) : s.resource_arn == "arn:aws:bedrock-agentcore:eu-north-1:111122223333:gateway/rl-data-tools-abcdefghij"])
      && output.gateway_deliveries.destinations.logs.arn == "arn:aws:logs:eu-north-1:111122223333:log-group:${output.gateway_deliveries.log_group.name}"
    )
    error_message = "Both sources are this gateway, and the log destination is its own log group."
  }

  assert {
    condition = alltrue([
      for tags in concat(
        [output.gateway_deliveries.log_group.tags],
        [for s in values(output.gateway_deliveries.sources) : s.tags],
        [for d in values(output.gateway_deliveries.destinations) : d.tags],
        [for d in values(output.gateway_deliveries.deliveries) : d.tags],
      ) : tags == tomap({ Project = "aws-reliability-lab", Repo = "project51", ManagedBy = "14-serve" })
    ])
    error_message = "Every delivery resource and the log group carry the three tags of the lab."
  }
}

# The runs below ask the golden policies of bootstrap/ about the names this stack really uses. A name that
# no policy covers would otherwise fail only at the owner's first apply. tests/grants compares action and
# resource; the condition on the tag Project is checked in serve.tftest.hcl through the tags.

run "the_ids_brief_15_reads_are_those_of_this_gateway_and_engine" {
  command = plan

  assert {
    condition = jsonencode({ for name, p in output.shared_ids : name => p.value }) == jsonencode({
      "/rl/data/gateway/id"               = output.gateway.gateway_id
      "/rl/data/gateway/policy-engine-id" = output.policy_engine.policy_engine_id
    })
    error_message = "Brief 15 reads these two names; another name or a swapped value breaks its plan."
  }

  assert {
    condition     = alltrue([for p in values(output.shared_ids) : p.type == "String" && p.tags == tomap({ Project = "aws-reliability-lab", Repo = "project51", ManagedBy = "14-serve" })])
    error_message = "Plain strings with the three tags of the lab."
  }
}

run "stack" {
  command = plan

  variables {
    sql_target_enabled = true # the most the stack can hold: the roles must cover it
    policy_mode        = "ENFORCE"
  }
}

run "the_apply_role_may_create_every_resource" {
  command = plan

  module {
    source = "./tests/grants"
  }

  variables {
    statements = jsondecode(file("../../bootstrap/tests/golden/rl-data-ci-apply.brief-14.json")).statements
    needs = concat(
      [
        for action in ["CreateDatabase", "GetDatabase", "DeleteDatabase"] :
        { action = "glue:${action}", resource = "arn:aws:glue:eu-north-1:111122223333:database/${run.stack.serve_settings.database.name}" }
      ],
      [
        for action in ["CreateWorkGroup", "GetWorkGroup", "UpdateWorkGroup", "DeleteWorkGroup", "TagResource", "ListTagsForResource"] :
        { action = "athena:${action}", resource = "arn:aws:athena:eu-north-1:111122223333:workgroup/${run.stack.serve_settings.workgroup.name}" }
      ],
      [
        for action in ["CreateTable", "DescribeTable", "DescribeContinuousBackups", "UpdateTimeToLive", "DescribeTimeToLive", "TagResource", "ListTagsOfResource", "DeleteTable"] :
        { action = "dynamodb:${action}", resource = "arn:aws:dynamodb:eu-north-1:111122223333:table/${run.stack.serve_settings.budget.name}" }
      ],
      flatten([
        for name in concat([for p in values(run.stack.serve_settings.parameters) : p.name], keys(run.stack.shared_ids)) : [
          for action in ["PutParameter", "GetParameter", "AddTagsToResource", "ListTagsForResource", "DeleteParameter"] :
          { action = "ssm:${action}", resource = "arn:aws:ssm:eu-north-1:111122223333:parameter${name}" }
        ]
      ]),
      flatten([
        for name in [
          run.stack.gateway_settings.targets.metric.function.name,
          run.stack.gateway_settings.targets.sql.function.name,
          run.stack.serve_settings.boundary.name,
          ] : [
          for action in ["CreateFunction", "GetFunction", "UpdateFunctionCode", "UpdateFunctionConfiguration", "TagResource", "DeleteFunction"] :
          { action = "lambda:${action}", resource = "arn:aws:lambda:eu-north-1:111122223333:function:${name}" }
        ]
      ]),
      flatten([
        for name in [
          run.stack.gateway_settings.targets.metric.log_group.name,
          run.stack.gateway_settings.targets.sql.log_group.name,
          run.stack.serve_settings.boundary.log_group,
          run.stack.gateway_deliveries.log_group.name,
          ] : [
          for action in ["CreateLogGroup", "PutRetentionPolicy", "TagResource", "ListTagsForResource", "DeleteLogGroup"] :
          { action = "logs:${action}", resource = "arn:aws:logs:eu-north-1:111122223333:log-group:${name}" }
        ]
      ]),
      flatten([
        for source in values(run.stack.gateway_deliveries.sources) : [
          for action in ["PutDeliverySource", "GetDeliverySource", "CreateDelivery", "TagResource", "DeleteDeliverySource"] :
          { action = "logs:${action}", resource = "arn:aws:logs:eu-north-1:111122223333:delivery-source:${source.name}" }
        ]
      ]),
      flatten([
        for destination in values(run.stack.gateway_deliveries.destinations) : [
          for action in ["PutDeliveryDestination", "GetDeliveryDestination", "CreateDelivery", "TagResource", "DeleteDeliveryDestination"] :
          { action = "logs:${action}", resource = "arn:aws:logs:eu-north-1:111122223333:delivery-destination:${destination.name}" }
        ]
      ]),
      [
        for action in ["CreateGatewayTarget", "GetGatewayTarget", "GetGateway", "UpdateGateway", "InvokeGateway", "AllowVendedLogDeliveryForResource", "DeleteGatewayTarget", "DeleteGateway"] :
        { action = "bedrock-agentcore:${action}", resource = "arn:aws:bedrock-agentcore:eu-north-1:111122223333:gateway/${run.stack.gateway_settings.gateway.name}-abcdefghij" }
      ],
      [
        for action in ["GetPolicyEngine", "CreatePolicy", "GetPolicy", "UpdatePolicy", "DeletePolicy", "DeletePolicyEngine"] :
        { action = "bedrock-agentcore:${action}", resource = "arn:aws:bedrock-agentcore:eu-north-1:111122223333:policy-engine/${run.stack.policy_documents.engine.name}-abcdefghij" }
      ],
      # At creation AgentCore checks TagResource on the placeholder `*`, before there is an ID.
      [
        for kind in ["gateway", "policy-engine"] :
        { action = "bedrock-agentcore:TagResource", resource = "arn:aws:bedrock-agentcore:eu-north-1:111122223333:${kind}/*" }
      ],
    )
  }

  assert {
    condition     = length(output.missing) == 0
    error_message = "The fragment rl-data-ci-apply.brief-14 does not allow: ${join("; ", output.missing)}"
  }
}

run "the_plan_role_may_read_every_resource" {
  command = plan

  module {
    source = "./tests/grants"
  }

  variables {
    statements = jsondecode(file("../../bootstrap/tests/golden/rl-data-ci-plan.brief-14.json")).statements
    needs = concat(
      [
        { action = "glue:GetDatabase", resource = "arn:aws:glue:eu-north-1:111122223333:database/${run.stack.serve_settings.database.name}" },
        { action = "athena:GetWorkGroup", resource = "arn:aws:athena:eu-north-1:111122223333:workgroup/${run.stack.serve_settings.workgroup.name}" },
        { action = "dynamodb:DescribeTable", resource = "arn:aws:dynamodb:eu-north-1:111122223333:table/${run.stack.serve_settings.budget.name}" },
        { action = "bedrock-agentcore:GetGateway", resource = "arn:aws:bedrock-agentcore:eu-north-1:111122223333:gateway/${run.stack.gateway_settings.gateway.name}-abcdefghij" },
        { action = "bedrock-agentcore:GetGatewayTarget", resource = "arn:aws:bedrock-agentcore:eu-north-1:111122223333:gateway/${run.stack.gateway_settings.gateway.name}-abcdefghij" },
        { action = "bedrock-agentcore:GetPolicyEngine", resource = "arn:aws:bedrock-agentcore:eu-north-1:111122223333:policy-engine/${run.stack.policy_documents.engine.name}-abcdefghij" },
        { action = "bedrock-agentcore:GetPolicy", resource = "arn:aws:bedrock-agentcore:eu-north-1:111122223333:policy-engine/${run.stack.policy_documents.engine.name}-abcdefghij" },
      ],
      [for name in concat([for p in values(run.stack.serve_settings.parameters) : p.name], keys(run.stack.shared_ids)) : { action = "ssm:GetParameter", resource = "arn:aws:ssm:eu-north-1:111122223333:parameter${name}" }],
      [
        for name in [
          run.stack.gateway_settings.targets.metric.function.name,
          run.stack.gateway_settings.targets.sql.function.name,
          run.stack.serve_settings.boundary.name,
        ] : { action = "lambda:GetFunction", resource = "arn:aws:lambda:eu-north-1:111122223333:function:${name}" }
      ],
      [for s in values(run.stack.gateway_deliveries.sources) : { action = "logs:GetDeliverySource", resource = "arn:aws:logs:eu-north-1:111122223333:delivery-source:${s.name}" }],
      [for d in values(run.stack.gateway_deliveries.destinations) : { action = "logs:GetDeliveryDestination", resource = "arn:aws:logs:eu-north-1:111122223333:delivery-destination:${d.name}" }],
    )
  }

  assert {
    condition     = length(output.missing) == 0
    error_message = "The fragment rl-data-ci-plan.brief-14 does not allow: ${join("; ", output.missing)}"
  }
}

run "the_tool_role_may_use_what_the_stack_creates" {
  command = plan

  module {
    source = "./tests/grants"
  }

  variables {
    statements = jsondecode(file("../../bootstrap/tests/golden/rl-data-tool-metric.json")).inline_policies["rl-data-tool-metric"].Statement
    needs = concat(
      [
        { action = "athena:StartQueryExecution", resource = "arn:aws:athena:eu-north-1:111122223333:workgroup/${run.stack.serve_settings.workgroup.name}" },
        { action = "glue:GetTable", resource = "arn:aws:glue:eu-north-1:111122223333:table/${run.stack.serve_settings.database.name}/srv_drill_runs" },
        { action = "s3:GetObject", resource = "${replace(run.stack.serve_settings.database.location, "s3://", "arn:aws:s3:::")}srv_drill_runs/data/x.parquet" },
        { action = "dynamodb:UpdateItem", resource = "arn:aws:dynamodb:eu-north-1:111122223333:table/${run.stack.serve_settings.budget.name}" },
        { action = "logs:PutLogEvents", resource = "arn:aws:logs:eu-north-1:111122223333:log-group:${run.stack.gateway_settings.targets.metric.log_group.name}:log-stream:x" },
        { action = "logs:PutLogEvents", resource = "arn:aws:logs:eu-north-1:111122223333:log-group:${run.stack.gateway_settings.targets.sql.log_group.name}:log-stream:x" },
      ],
      [for p in values(run.stack.serve_settings.parameters) : { action = "ssm:GetParameters", resource = "arn:aws:ssm:eu-north-1:111122223333:parameter${p.name}" }],
    )
  }

  assert {
    condition     = length(output.missing) == 0
    error_message = "The role rl-data-tool-metric may not: ${join("; ", output.missing)}"
  }
}

run "the_gateway_role_may_invoke_the_tool_and_ask_the_engine" {
  command = plan

  module {
    source = "./tests/grants"
  }

  variables {
    statements = jsondecode(file("../../bootstrap/tests/golden/rl-data-gateway.json")).inline_policies["rl-data-gateway"].Statement
    needs = [
      { action = "lambda:InvokeFunction", resource = "arn:aws:lambda:eu-north-1:111122223333:function:${run.stack.gateway_settings.targets.metric.function.name}" },
      { action = "lambda:InvokeFunction", resource = "arn:aws:lambda:eu-north-1:111122223333:function:${run.stack.gateway_settings.targets.sql.function.name}" },
      { action = "bedrock-agentcore:GetPolicyEngine", resource = "arn:aws:bedrock-agentcore:eu-north-1:111122223333:policy-engine/${run.stack.policy_documents.engine.name}-abcdefghij" },
      { action = "bedrock-agentcore:AuthorizeAction", resource = "arn:aws:bedrock-agentcore:eu-north-1:111122223333:policy-engine/${run.stack.policy_documents.engine.name}-abcdefghij" },
      { action = "bedrock-agentcore:AuthorizeAction", resource = "arn:aws:bedrock-agentcore:eu-north-1:111122223333:gateway/${run.stack.gateway_settings.gateway.name}-abcdefghij" },
    ]
  }

  assert {
    condition     = length(output.missing) == 0
    error_message = "The role rl-data-gateway may not: ${join("; ", output.missing)}"
  }
}

run "the_gateway_role_may_not_invoke_the_boundary_function" {
  command = plan

  module {
    source = "./tests/grants"
  }

  variables {
    statements = jsondecode(file("../../bootstrap/tests/golden/rl-data-gateway.json")).inline_policies["rl-data-gateway"].Statement
    needs = [
      { action = "lambda:InvokeFunction", resource = "arn:aws:lambda:eu-north-1:111122223333:function:${run.stack.serve_settings.boundary.name}" },
    ]
  }

  # Also the proof that tests/grants can say no.
  assert {
    condition     = length(output.missing) == 1
    error_message = "The gateway's role may invoke the boundary function, so a target could reach it."
  }
}
