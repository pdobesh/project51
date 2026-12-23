# Runs with a mocked provider: no AWS credentials, no call to AWS. Every run only plans.

mock_provider "aws" {
  # Gives the ARNs below already in the plan; otherwise they are unknown until the resources exist.
  override_during = plan

  mock_data "aws_caller_identity" {
    defaults = { account_id = "111122223333" }
  }

  override_data {
    target = data.aws_iam_role.care["rl-data-table-care"]
    values = { path = "/rl/data/", arn = "arn:aws:iam::111122223333:role/rl/data/rl-data-table-care" }
  }

  override_data {
    target = data.aws_iam_role.care["rl-data-events-care"]
    values = { path = "/rl/data/", arn = "arn:aws:iam::111122223333:role/rl/data/rl-data-events-care" }
  }

  override_resource {
    target = aws_sfn_state_machine.table_care
    values = { arn = "arn:aws:states:eu-north-1:111122223333:stateMachine:rl-data-table-care" }
  }
}

run "tags_reach_every_resource" {
  command = plan

  # A mocked provider does not show default_tags on the resources, so the file is the evidence.
  assert {
    condition = (
      local.tags == { Project = "aws-reliability-lab", Repo = "project51", ManagedBy = "11-lake" }
      && can(regex("default_tags \\{\\s+tags = local\\.tags\\s+\\}", file("providers.tf")))
    )
    error_message = "The provider gives every resource the three tags of docs/lab-settings.md."
  }
}

run "buckets" {
  command = plan

  assert {
    condition = join(",", sort([for b in aws_s3_bucket.this : b.bucket])) == join(",", [
      "rl-data-athena-results-111122223333-eu-north-1",
      "rl-data-lake-111122223333-eu-north-1",
      "rl-data-raw-111122223333-eu-north-1",
    ])
    error_message = "Three buckets with the names of reference-data-stack.md 4.1."
  }

  assert {
    condition     = alltrue([for b in aws_s3_bucket.this : b.force_destroy == false])
    error_message = "force_destroy is always false (docs/lab-settings.md)."
  }

  assert {
    condition = length(aws_s3_bucket_public_access_block.this) == 3 && alltrue([
      for b in aws_s3_bucket_public_access_block.this :
      b.block_public_acls && b.block_public_policy && b.ignore_public_acls && b.restrict_public_buckets
    ])
    error_message = "Public access is blocked on every bucket, in all four ways."
  }

  assert {
    condition = (
      length(aws_s3_bucket_ownership_controls.this) == 3
      && alltrue([for b in aws_s3_bucket_ownership_controls.this : b.rule[0].object_ownership == "BucketOwnerEnforced"])
      && length(aws_s3_bucket_server_side_encryption_configuration.this) == 3
      && alltrue([
        for b in aws_s3_bucket_server_side_encryption_configuration.this :
        one(one(b.rule).apply_server_side_encryption_by_default).sse_algorithm == "AES256"
      ])
    )
    error_message = "ACLs off and SSE-S3 on every bucket."
  }

  assert {
    condition = length(aws_s3_bucket_policy.tls_only) == 3 && alltrue([
      for name, p in aws_s3_bucket_policy.tls_only :
      jsondecode(p.policy).Statement == [{
        Sid       = "DenyWithoutTls"
        Effect    = "Deny"
        Principal = "*"
        Action    = "s3:*"
        Resource = [
          "arn:aws:s3:::rl-data-${name}-111122223333-eu-north-1",
          "arn:aws:s3:::rl-data-${name}-111122223333-eu-north-1/*",
        ]
        Condition = { Bool = { "aws:SecureTransport" = "false" } }
      }]
    ])
    error_message = "Every bucket refuses a request without TLS, and its policy says nothing else."
  }

  assert {
    condition = (
      aws_s3_bucket_versioning.raw.versioning_configuration[0].status == "Enabled"
      && aws_s3_bucket_notification.raw.eventbridge == true
    )
    error_message = "The raw bucket keeps versions and sends its events to EventBridge."
  }

  assert {
    condition = (
      length(aws_s3_bucket_lifecycle_configuration.results.rule) == 1
      && aws_s3_bucket_lifecycle_configuration.results.rule[0].status == "Enabled"
      && aws_s3_bucket_lifecycle_configuration.results.rule[0].expiration[0].days == 7
    )
    error_message = "Query results expire after 7 days."
  }
}

run "databases_and_table" {
  command = plan

  variables {
    sources_file = "tests/fixtures/sources.yaml"
  }

  assert {
    condition     = join(",", sort([for d in aws_glue_catalog_database.this : d.name])) == "rl_core,rl_mart,rl_ops,rl_raw,rl_stg"
    error_message = "The five databases of 11-lake; rl_serve belongs to Brief 14."
  }

  assert {
    condition = (
      aws_glue_catalog_table.events.database_name == "rl_raw"
      && aws_glue_catalog_table.events.name == "events"
      && aws_glue_catalog_table.events.table_type == "EXTERNAL_TABLE"
      && aws_glue_catalog_table.events.storage_descriptor[0].location == "s3://rl-data-raw-111122223333-eu-north-1/incoming/"
      && aws_glue_catalog_table.events.storage_descriptor[0].ser_de_info[0].serialization_library == "org.openx.data.jsonserde.JsonSerDe"
    )
    error_message = "rl_raw.events is an external JSON table over incoming/ of the raw bucket."
  }

  assert {
    condition     = aws_glue_catalog_table.events.storage_descriptor[0].ser_de_info[0].parameters == tomap({ "ignore.malformed.json" = "true" })
    error_message = "A broken line does not stop the queries on its source and day (until probe test C15 says otherwise)."
  }

  assert {
    condition = join(",", sort([for c in aws_glue_catalog_table.events.storage_descriptor[0].columns : "${c.name}:${c.type}"])) == join(",", sort([
      "event_id:string", "event_type:string", "source_repo:string", "source_commit:string", "source_path:string",
      "content_sha256:string", "schema_version:int", "occurred_at:string", "synthetic:boolean", "payload:string",
    ]))
    error_message = "The columns are those of data-interfaces-v1.md section 7."
  }

  assert {
    condition = (
      join(",", [for k in aws_glue_catalog_table.events.partition_keys : "${k.name}:${k.type}"]) == "source:string,dt:string"
      && aws_glue_catalog_table.events.parameters["projection.enabled"] == "true"
      && aws_glue_catalog_table.events.parameters["projection.source.type"] == "enum"
      && aws_glue_catalog_table.events.parameters["projection.source.values"] == "test_a,test_b"
      && aws_glue_catalog_table.events.parameters["projection.dt.type"] == "date"
      && aws_glue_catalog_table.events.parameters["projection.dt.format"] == "yyyy-MM-dd"
      && aws_glue_catalog_table.events.parameters["projection.dt.range"] == "2026-10-01,NOW+1DAYS"
    )
    error_message = "Projection on source, with the sorted keys of the file and no spaces, and on dt."
  }
}

run "projection_uses_the_committed_list" {
  command = plan

  assert {
    condition = (
      aws_glue_catalog_table.events.parameters["projection.source.values"]
      == join(",", sort(keys(yamldecode(file("../../collectors/sources.yaml")).sources)))
    )
    error_message = "By default the sources are those of collectors/sources.yaml."
  }
}

run "bad_source_name_is_refused" {
  command = plan

  variables {
    sources_file = "tests/fixtures/bad_sources.yaml"
  }

  expect_failures = [var.sources_file]
}

run "bad_first_day_is_refused" {
  command = plan

  variables {
    events_first_day = "2026-13-01"
  }

  expect_failures = [var.events_first_day]
}

run "workgroups" {
  command = plan

  assert {
    condition = {
      for w in aws_athena_workgroup.this :
      w.name => "${w.configuration[0].bytes_scanned_cutoff_per_query} ${w.configuration[0].result_configuration[0].output_location}"
      } == {
      "rl-data-etl" = "1000000000 s3://rl-data-athena-results-111122223333-eu-north-1/etl/"
      "rl-data-ci"  = "100000000 s3://rl-data-athena-results-111122223333-eu-north-1/ci/"
    }
    error_message = "Two workgroups: 1 GB with etl/, 100 MB with ci/."
  }

  assert {
    condition = alltrue([
      for w in aws_athena_workgroup.this :
      w.state == "ENABLED"
      && w.force_destroy
      && w.configuration[0].enforce_workgroup_configuration
      && w.configuration[0].publish_cloudwatch_metrics_enabled
      && w.configuration[0].engine_version[0].selected_engine_version == "Athena engine version 3"
    ])
    error_message = "Enforced, metrics on, deletable with history, engine version 3 by name and not AUTO."
  }
}

run "table_care" {
  command = plan

  variables {
    care_tables = ["dim_task", "fct_drill_runs"]
  }

  assert {
    condition = (
      aws_sfn_state_machine.table_care.name == "rl-data-table-care"
      && aws_sfn_state_machine.table_care.type == "STANDARD"
      && aws_sfn_state_machine.table_care.role_arn == "arn:aws:iam::111122223333:role/rl/data/rl-data-table-care"
    )
    error_message = "One standard machine under rl-data-table-care."
  }

  assert {
    condition = (
      jsondecode(aws_sfn_state_machine.table_care.definition).States.EachTable.Items == ["dim_task", "fct_drill_runs"]
      && jsondecode(aws_sfn_state_machine.table_care.definition).States.EachTable.MaxConcurrency == 1
    )
    error_message = "The tables of the variable, one after another."
  }

  assert {
    condition = [
      for s in jsondecode(aws_sfn_state_machine.table_care.definition).States.EachTable.ItemProcessor.States :
      [s.Arguments.QueryString, s.Arguments.WorkGroup, s.Catch[0].ErrorEquals[0], s.Catch[0].Next] if s.Type == "Task"
      ] == [
      ["{% 'OPTIMIZE rl_core.' & $states.input & ' REWRITE DATA USING BIN_PACK' %}", "rl-data-etl", "States.ALL", "TableDone"],
      ["{% 'VACUUM rl_core.' & $states.input %}", "rl-data-etl", "States.ALL", "TableDone"],
    ]
    error_message = "Only OPTIMIZE and VACUUM, only on rl_core, and a failure goes on with the next table."
  }
}

run "schedule_is_off" {
  command = plan

  assert {
    condition = (
      aws_scheduler_schedule.table_care.state == "DISABLED"
      && aws_scheduler_schedule.table_care.schedule_expression == "cron(0 3 ? * SUN *)"
      && aws_scheduler_schedule.table_care.target[0].arn == "arn:aws:states:eu-north-1:111122223333:stateMachine:rl-data-table-care"
      && aws_scheduler_schedule.table_care.target[0].role_arn == "arn:aws:iam::111122223333:role/rl/data/rl-data-events-care"
    )
    error_message = "A weekly schedule that is disabled by default."
  }
}

run "schedule_is_on_for_a_session" {
  command = plan

  variables {
    care_schedule_enabled = true
  }

  assert {
    condition     = aws_scheduler_schedule.table_care.state == "ENABLED"
    error_message = "The variable turns the schedule on."
  }
}

run "care_takes_no_other_database" {
  command = plan

  variables {
    care_tables = ["rl_stg.stg_events"]
  }

  expect_failures = [var.care_tables]
}
