# Runs with a mocked provider: no AWS credentials, no call to AWS.
#
#   1. The settings of the stack, planned for account 111122223333, equal tests/golden/settings.json.
#      Whoever changes the stack changes the golden file in the same commit.
#   2. Rules that must hold whatever the golden file says.

mock_provider "aws" {
  mock_data "aws_caller_identity" {
    defaults = {
      account_id = "111122223333"
      arn        = "arn:aws:iam::111122223333:user/reader"
      user_id    = "reader"
    }
  }
}

# The real zip is built only before a real plan (tools/package_lambda.py).
variables {
  function_package = "tests/fixtures/package.placeholder"
}

run "settings_equal_the_golden_file" {
  command = plan

  assert {
    condition     = jsonencode(output.settings) == jsonencode(jsondecode(file("tests/golden/settings.json")))
    error_message = "The stack differs from tests/golden/settings.json."
  }
}

run "nothing_that_holds_data_goes_with_a_destroy" {
  command = plan

  assert {
    condition     = !aws_s3_bucket.docs.force_destroy && !aws_s3vectors_vector_bucket.kb.force_destroy
    error_message = "force_destroy stays false (docs/lab-settings.md); tools/kb_empty.py empties the buckets."
  }
}

run "search_is_off_after_the_first_apply" {
  command = plan

  assert {
    condition     = nonsensitive(aws_ssm_parameter.kb["/rl/data/kb/enabled"].value) == "false" && nonsensitive(aws_ssm_parameter.kb["/rl/data/kb/index_live"].value) == "none"
    error_message = "The first values must keep the search function silent."
  }
}

run "names_match_the_role_policies" {
  command = plan

  # The function role may query indexes of exactly this vector bucket; both golden files use account 111122223333.
  # A statement that is gone or renamed gives null, and the test fails.
  assert {
    condition = one([
      for statement in jsondecode(file("../../bootstrap/tests/golden/rl-data-fn-kb-search.json")).inline_policies["rl-data-fn-kb-search"].Statement :
      statement.Resource if statement.Sid == "SearchReleasedVersions"
    ]) == "arn:aws:s3vectors:eu-north-1:111122223333:bucket/${output.vector_bucket}/index/rl-kb-v*"
    error_message = "bootstrap/ grants the function another vector bucket than the one this stack creates."
  }

  assert {
    condition = one([
      for statement in jsondecode(file("../../bootstrap/tests/golden/rl-data-ci-index.json")).inline_policies["rl-data-ci-index"].Statement :
      statement.Resource if statement.Sid == "ListTheDocumentsBucket"
    ]) == "arn:aws:s3:::${output.docs_bucket}"
    error_message = "bootstrap/ grants the build role another documents bucket than the one this stack creates."
  }

  assert {
    condition     = local.tags == { Project = "aws-reliability-lab", Repo = "project51", ManagedBy = "brief-13/infra/13-kb" }
    error_message = "Every resource carries the three tags of docs/lab-settings.md."
  }
}

run "another_region_is_refused" {
  command = plan

  variables {
    region = "eu-west-1"
  }

  expect_failures = [var.region]
}

run "a_missing_package_is_refused" {
  command = plan

  variables {
    function_package = "tests/fixtures/no-such-file.zip"
  }

  expect_failures = [var.function_package]
}
