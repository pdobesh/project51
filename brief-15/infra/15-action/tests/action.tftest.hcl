# The state machine rl-data-action with a mocked provider: no AWS credentials, no call to AWS. Every run only plans.
# What the machine does is tested in Python (test_action_machine.py).

mock_provider "aws" {
  mock_data "aws_caller_identity" {
    defaults = {
      account_id = "111122223333"
      arn        = "arn:aws:iam::111122223333:user/reader"
      user_id    = "reader"
    }
  }
}

run "the_state_machine" {
  command = plan

  assert {
    condition = (
      aws_sfn_state_machine.action.name == "rl-data-action"
      && aws_sfn_state_machine.action.type == "STANDARD"
      && aws_sfn_state_machine.action.role_arn == "arn:aws:iam::111122223333:role/rl/data/rl-data-action"
    )
    error_message = "A Standard machine rl-data-action under the role of the same name. Express has no execution names that block a second start."
  }

  assert {
    condition     = output.state_machine == "rl-data-action"
    error_message = "The output is the name, without the account ID."
  }
}

run "the_definition_is_filled_in" {
  command = plan

  assert {
    condition = (
      can(jsondecode(aws_sfn_state_machine.action.definition).States[jsondecode(aws_sfn_state_machine.action.definition).StartAt])
      && length(regexall("[$%]\\{", aws_sfn_state_machine.action.definition)) == 0
    )
    error_message = "The definition is JSON, starts at a state it has, and holds no placeholder."
  }

  assert {
    condition = (
      distinct(flatten(regexall("\"WorkGroup\": \"([^\"]*)\"", aws_sfn_state_machine.action.definition))) == tolist(["rl-data-ingest"])
      && distinct(flatten(regexall("\"OutputLocation\": \"([^\"]*)\"", aws_sfn_state_machine.action.definition))) == tolist(["s3://rl-data-athena-results-111122223333-eu-north-1/ingest/"])
      && distinct(flatten(regexall("\"StateMachineArn\": \"([^\"]*)\"", aws_sfn_state_machine.action.definition))) == tolist(["arn:aws:states:eu-north-1:111122223333:stateMachine:rl-data-unpublish"])
    )
    error_message = "One workgroup, its own result location, and one other machine: the names the role's policy has."
  }

  assert {
    condition = (
      jsondecode(aws_sfn_state_machine.action.definition).States.WriteStarted.Branches[0].States.WriteStartedStart.Parameters.QueryString == trimspace(file("sql/write_action.sql"))
      && jsondecode(aws_sfn_state_machine.action.definition).States.WriteEnd.Branches[0].States.WriteEndStart.Parameters.QueryString == trimspace(file("sql/write_action.sql"))
      && jsondecode(aws_sfn_state_machine.action.definition).States.ReadStatus.Branches[0].States.ReadStatusStart.Parameters.QueryString == trimspace(file("sql/batch_status.sql"))
    )
    error_message = "The statements are the files under sql/, unchanged."
  }
}

# The names above belong to Brief 12. A rename there must be seen here and not at the first approved action.
run "brief_12_still_has_these_names" {
  command = plan

  assert {
    condition = (
      strcontains(aws_sfn_state_machine.action.definition, "stateMachine:rl-data-unpublish\"")
      && can(regex("\"rl-data-unpublish\"\\s*=\\s*\"unpublish.asl.json\"", file("../../../brief-12/infra/12-ingest/main.tf")))
      && can(regex("name\\s*=\\s*\"rl-data-ingest\"", file("../../../brief-12/infra/12-ingest/athena.tf")))
      && strcontains(file("../../../brief-12/infra/12-ingest/main.tf"), "results.bucket}/ingest/")
    )
    error_message = "Brief 12 renamed its machine, its workgroup or the result location."
  }
}

run "nothing_is_logged" {
  command = plan

  assert {
    condition     = length(aws_sfn_state_machine.action.logging_configuration) == 0
    error_message = "Logging needs account-wide rights for the role; the record is rl_ops.ops_actions and the execution history."
  }
}

run "the_stack_manages_one_resource_with_the_lab_tags" {
  command = plan

  # No role, no rule and no schedule: nothing here can start the machine.
  assert {
    condition = toset(flatten([for f in fileset(path.module, "*.tf") : regexall("(?m)^resource \"([a-z0-9_]+)\"", file("${path.module}/${f}"))])) == toset([
      "aws_sfn_state_machine",
    ])
    error_message = "The stack manages one state machine and no other kind of resource."
  }

  assert {
    condition     = aws_sfn_state_machine.action.tags == tomap({ Project = "aws-reliability-lab", Repo = "project51", ManagedBy = "15-action" })
    error_message = "The state machine misses one of the three tags of docs/lab-settings.md."
  }
}
