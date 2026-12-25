# Runs with a mocked provider: no AWS credentials, no call to AWS. ci.yml runs it on every pull request.
#
# Every role and every managed policy, rendered for account 111122223333, equals its golden file. So a
# change of a right is visible in the review as the whole rendered policy, also when another brief makes it.
# What must never be in a golden file is checked by bootstrap/rules.py (tests/test_bootstrap_rules.py).
# To write the golden files: python -m bootstrap.golden --write, from brief-11/.

mock_provider "aws" {
  mock_data "aws_caller_identity" {
    defaults = {
      account_id = "111122223333"
      arn        = "arn:aws:iam::111122223333:user/reader"
      user_id    = "reader"
    }
  }
  mock_data "aws_iam_openid_connect_provider" {
    defaults = {
      arn = "arn:aws:iam::111122223333:oidc-provider/token.actions.githubusercontent.com"
    }
  }
}

variables {
  owner_read_only_arns = ["arn:aws:iam::111122223333:user/reader"]
  owner_operator_arns  = ["arn:aws:iam::111122223333:user/owner"]
}

run "golden_files" {
  command = plan

  assert {
    condition = (
      toset(keys(output.role_documents)) == toset([for f in fileset("tests/golden", "*.json") : trimsuffix(f, ".json")])
      && toset(keys(output.managed_documents)) == toset([for f in fileset("tests/golden/managed", "*.json") : trimsuffix(f, ".json")])
    )
    error_message = "Every role and every managed policy has exactly one golden file."
  }

  assert {
    condition = alltrue([
      for name, doc in output.role_documents :
      jsonencode(doc) == jsonencode(try(jsondecode(file("tests/golden/${name}.json")), null))
    ])
    error_message = "Rendered roles: ${jsonencode({ for name, doc in output.role_documents : name => doc if jsonencode(doc) != jsonencode(try(jsondecode(file("tests/golden/${name}.json")), null)) })}"
  }

  assert {
    condition = alltrue([
      for name, doc in output.managed_documents :
      jsonencode(doc) == jsonencode(try(jsondecode(file("tests/golden/managed/${name}.json")), null))
    ])
    error_message = "Rendered managed policies: ${jsonencode({ for name, doc in output.managed_documents : name => doc if jsonencode(doc) != jsonencode(try(jsondecode(file("tests/golden/managed/${name}.json")), null)) })}"
  }
}

run "attachments_are_exclusive" {
  # With the mocked provider this creates nothing; the ARNs of the policies are known only after an apply.
  command = apply

  assert {
    condition = alltrue([
      for name, doc in output.role_documents :
      jsonencode(sort(aws_iam_role_policy_attachments_exclusive.this[name].policy_arns)) == jsonencode(sort([for key in doc.managed_policies : aws_iam_policy.part[key].arn]))
      && jsonencode(doc.exclusive_inline) == jsonencode([name])
    ])
    error_message = "A role has its one inline policy and the managed policies of its golden file, nothing else."
  }
}

run "refuses_the_account_root" {
  command = plan
  variables {
    owner_read_only_arns = ["arn:aws:iam::111122223333:root"]
  }
  expect_failures = [var.owner_read_only_arns]
}

run "refuses_a_wildcard_operator" {
  command = plan
  variables {
    owner_operator_arns = ["arn:aws:iam::111122223333:user/*"]
  }
  expect_failures = [var.owner_operator_arns]
}

run "refuses_no_operator" {
  command = plan
  variables {
    owner_operator_arns = []
  }
  expect_failures = [var.owner_operator_arns]
}

run "refuses_the_read_only_identity_as_operator" {
  command = plan
  variables {
    owner_operator_arns = ["arn:aws:iam::111122223333:user/reader"]
  }
  expect_failures = [var.owner_operator_arns]
}

run "a_held_back_role_is_in_no_resource" {
  command = plan
  variables {
    held_back_file = "tests/held-back/one.yaml"
  }

  assert {
    condition = alltrue([
      for name in keys(local.held_back) :
      !contains(keys(aws_iam_role.this), name)
      && !contains(keys(aws_iam_role_policy.this), name)
      && !contains(keys(aws_iam_role_policies_exclusive.this), name)
      && !contains(keys(aws_iam_role_policy_attachments_exclusive.this), name)
      && !strcontains(jsonencode(local.pass_statements), "role/rl/data/${name}\"")
    ])
    error_message = "A role of held-back.yaml is planned, or can be passed to a service."
  }
}

run "an_approved_role_gets_its_pass_role_from_its_trust" {
  command = plan

  assert {
    condition = (
      contains(keys(aws_iam_role.this), "rl-data-action")
      && contains(
        one([for s in local.pass_statements : s.Resource if s.Sid == "PassToStatesService"]),
        "arn:aws:iam::111122223333:role/rl/data/rl-data-action"
      )
    )
    error_message = "Without the line in held-back.yaml, rl-data-action is created and passed to states.amazonaws.com."
  }

  assert {
    condition     = contains(keys(aws_iam_role.this), "rl-data-ci-action") && !strcontains(jsonencode(local.pass_statements), "rl-data-ci-")
    error_message = "A role of a workflow is never passed to a service, held back or not."
  }
}

run "refuses_a_stale_name_in_the_list" {
  command = plan
  variables {
    held_back_file = "tests/held-back/stale.yaml"
  }
  expect_failures = [var.held_back_file]
}

# The gateway of Brief 14 writes its decisions to one log group and its traces to X-Ray (deliveries.tf).
run "delivery_policies_cover_only_the_one_gateway" {
  command = plan

  assert {
    condition = (
      jsondecode(aws_cloudwatch_log_resource_policy.gateway_logs.policy_document).Statement[0].Resource
      == "arn:aws:logs:eu-north-1:111122223333:log-group:/aws/vendedlogs/bedrock-agentcore/gateway/APPLICATION_LOGS/rl-data-tools:log-stream:*"
    )
    error_message = "The log delivery writes to the log group of rl-data-tools only."
  }

  assert {
    condition = (
      jsondecode(aws_xray_resource_policy.gateway_traces.policy_document).Statement[0].Condition.ArnLike["aws:SourceArn"]
      == "arn:aws:logs:eu-north-1:111122223333:delivery-source:rl-data-tools-traces"
      && jsondecode(aws_xray_resource_policy.gateway_traces.policy_document).Statement[0].Condition.StringEquals["aws:SourceAccount"] == "111122223333"
    )
    error_message = "Only the trace delivery source of this account may send traces."
  }
}
