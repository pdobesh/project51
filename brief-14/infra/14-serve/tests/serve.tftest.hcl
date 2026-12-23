# The database, the workgroup, the budget table, the parameters and the boundary function, with a mocked
# provider: no AWS credentials, no network calls to AWS. The asserts read output.serve_settings, which
# holds configuration only, so every value is known at plan time.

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

run "the_database_lies_under_serve_of_the_lake_bucket" {
  command = plan

  assert {
    condition = (
      output.serve_settings.database.name == "rl_serve"
      && output.serve_settings.database.location == "s3://rl-data-lake-111122223333-eu-north-1/serve/"
    )
    error_message = "The database is rl_serve, the name in the semantic file, under serve/ of the lake bucket."
  }
}

run "the_workgroup_limits_every_query" {
  command = plan

  assert {
    condition = (
      output.serve_settings.workgroup.name == "rl-data-agent"
      && output.serve_settings.workgroup.state == "ENABLED"
      && output.serve_settings.workgroup.enforced == true
      && output.serve_settings.workgroup.scan_limit == 100000000
    )
    error_message = "The workgroup rl-data-agent enforces its configuration and cancels a query at 100 MB."
  }

  # The budget reserves the most one query can scan. With a higher limit here a session could pass its
  # byte limit; with a lower one it would be charged too much while the query runs.
  assert {
    condition = output.serve_settings.workgroup.scan_limit == (
      tonumber(regex("(?m)^RESERVE_BYTES = ([0-9]+) \\* MB", file("${path.module}/../../gateway/functions/metric/budget.py"))[0])
      * tonumber(replace(regex("(?m)^MB = ([0-9_]+)$", file("${path.module}/../../gateway/functions/metric/budget.py"))[0], "_", ""))
    )
    error_message = "The scan limit of the workgroup and RESERVE_BYTES in gateway/functions/metric/budget.py differ."
  }

  assert {
    condition     = output.serve_settings.workgroup.managed == true && output.serve_settings.workgroup.result_config == 0
    error_message = "Query results are managed by Athena and no result bucket is named: the tool role has no S3 write."
  }

  assert {
    condition     = output.serve_settings.workgroup.force_destroy == true
    error_message = "A workgroup with query history can only be destroyed with force_destroy."
  }
}

run "the_budget_table_is_the_one_the_function_writes" {
  command = plan

  assert {
    condition = (
      output.serve_settings.budget.name == "rl-data-agent-budget"
      && output.serve_settings.budget.billing_mode == "PAY_PER_REQUEST"
      && output.serve_settings.budget.hash_key == "pk"
      && output.serve_settings.budget.range_key == null
      && jsonencode(output.serve_settings.budget.attributes) == jsonencode({ pk = "S" })
    )
    error_message = "The budget table is on demand with the string key pk (gateway/functions/metric/budget.py)."
  }

  assert {
    condition     = jsonencode(output.serve_settings.budget.ttl) == jsonencode({ expires_at = true })
    error_message = "Items expire by expires_at, or the table grows for ever."
  }
}

run "the_switch_starts_off_and_the_release_unknown" {
  command = plan

  assert {
    condition = (
      output.serve_settings.parameters.enabled.name == "/rl/data/agent/enabled"
      && output.serve_settings.parameters.enabled.value == "false"
      && output.serve_settings.parameters.enabled.allowed_pattern == "^(true|false)$"
    )
    error_message = "The switch exists and is off until the owner turns it on."
  }

  assert {
    condition = (
      output.serve_settings.parameters.release.name == "/rl/data/serve/release"
      && jsondecode(output.serve_settings.parameters.release.value).serve_release_id == null
    )
    error_message = "The release record starts without a release ID, so query_metric answers release_unknown until dbt wrote one."
  }

  assert {
    condition     = alltrue([for p in values(output.serve_settings.parameters) : p.type == "String"])
    error_message = "Both parameters are plain strings: the tool role has no KMS permission."
  }

  # The function reads these two names and no others.
  assert {
    condition = alltrue([
      for p in values(output.serve_settings.parameters) :
      strcontains(file("${path.module}/../../gateway/functions/metric/switch.py"), "\"${p.name}\"")
    ])
    error_message = "gateway/functions/metric/switch.py reads another parameter than the stack creates."
  }

  # A plan cannot show ignore_changes, and without it an apply would switch a stopped agent back on.
  assert {
    condition     = length(regexall("ignore_changes = \\[insecure_value\\]", file("${path.module}/main.tf"))) == 2
    error_message = "Both parameters must keep ignore_changes on their value."
  }
}

run "the_boundary_function_has_the_role_of_the_tool_and_no_way_in" {
  command = plan

  assert {
    condition = (
      output.serve_settings.boundary.name == "rl-data-fn-boundary"
      && output.serve_settings.boundary.handler == "gateway.functions.boundary.handler.lambda_handler"
      && output.serve_settings.boundary.runtime == "python3.12"
      && jsonencode(output.serve_settings.boundary.architectures) == jsonencode(["arm64"])
      && output.serve_settings.boundary.timeout == 60
      && output.serve_settings.boundary.vpc == 0
      && jsonencode(output.serve_settings.boundary.environment) == jsonencode({ LAKE_BUCKET = "rl-data-lake-111122223333-eu-north-1" })
    )
    error_message = "The boundary function runs its own handler for at most 60 seconds and knows the lake bucket only."
  }

  assert {
    condition = (
      output.serve_settings.boundary.role == "arn:aws:iam::111122223333:role/rl/data/rl-data-tool-metric"
      && output.serve_settings.boundary.role == output.gateway_settings.targets.metric.function.role
    )
    error_message = "Both functions must have the same role, or the boundary attempts prove nothing about the tool."
  }

  assert {
    condition = (
      !contains([for t in values(output.gateway_settings.targets) : t.function.name], output.serve_settings.boundary.name)
      && jsonencode(keys(output.gateway_settings.targets)) == jsonencode(["metric"])
    )
    error_message = "The gateway has the one target metric; the boundary function is not behind it."
  }

  # Nothing in the stack may give anybody a way to call a function: the gateway uses its own role, and the
  # owner invokes the boundary function by hand.
  assert {
    condition = alltrue([
      for name in concat(
        [for f in fileset(path.module, "*.tf") : "${path.module}/${f}"],
        [for f in fileset("${path.module}/../modules", "*/*.tf") : "${path.module}/../modules/${f}"],
      ) :
      length(regexall("resource \"aws_(lambda_permission|lambda_function_url|lambda_event_source_mapping|cloudwatch_event_rule|scheduler_schedule)\"", file(name))) == 0
    ])
    error_message = "The stack holds a trigger, a function URL or a resource policy of a function."
  }

  assert {
    condition = (
      output.serve_settings.boundary.created_log_group == "/aws/lambda/rl-data-fn-boundary"
      && output.serve_settings.boundary.log_group == output.serve_settings.boundary.created_log_group
      && output.serve_settings.boundary.retention_in_days == 7
    )
    error_message = "The log group of the boundary function is created here with 7 days of retention."
  }
}

run "every_resource_carries_the_lab_tags" {
  command = plan

  assert {
    condition = alltrue([
      for tags in concat(
        [
          output.serve_settings.database.tags,
          output.serve_settings.workgroup.tags,
          output.serve_settings.budget.tags,
          output.serve_settings.boundary.tags,
          output.serve_settings.boundary.log_group_tags,
          output.policy_documents.engine.tags,
          output.gateway_settings.gateway.tags,
        ],
        [for p in values(output.serve_settings.parameters) : p.tags],
        flatten([for t in values(output.gateway_settings.targets) : [t.function.tags, t.log_group.tags]]),
      ) : tags == tomap({ Project = "aws-reliability-lab", Repo = "project51", ManagedBy = "14-serve" })
    ])
    error_message = "A resource misses one of the three tags of docs/lab-settings.md. CreateGateway and CreatePolicyEngine are allowed only with Project."
  }
}

run "a_missing_metric_package_stops_the_plan" {
  command = plan

  variables {
    metric_package = "tests/fixtures/missing.zip"
  }

  expect_failures = [var.metric_package]
}

run "a_missing_boundary_package_stops_the_plan" {
  command = plan

  variables {
    boundary_package = "tests/fixtures/missing.zip"
  }

  expect_failures = [var.boundary_package]
}
