# The five Cedar policies, and the names of the stack against the roles of the shared bootstrap, with a mocked
# provider: no AWS credentials, no network calls to AWS.
#
# The account and the gateway ID are those of gateway/policies/render.py. Each statement Terraform renders must
# then equal its golden file in gateway/tests/rendered/, which gateway/tests/test_policies.py compares with the
# Python render.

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

run "each_statement_is_its_golden_render" {
  command = plan

  assert {
    condition = (
      length(output.policy_documents) == 5
      && sort(keys(output.policy_documents)) == sort([
        for name in fileset("${path.module}/../../gateway/policies", "*.cedar.tftpl") : trimsuffix(name, ".cedar.tftpl")
      ])
    )
    error_message = "Every template in gateway/policies/ is one policy, and every policy has its template."
  }

  assert {
    condition = alltrue([
      for name, policy in output.policy_documents :
      jsonencode(policy.statements) == jsonencode([[file("${path.module}/../../gateway/tests/rendered/${name}.cedar")]])
    ])
    error_message = "A rendered statement differs from gateway/tests/rendered/<name>.cedar: run python -m gateway.policies.render --check."
  }

  assert {
    condition = alltrue([
      for name, policy in output.policy_documents :
      policy.name == name && policy.validation_mode == "FAIL_ON_ANY_FINDINGS" && length(policy.description) > 0
      && policy.policy_engine_id == "rl_data_tools-abcdefghij"
    ])
    error_message = "Every policy has the name of its template, a description, the strict validation, and is in Brief 14's engine."
  }
}

run "the_policies_wait_for_the_target" {
  command = plan

  # A plan cannot show the order, and without it the analyzer may see a policy before its tool.
  assert {
    condition     = length(regexall("(?m)^  depends_on = \\[module\\.evidence\\]$", file("${path.module}/policies.tf"))) == 1
    error_message = "The policies must depend on the module that creates the target."
  }
}

# The runs below ask the golden policies of the bootstrap about the names this stack really uses. A name that no
# policy covers would otherwise fail only at the owner's first apply. The helper of Brief 14 compares action and
# resource, not conditions. bootstrap/policies/README.md has the reason for every action.

run "stack" {
  command = plan
}

run "the_fragment_of_this_brief_lets_apply_manage_the_function_and_its_log_group" {
  command = plan

  module {
    source = "../../../brief-14/infra/14-serve/tests/grants"
  }

  variables {
    statements = jsondecode(file("../../bootstrap/tests/golden/rl-data-ci-apply.brief-15.json")).statements
    needs = concat(
      [
        for action in [
          "CreateFunction", "TagResource", "GetFunction", "ListTags", "ListVersionsByFunction", "GetFunctionCodeSigningConfig",
          "UpdateFunctionCode", "UpdateFunctionConfiguration", "DeleteFunction",
        ] :
        { action = "lambda:${action}", resource = "arn:aws:lambda:eu-north-1:111122223333:function:${nonsensitive(run.stack.target_settings.function.name)}" }
      ],
      # AWS documents two forms of the ARN for these three; the tag actions take the first one only.
      flatten([
        for suffix in ["", ":*"] : [
          for action in ["CreateLogGroup", "PutRetentionPolicy", "DeleteLogGroup"] :
          { action = "logs:${action}", resource = "arn:aws:logs:eu-north-1:111122223333:log-group:${nonsensitive(run.stack.target_settings.log_group.name)}${suffix}" }
        ]
      ]),
      [
        for action in ["TagResource", "ListTagsForResource"] :
        { action = "logs:${action}", resource = "arn:aws:logs:eu-north-1:111122223333:log-group:${nonsensitive(run.stack.target_settings.log_group.name)}" }
      ],
      # ids.tf
      [
        for name in ["id", "policy-engine-id"] :
        { action = "ssm:GetParameter", resource = "arn:aws:ssm:eu-north-1:111122223333:parameter/rl/data/gateway/${name}" }
      ],
    )
  }

  assert {
    condition     = length(output.missing) == 0
    error_message = "The fragment rl-data-ci-apply.brief-15 does not allow: ${join("; ", output.missing)}"
  }
}

run "the_fragment_of_this_brief_lets_plan_read_the_function_and_its_log_group" {
  command = plan

  module {
    source = "../../../brief-14/infra/14-serve/tests/grants"
  }

  variables {
    statements = jsondecode(file("../../bootstrap/tests/golden/rl-data-ci-plan.brief-15.json")).statements
    needs = concat(
      [
        for action in ["GetFunction", "ListTags", "ListVersionsByFunction", "GetFunctionCodeSigningConfig"] :
        { action = "lambda:${action}", resource = "arn:aws:lambda:eu-north-1:111122223333:function:${nonsensitive(run.stack.target_settings.function.name)}" }
      ],
      [{ action = "logs:ListTagsForResource", resource = "arn:aws:logs:eu-north-1:111122223333:log-group:${nonsensitive(run.stack.target_settings.log_group.name)}" }],
      # ids.tf
      [
        for name in ["id", "policy-engine-id"] :
        { action = "ssm:GetParameter", resource = "arn:aws:ssm:eu-north-1:111122223333:parameter/rl/data/gateway/${name}" }
      ],
    )
  }

  assert {
    condition     = length(output.missing) == 0
    error_message = "The fragment rl-data-ci-plan.brief-15 does not allow: ${join("; ", output.missing)}"
  }
}

# The fragments of this brief leave out what Brief 14's fragments give the same two roles. If Brief 14 narrows
# them to its own target or policies, these two runs fail and the actions have to come here.
run "the_fragment_of_brief_14_lets_apply_manage_the_target_and_the_policies" {
  command = plan

  module {
    source = "../../../brief-14/infra/14-serve/tests/grants"
  }

  variables {
    statements = jsondecode(file("../../../brief-14/bootstrap/tests/golden/rl-data-ci-apply.brief-14.json")).statements
    needs = concat(
      [
        for action in ["CreateGatewayTarget", "GetGatewayTarget", "UpdateGatewayTarget", "DeleteGatewayTarget", "InvokeGateway"] :
        { action = "bedrock-agentcore:${action}", resource = "arn:aws:bedrock-agentcore:eu-north-1:111122223333:gateway/rl-data-tools-abcdefghij" }
      ],
      [{ action = "bedrock-agentcore:CreatePolicy", resource = "arn:aws:bedrock-agentcore:eu-north-1:111122223333:policy-engine/rl_data_tools-abcdefghij" }],
      flatten([
        for name in nonsensitive(keys(run.stack.policy_documents)) : [
          for action in ["GetPolicy", "UpdatePolicy", "DeletePolicy"] :
          { action = "bedrock-agentcore:${action}", resource = "arn:aws:bedrock-agentcore:eu-north-1:111122223333:policy-engine/rl_data_tools-abcdefghij/policy/${name}-abcdefghij" }
        ]
      ]),
      [{ action = "logs:DescribeLogGroups", resource = "arn:aws:logs:eu-north-1:111122223333:log-group:${nonsensitive(run.stack.target_settings.log_group.name)}" }],
    )
  }

  assert {
    condition     = length(output.missing) == 0
    error_message = "The fragment rl-data-ci-apply.brief-14 no longer allows: ${join("; ", output.missing)}"
  }
}

run "the_fragment_of_brief_14_lets_plan_read_the_target_and_the_policies" {
  command = plan

  module {
    source = "../../../brief-14/infra/14-serve/tests/grants"
  }

  variables {
    statements = jsondecode(file("../../../brief-14/bootstrap/tests/golden/rl-data-ci-plan.brief-14.json")).statements
    needs = concat(
      [
        { action = "bedrock-agentcore:GetGatewayTarget", resource = "arn:aws:bedrock-agentcore:eu-north-1:111122223333:gateway/rl-data-tools-abcdefghij" },
        { action = "logs:DescribeLogGroups", resource = "arn:aws:logs:eu-north-1:111122223333:log-group:${nonsensitive(run.stack.target_settings.log_group.name)}" },
      ],
      [
        for name in nonsensitive(keys(run.stack.policy_documents)) :
        { action = "bedrock-agentcore:GetPolicy", resource = "arn:aws:bedrock-agentcore:eu-north-1:111122223333:policy-engine/rl_data_tools-abcdefghij/policy/${name}-abcdefghij" }
      ],
    )
  }

  assert {
    condition     = length(output.missing) == 0
    error_message = "The fragment rl-data-ci-plan.brief-14 no longer allows: ${join("; ", output.missing)}"
  }
}

run "the_fragment_of_this_brief_reaches_no_function_and_no_log_of_another_brief" {
  command = plan

  module {
    source = "../../../brief-14/infra/14-serve/tests/grants"
  }

  variables {
    statements = jsondecode(file("../../bootstrap/tests/golden/rl-data-ci-apply.brief-15.json")).statements
    needs = [
      { action = "lambda:UpdateFunctionCode", resource = "arn:aws:lambda:eu-north-1:111122223333:function:rl-data-tool-metric" },
      { action = "lambda:UpdateFunctionCode", resource = "arn:aws:lambda:eu-north-1:111122223333:function:rl-data-tool-evidence-other" },
      { action = "logs:DeleteLogGroup", resource = "arn:aws:logs:eu-north-1:111122223333:log-group:/aws/lambda/rl-data-tool-metric" },
      { action = "logs:DeleteLogGroup", resource = "arn:aws:logs:eu-north-1:111122223333:log-group:/aws/lambda/rl-data-tool-evidence-other" },
    ]
  }

  # Also the proof that the helper can say no.
  assert {
    condition     = length(output.missing) == 4
    error_message = "The apply fragment of this brief covers more than its own function and log group."
  }
}

run "the_functions_role_may_use_the_workgroup_and_the_log_group" {
  command = plan

  module {
    source = "../../../brief-14/infra/14-serve/tests/grants"
  }

  variables {
    # Allow only: the helper does not know a Deny, and this role has one.
    statements = [
      for s in jsondecode(file("../../bootstrap/tests/golden/rl-data-tool-evidence.json")).inline_policies["rl-data-tool-evidence"].Statement : s
      if s.Effect == "Allow"
    ]
    needs = [
      { action = "athena:StartQueryExecution", resource = "arn:aws:athena:eu-north-1:111122223333:workgroup/${nonsensitive(run.stack.target_settings.function.environment.WORKGROUP)}" },
      { action = "logs:PutLogEvents", resource = "arn:aws:logs:eu-north-1:111122223333:log-group:${nonsensitive(run.stack.target_settings.log_group.name)}:log-stream:x" },
    ]
  }

  assert {
    condition     = length(output.missing) == 0 && run.stack.target_settings.function.role == "arn:aws:iam::111122223333:role/rl/data/rl-data-tool-evidence"
    error_message = "The function has another role than rl-data-tool-evidence, or that role may not: ${join("; ", output.missing)}"
  }
}

run "the_gateways_role_may_invoke_the_function" {
  command = plan

  module {
    source = "../../../brief-14/infra/14-serve/tests/grants"
  }

  variables {
    statements = jsondecode(file("../../bootstrap/tests/golden/rl-data-gateway.brief-15.json")).statements
    needs = [
      { action = "lambda:InvokeFunction", resource = "arn:aws:lambda:eu-north-1:111122223333:function:${nonsensitive(run.stack.target_settings.function.name)}" },
    ]
  }

  assert {
    condition     = length(output.missing) == 0
    error_message = "The fragment rl-data-gateway.brief-15 does not allow: ${join("; ", output.missing)}"
  }
}
