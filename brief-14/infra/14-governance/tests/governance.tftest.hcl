# The stack with a mocked provider: no AWS credentials, no network calls to AWS. These tests show what the
# configuration asks for. What Lake Formation makes of it is shown by tools/governance_matrix.py, live.

mock_provider "aws" {
  mock_data "aws_caller_identity" {
    defaults = {
      account_id = "111122223333"
      arn        = "arn:aws:iam::111122223333:user/reader"
      user_id    = "reader"
    }
  }

  mock_data "aws_iam_session_context" {
    defaults = {
      issuer_arn = "arn:aws:iam::111122223333:role/applier"
    }
  }

  mock_data "aws_glue_catalog_table" {
    defaults = {
      storage_descriptor = [{
        location = "s3://rl-data-lake-111122223333-eu-north-1/tables/rl_core/fct_agent_runs/0a1b2c3d"
        columns  = [{ name = "agent_run_id" }, { name = "first_request_sha256" }]
      }]
    }
  }

  mock_data "aws_lakeformation_data_lake_settings" {
    defaults = {
      admins                              = ["arn:aws:iam::111122223333:role/applier"]
      create_database_default_permissions = [{ permissions = ["ALL"], principal = "IAM_ALLOWED_PRINCIPALS" }]
      create_table_default_permissions    = [{ permissions = ["ALL"], principal = "IAM_ALLOWED_PRINCIPALS" }]
    }
  }
}

run "only_the_prefix_of_one_table_is_registered_and_in_hybrid_mode" {
  command = plan

  assert {
    condition     = output.governance_settings.location.arn == "arn:aws:s3:::rl-data-lake-111122223333-eu-north-1/tables/rl_core/fct_agent_runs"
    error_message = "A wider location would ask every role that creates tables in the lake for a data location permission."
  }

  assert {
    condition     = output.governance_settings.location.hybrid == true
    error_message = "Without hybrid mode every role that is not granted loses the table."
  }

  assert {
    condition     = output.governance_settings.location.role_arn == "arn:aws:iam::111122223333:role/rl/data/rl-data-lf-access"
    error_message = "The location uses the role of the bootstrap, not the service-linked role."
  }
}

run "the_filter_hides_one_column_and_no_row" {
  command = plan

  assert {
    condition = jsonencode(output.governance_settings.filter) == jsonencode([{
      name     = "fct_agent_runs_no_request_hash"
      table    = "rl_core.fct_agent_runs"
      excluded = ["first_request_sha256"]
      all_rows = 1
    }])
    error_message = "The filter excludes exactly first_request_sha256 of rl_core.fct_agent_runs and keeps every row."
  }

  # Read from the text: the provider computes the include list, so a plan with a mock does not know it.
  assert {
    condition     = length(regexall("(?m)^\\s*(column_names|filter_expression)\\s*=", file("${path.module}/main.tf"))) == 0
    error_message = "The filter has no include list and no row expression next to the exclude list."
  }
}

run "one_role_is_opted_in_for_one_table" {
  command = plan

  assert {
    condition = (
      jsonencode(output.governance_settings.opt_in.principals) == jsonencode(["arn:aws:iam::111122223333:role/rl/data/rl-data-core-reader"])
      && jsonencode(output.governance_settings.opt_in.tables) == jsonencode(["rl_core.fct_agent_runs"])
      && output.governance_settings.opt_in.databases == 0
    )
    error_message = "Every other role and every other table must stay on IAM: one principal, one table, no database."
  }
}

run "the_grants_are_the_two_that_are_needed" {
  command = plan

  assert {
    condition = (
      output.governance_settings.grants.reader.principal == "arn:aws:iam::111122223333:role/rl/data/rl-data-core-reader"
      && jsonencode(output.governance_settings.grants.reader.permissions) == jsonencode(["SELECT"])
      && jsonencode(output.governance_settings.grants.reader.on) == jsonencode(["rl_core.fct_agent_runs/fct_agent_runs_no_request_hash"])
    )
    error_message = "The reader gets SELECT through the filter and nothing on the table itself."
  }

  assert {
    condition = (
      output.governance_settings.grants.table_builder.principal == "arn:aws:iam::111122223333:role/rl/data/rl-data-ci-dbt"
      && jsonencode(output.governance_settings.grants.table_builder.permissions) == jsonencode(["DATA_LOCATION_ACCESS"])
      && jsonencode(output.governance_settings.grants.table_builder.on) == jsonencode([output.governance_settings.location.arn])
    )
    error_message = "dbt must stay able to create the table under the registered location, and gets no more than that."
  }
}

# The list of resource types is closed: a new one must be added here, with a reason.
run "nothing_account_wide_is_managed" {
  command = plan

  assert {
    condition = toset(flatten(regexall("(?m)^resource \"([a-z0-9_]+)\"", join("\n", [for f in fileset(path.module, "*.tf") : file("${path.module}/${f}")])))) == toset([
      "aws_athena_workgroup",
      "aws_lakeformation_data_cells_filter",
      "aws_lakeformation_opt_in",
      "aws_lakeformation_permissions",
      "aws_lakeformation_resource",
    ])
    error_message = "The stack may not manage the data lake settings, IAM, S3 or the Glue catalog."
  }

  assert {
    condition     = length(regexall("(?m)^\\s*principal\\s*=\\s*\"(IAM_ALLOWED|[0-9]+:IAM)", file("${path.module}/main.tf"))) == 0
    error_message = "The stack never grants or revokes anything for IAMAllowedPrincipals or for all principals."
  }

  # The boundary of rl_serve is IAM alone.
  assert {
    condition = length([
      for line in split("\n", file("${path.module}/main.tf")) : line
      if !startswith(trimspace(line), "#") && length(regexall("rl_serve|serve/|rl-data-tool-metric|rl-data-agent", line)) > 0
    ]) == 0
    error_message = "This stack must not touch the serving layer."
  }
}

run "the_reader_queries_in_its_own_workgroup" {
  command = plan

  assert {
    condition = (
      output.governance_settings.workgroup.name == "rl-data-governance"
      && output.governance_settings.workgroup.enforced == true
      && output.governance_settings.workgroup.managed == true
      && output.governance_settings.workgroup.scan_limit == 100000000
    )
    error_message = "Shared results would show the reader the column; managed results need no S3 permission."
  }

  assert {
    condition = jsonencode(output.governance_settings.workgroup.tags) == jsonencode({
      ManagedBy = "14-governance"
      Project   = "aws-reliability-lab"
      Repo      = "project51"
    })
    error_message = "The lab's three tags."
  }
}

run "changed_defaults_for_new_tables_stop_the_plan" {
  command = plan

  override_data {
    target = data.aws_lakeformation_data_lake_settings.current
    values = {
      admins                              = ["arn:aws:iam::111122223333:role/applier"]
      create_database_default_permissions = [{ permissions = ["ALL"], principal = "IAM_ALLOWED_PRINCIPALS" }]
      create_table_default_permissions    = []
    }
  }

  expect_failures = [aws_lakeformation_resource.table]
}

run "a_deployer_that_is_no_administrator_stops_the_plan" {
  command = plan

  override_data {
    target = data.aws_lakeformation_data_lake_settings.current
    values = {
      admins                              = ["arn:aws:iam::111122223333:role/somebody-else"]
      create_database_default_permissions = [{ permissions = ["ALL"], principal = "IAM_ALLOWED_PRINCIPALS" }]
      create_table_default_permissions    = [{ permissions = ["ALL"], principal = "IAM_ALLOWED_PRINCIPALS" }]
    }
  }

  expect_failures = [aws_lakeformation_resource.table]
}

run "a_renamed_column_stops_the_plan" {
  command = plan

  override_data {
    target = data.aws_glue_catalog_table.core[0]
    values = {
      storage_descriptor = [{
        location = "s3://rl-data-lake-111122223333-eu-north-1/tables/rl_core/fct_agent_runs/0a1b2c3d"
        columns  = [{ name = "agent_run_id" }, { name = "request_sha256" }]
      }]
    }
  }

  expect_failures = [aws_lakeformation_resource.table]
}

run "a_table_elsewhere_stops_the_plan" {
  command = plan

  override_data {
    target = data.aws_glue_catalog_table.core[0]
    values = {
      storage_descriptor = [{
        location = "s3://rl-data-lake-111122223333-eu-north-1/pr/7/fct_agent_runs/0a1b2c3d"
        columns  = [{ name = "agent_run_id" }, { name = "first_request_sha256" }]
      }]
    }
  }

  expect_failures = [aws_lakeformation_resource.table]
}

# The destroy itself is not run here: a mock cannot show what AWS does without the table.
run "table_gone_cannot_create_anything" {
  command = plan

  variables {
    table_gone = true
  }

  expect_failures = [aws_lakeformation_resource.table]
}
