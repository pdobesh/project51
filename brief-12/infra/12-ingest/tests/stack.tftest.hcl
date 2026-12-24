# Runs with a mocked provider: no AWS credentials, no call to AWS. Every run only plans.

mock_provider "aws" {
  # Gives the ARNs below already in the plan; otherwise they are unknown until the resources exist.
  override_during = plan

  mock_data "aws_caller_identity" {
    defaults = { account_id = "111122223333" }
  }

  override_data {
    target = data.aws_iam_role.runtime["rl-data-fn-validate"]
    values = { path = "/rl/data/", arn = "arn:aws:iam::111122223333:role/rl/data/rl-data-fn-validate" }
  }

  override_data {
    target = data.aws_iam_role.runtime["rl-data-fn-diagnose"]
    values = { path = "/rl/data/", arn = "arn:aws:iam::111122223333:role/rl/data/rl-data-fn-diagnose" }
  }

  override_data {
    target = data.aws_iam_role.runtime["rl-data-sfn-ingest"]
    values = { path = "/rl/data/", arn = "arn:aws:iam::111122223333:role/rl/data/rl-data-sfn-ingest" }
  }

  override_data {
    target = data.aws_iam_role.runtime["rl-data-events-ingest"]
    values = { path = "/rl/data/", arn = "arn:aws:iam::111122223333:role/rl/data/rl-data-events-ingest" }
  }

  override_resource {
    target = aws_sfn_state_machine.pipeline["rl-data-ingest"]
    values = { arn = "arn:aws:states:eu-north-1:111122223333:stateMachine:rl-data-ingest" }
  }

  override_resource {
    target = aws_sfn_state_machine.pipeline["rl-data-freshness"]
    values = { arn = "arn:aws:states:eu-north-1:111122223333:stateMachine:rl-data-freshness" }
  }

  override_resource {
    target = aws_sfn_state_machine.pipeline["rl-data-unpublish"]
    values = { arn = "arn:aws:states:eu-north-1:111122223333:stateMachine:rl-data-unpublish" }
  }
}

# The real zips are built only before a real plan (tools/package_lambda.py).
variables {
  validate_package = "tests/fixtures/package.placeholder"
  diagnose_package = "tests/fixtures/package.placeholder"
}

run "tags_reach_every_resource" {
  command = plan

  # A mocked provider does not show default_tags on the resources, so the file is the evidence.
  assert {
    condition = (
      local.tags == { Project = "aws-reliability-lab", Repo = "project51", ManagedBy = "12-ingest" }
      && can(regex("default_tags \\{\\s+tags = local\\.tags\\s+\\}", file("providers.tf")))
    )
    error_message = "The provider gives every resource the three tags of docs/lab-settings.md."
  }
}

run "functions" {
  command = plan

  assert {
    condition     = join(",", [for f in aws_lambda_function.pipeline : f.function_name]) == "rl-data-fn-diagnose,rl-data-fn-validate"
    error_message = "Exactly two functions, with the names the policies know."
  }

  assert {
    condition = alltrue([
      for f in aws_lambda_function.pipeline :
      f.runtime == "python3.12" && join(",", f.architectures) == "arm64" && f.filename != null && f.image_uri == null && f.timeout == 300 && !f.publish && length(f.vpc_config) == 0
    ])
    error_message = "Python 3.12 on arm64, a zip, 300 s, no published version, no VPC (PLAN.md D7, D8)."
  }

  assert {
    condition = alltrue([
      for name, handler in {
        "rl-data-fn-validate" = "lambdas.validate.handler.handler"
        "rl-data-fn-diagnose" = "lambdas.diagnose.handler.handler"
      } :
      aws_lambda_function.pipeline[name].handler == handler
      && aws_lambda_function.pipeline[name].role == "arn:aws:iam::111122223333:role/rl/data/${name}"
    ])
    error_message = "Each function has its own handler and the role of its own name."
  }

  assert {
    condition     = aws_lambda_function.pipeline["rl-data-fn-validate"].memory_size == 1769 && aws_lambda_function.pipeline["rl-data-fn-diagnose"].memory_size == 256
    error_message = "The validator needs a full vCPU for 200,000 rows; the diagnoser does not."
  }
}

run "log_groups_keep_seven_days" {
  command = plan

  assert {
    condition = alltrue([
      for name in ["rl-data-fn-validate", "rl-data-fn-diagnose"] :
      aws_cloudwatch_log_group.function[name].name == "/aws/lambda/${name}"
      && aws_cloudwatch_log_group.function[name].retention_in_days == 7
      && aws_lambda_function.pipeline[name].logging_config[0].log_group == "/aws/lambda/${name}"
    ])
    error_message = "Each function writes to its own group with 7 days of retention."
  }
}

run "lock_table_has_no_expiry" {
  command = plan

  assert {
    condition = (
      aws_dynamodb_table.locks.name == "rl-data-locks"
      && aws_dynamodb_table.locks.billing_mode == "PAY_PER_REQUEST"
      && aws_dynamodb_table.locks.hash_key == "pk"
      && aws_dynamodb_table.locks.range_key == null
      && jsonencode([for a in aws_dynamodb_table.locks.attribute : "${a.name}:${a.type}"]) == jsonencode(["pk:S"])
    )
    error_message = "One string key pk, on demand (PLAN.md D6)."
  }

  assert {
    condition     = length(aws_dynamodb_table.locks.ttl) == 0 && !can(regex("(?m)^\\s*ttl\\s*\\{", file("dynamodb.tf")))
    error_message = "No TTL: an expiry by the clock could take the lock from a run that is still healthy (PLAN.md D6)."
  }
}

run "workgroup_limits_every_query" {
  command = plan

  assert {
    condition = (
      aws_athena_workgroup.ingest.name == "rl-data-ingest"
      && aws_athena_workgroup.ingest.state == "ENABLED"
      && aws_athena_workgroup.ingest.configuration[0].enforce_workgroup_configuration
      && aws_athena_workgroup.ingest.configuration[0].bytes_scanned_cutoff_per_query == 200000000
      && aws_athena_workgroup.ingest.configuration[0].publish_cloudwatch_metrics_enabled
      && aws_athena_workgroup.ingest.configuration[0].engine_version[0].selected_engine_version == "Athena engine version 3"
    )
    error_message = "Enforced, 200 MB per query, metrics on, engine version 3 by name and not AUTO."
  }

  assert {
    condition     = aws_athena_workgroup.ingest.configuration[0].result_configuration[0].output_location == "s3://rl-data-athena-results-111122223333-eu-north-1/ingest/"
    error_message = "Results go under ingest/, the only prefix the roles of this brief may write."
  }
}

run "quarantine_table_mirrors_the_raw_table" {
  command = plan

  assert {
    condition = (
      aws_glue_catalog_table.quarantine.database_name == "rl_raw"
      && aws_glue_catalog_table.quarantine.name == "quarantine_events"
      && aws_glue_catalog_table.quarantine.table_type == "EXTERNAL_TABLE"
      && aws_glue_catalog_table.quarantine.storage_descriptor[0].location == "s3://rl-data-raw-111122223333-eu-north-1/quarantine/"
      && aws_glue_catalog_table.quarantine.storage_descriptor[0].ser_de_info[0].serialization_library == "org.openx.data.jsonserde.JsonSerDe"
    )
    error_message = "rl_raw.quarantine_events is an external JSON table over quarantine/ of the raw bucket."
  }

  # data-interfaces-v1.md, rl_raw.events.
  assert {
    condition = join(",", sort([for c in aws_glue_catalog_table.quarantine.storage_descriptor[0].columns : "${c.name}:${c.type}"])) == join(",", sort([
      "event_id:string", "event_type:string", "source_repo:string", "source_commit:string", "source_path:string",
      "content_sha256:string", "schema_version:int", "occurred_at:string", "synthetic:boolean", "payload:string",
    ]))
    error_message = "The columns are those of rl_raw.events."
  }

  assert {
    condition = (
      join(",", [for k in aws_glue_catalog_table.quarantine.partition_keys : "${k.name}:${k.type}"]) == "source:string,dt:string"
      && aws_glue_catalog_table.quarantine.parameters["projection.enabled"] == "true"
      && aws_glue_catalog_table.quarantine.parameters["projection.source.type"] == "enum"
      && aws_glue_catalog_table.quarantine.parameters["projection.source.values"] == join(",", yamldecode(file("../../checks/limits.yaml")).allowed_sources)
      && aws_glue_catalog_table.quarantine.parameters["projection.dt.type"] == "date"
      && aws_glue_catalog_table.quarantine.parameters["projection.dt.format"] == "yyyy-MM-dd"
      && aws_glue_catalog_table.quarantine.parameters["projection.dt.range"] == "2026-01-01,NOW+1DAYS"
    )
    error_message = "Projection on source and dt; the sources are the ones that can start the pipeline."
  }
}

run "state_machines" {
  command = plan

  assert {
    condition     = join(",", [for m in aws_sfn_state_machine.pipeline : m.name]) == "rl-data-freshness,rl-data-ingest,rl-data-unpublish"
    error_message = "Exactly three state machines, with the names the policies know."
  }

  assert {
    condition = alltrue([
      for m in aws_sfn_state_machine.pipeline :
      m.type == "STANDARD" && m.role_arn == "arn:aws:iam::111122223333:role/rl/data/rl-data-sfn-ingest"
    ])
    error_message = "Standard machines under rl-data-sfn-ingest."
  }

  assert {
    condition     = alltrue([for m in aws_sfn_state_machine.pipeline : can(jsondecode(m.definition).States[jsondecode(m.definition).StartAt])])
    error_message = "Every definition is JSON and starts at a state it has."
  }

  assert {
    condition     = alltrue([for m in aws_sfn_state_machine.pipeline : length(regexall("[$%]\\{", m.definition)) == 0])
    error_message = "No placeholder is left in a definition."
  }
}

# Every value below occurs in the definitions many times; distinct() shows a single one that differs.
run "definitions_name_only_what_this_stack_creates" {
  command = plan

  assert {
    condition = alltrue([
      for m in aws_sfn_state_machine.pipeline :
      join(",", distinct(flatten(regexall("\"WorkGroup\": \"([^\"]*)\"", m.definition)))) == aws_athena_workgroup.ingest.name
    ])
    error_message = "Every query names the workgroup rl-data-ingest."
  }

  # The workgroup is enforced, so another location here would be ignored without an error.
  assert {
    condition = alltrue([
      for m in aws_sfn_state_machine.pipeline :
      join(",", distinct(flatten(regexall("\"OutputLocation\": \"([^\"]*)\"", m.definition)))) == aws_athena_workgroup.ingest.configuration[0].result_configuration[0].output_location
    ])
    error_message = "The state machines and the workgroup name the same result location."
  }

  assert {
    condition = alltrue([
      for name in ["rl-data-ingest", "rl-data-unpublish"] :
      join(",", distinct(flatten(regexall("\"TableName\": \"([^\"]*)\"", aws_sfn_state_machine.pipeline[name].definition)))) == aws_dynamodb_table.locks.name
    ])
    error_message = "Both machines that write stg_events take the same lock table."
  }

  assert {
    condition = join(",", sort(distinct(flatten([
      for m in aws_sfn_state_machine.pipeline : regexall("\"FunctionName\": \"([^\"]*)\"", m.definition)
      ])))) == join(",", sort([
      for f in aws_lambda_function.pipeline : "arn:aws:lambda:eu-north-1:111122223333:function:${f.function_name}"
    ]))
    error_message = "The definitions call the two functions of this stack and no other."
  }

  assert {
    condition = (
      jsondecode(aws_sfn_state_machine.pipeline["rl-data-freshness"].definition).States.Init.Parameters.window_seconds == yamldecode(file("../../checks/limits.yaml")).freshness_window_seconds
      && jsonencode(jsondecode(aws_sfn_state_machine.pipeline["rl-data-freshness"].definition).States.Init.Parameters.sources) == jsonencode(yamldecode(file("../../checks/limits.yaml")).freshness_sources)
    )
    error_message = "The freshness window and the watched sources come from checks/limits.yaml."
  }
}

# The defaults of the two switches are what is deployed, so a pull request changes them (docs/runbooks/owner.md).
# That is why the tests of "off" set the values instead of relying on the defaults.
run "switched_off_nothing_starts_by_itself" {
  command = plan

  variables {
    ingest_rule_enabled = false
    freshness_enabled   = false
  }

  assert {
    condition     = aws_cloudwatch_event_rule.ingest.state == "DISABLED"
    error_message = "The rule stays off until Brief 11 has loaded its history."
  }

  assert {
    condition     = one(aws_scheduler_schedule.freshness).state == "DISABLED" && length(aws_cloudwatch_event_rule.freshness) == 0
    error_message = "The freshness check is a schedule, and it is off."
  }
}

run "landed_objects_start_the_pipeline" {
  command = plan

  variables {
    ingest_rule_enabled = true
  }

  assert {
    condition = (
      aws_cloudwatch_event_rule.ingest.name == "rl-data-ingest"
      && aws_cloudwatch_event_rule.ingest.state == "ENABLED"
      && aws_cloudwatch_event_target.ingest.rule == "rl-data-ingest"
      && aws_cloudwatch_event_target.ingest.arn == "arn:aws:states:eu-north-1:111122223333:stateMachine:rl-data-ingest"
      && aws_cloudwatch_event_target.ingest.role_arn == "arn:aws:iam::111122223333:role/rl/data/rl-data-events-ingest"
    )
    error_message = "The rule starts rl-data-ingest under rl-data-events-ingest."
  }

  # The Python tests prove what the pattern matches (tests/test_event_pattern.py). Here: Terraform fills it in.
  assert {
    condition = (
      jsonencode(jsondecode(aws_cloudwatch_event_rule.ingest.event_pattern).detail.bucket.name) == jsonencode(["rl-data-raw-111122223333-eu-north-1"])
      && jsonencode(jsondecode(aws_cloudwatch_event_rule.ingest.event_pattern).detail.object.key[*].wildcard) == jsonencode([
        for s in yamldecode(file("../../checks/limits.yaml")).allowed_sources : "incoming/source=${s}/dt=*/batch=*/events.ndjson"
      ])
      && jsondecode(aws_cloudwatch_event_rule.ingest.event_pattern).detail.object.size[0].numeric[1] == yamldecode(file("../../checks/limits.yaml")).max_object_bytes
    )
    error_message = "One wildcard per allowed source, in the raw bucket, up to max_object_bytes."
  }

  assert {
    condition     = length(aws_cloudwatch_event_rule.ingest.event_pattern) < 2048
    error_message = "EventBridge accepts at most 2,048 characters."
  }
}

run "freshness_runs_through_the_scheduler" {
  command = plan

  variables {
    freshness_enabled = true
  }

  assert {
    condition = (
      one(aws_scheduler_schedule.freshness).name == "rl-data-freshness"
      && one(aws_scheduler_schedule.freshness).state == "ENABLED"
      && one(aws_scheduler_schedule.freshness).schedule_expression == "rate(5 minutes)"
      && one(aws_scheduler_schedule.freshness).target[0].arn == "arn:aws:states:eu-north-1:111122223333:stateMachine:rl-data-freshness"
      && one(aws_scheduler_schedule.freshness).target[0].role_arn == "arn:aws:iam::111122223333:role/rl/data/rl-data-events-ingest"
    )
    error_message = "Every five minutes, under rl-data-events-ingest."
  }
}

run "the_fallback_can_be_off_too" {
  command = plan

  variables {
    freshness_enabled = false
    freshness_trigger = "rule"
  }

  assert {
    condition     = length(aws_scheduler_schedule.freshness) == 0 && one(aws_cloudwatch_event_rule.freshness).state == "DISABLED"
    error_message = "The rule replaces the schedule, and it is off as well."
  }
}

run "freshness_runs_through_the_fallback" {
  command = plan

  variables {
    freshness_enabled = true
    freshness_trigger = "rule"
  }

  assert {
    condition = (
      length(aws_scheduler_schedule.freshness) == 0
      && one(aws_cloudwatch_event_rule.freshness).name == "rl-data-freshness"
      && one(aws_cloudwatch_event_rule.freshness).state == "ENABLED"
      && one(aws_cloudwatch_event_rule.freshness).schedule_expression == "rate(5 minutes)"
      && one(aws_cloudwatch_event_target.freshness).rule == "rl-data-freshness"
      && one(aws_cloudwatch_event_target.freshness).arn == "arn:aws:states:eu-north-1:111122223333:stateMachine:rl-data-freshness"
      && one(aws_cloudwatch_event_target.freshness).role_arn == "arn:aws:iam::111122223333:role/rl/data/rl-data-events-ingest"
    )
    error_message = "The same name, interval, machine and role as the schedule (PLAN.md D14)."
  }
}

# The deployment role may touch only the resources its policy names. A name that is not there fails the
# deployment half-way.
run "the_deployment_role_knows_every_name" {
  command = plan

  assert {
    condition = length(setsubtract(
      concat(
        [for m in aws_sfn_state_machine.pipeline : "arn:aws:states:eu-north-1:111122223333:stateMachine:${m.name}"],
        [for f in aws_lambda_function.pipeline : "arn:aws:lambda:eu-north-1:111122223333:function:${f.function_name}"],
        [for g in aws_cloudwatch_log_group.function : "arn:aws:logs:eu-north-1:111122223333:log-group:${g.name}"],
        [
          "arn:aws:events:eu-north-1:111122223333:rule/${aws_cloudwatch_event_rule.ingest.name}",
          # The fallback rule has the name of the schedule.
          "arn:aws:events:eu-north-1:111122223333:rule/${one(aws_scheduler_schedule.freshness).name}",
          "arn:aws:scheduler:eu-north-1:111122223333:schedule/${one(aws_scheduler_schedule.freshness).group_name}/${one(aws_scheduler_schedule.freshness).name}",
          "arn:aws:dynamodb:eu-north-1:111122223333:table/${aws_dynamodb_table.locks.name}",
          "arn:aws:athena:eu-north-1:111122223333:workgroup/${aws_athena_workgroup.ingest.name}",
          "arn:aws:glue:eu-north-1:111122223333:table/${aws_glue_catalog_table.quarantine.database_name}/${aws_glue_catalog_table.quarantine.name}",
        ],
      ),
      flatten([
        for statement in jsondecode(templatefile("../../bootstrap/policies/rl-data-ci-apply.brief-12.json.tftpl", {
          partition = "aws", region = "eu-north-1", account_id = "111122223333"
        })).Statement : statement.Resource
      ]),
    )) == 0
    error_message = "A resource of this stack is missing in bootstrap/policies/rl-data-ci-apply.brief-12.json.tftpl."
  }
}

run "no_way_in_from_outside" {
  command = plan

  # A test cannot ask for a resource that does not exist, so this one reads the files.
  assert {
    condition = (
      length(aws_lambda_function.pipeline) == 2
      && contains(fileset(".", "*.tf"), "lambda.tf")
      && alltrue([
        for f in fileset(".", "*.tf") :
        length(regexall("resource\\s+\"aws_(lambda_permission|lambda_function_url|iam_[a-z_]+)\"", file(f))) == 0
      ])
    )
    error_message = "No function URL, no resource policy on a function, and no role or policy: the bootstrap owns those."
  }
}

run "a_role_outside_the_path_is_refused" {
  command = plan

  override_data {
    target = data.aws_iam_role.runtime["rl-data-sfn-ingest"]
    values = { path = "/", arn = "arn:aws:iam::111122223333:role/rl-data-sfn-ingest" }
  }

  expect_failures = [data.aws_iam_role.runtime["rl-data-sfn-ingest"]]
}

run "an_unknown_trigger_is_refused" {
  command = plan

  variables {
    freshness_trigger = "cron"
  }

  expect_failures = [var.freshness_trigger]
}

run "a_first_day_that_is_no_date_is_refused" {
  command = plan

  variables {
    quarantine_first_day = "2026-13-01"
  }

  expect_failures = [var.quarantine_first_day]
}

run "a_missing_package_is_refused" {
  command = plan

  variables {
    validate_package = "tests/fixtures/no-such-file.zip"
    diagnose_package = "tests/fixtures/no-such-file.zip"
  }

  expect_failures = [var.validate_package, var.diagnose_package]
}
