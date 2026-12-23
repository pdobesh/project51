# Step Functions calls both functions through its own role, so they have no resource policy and no URL.

locals {
  functions = {
    "rl-data-fn-validate" = {
      description = "Brief 12: reads one landed object, validates it, and renders the SQL of the state machines."
      handler     = "lambdas.validate.handler.handler"
      package     = var.validate_package
      # One full vCPU, the most a single thread can use. On a PC the validator took 1.26 ms per row, about
      # 60 s for an object of 64 MiB; with less memory Lambda gives less CPU, and the timeout is 300 s.
      memory_size = 1769
    }
    "rl-data-fn-diagnose" = {
      description = "Brief 12: the rule diagnoser. One label for a quarantined batch or a freshness finding."
      handler     = "lambdas.diagnose.handler.handler"
      package     = var.diagnose_package
      memory_size = 256
    }
  }
}

# Created before the functions: Lambda would make a group without retention.
resource "aws_cloudwatch_log_group" "function" {
  for_each = local.functions

  name              = "/aws/lambda/${each.key}"
  retention_in_days = 7
}

resource "aws_lambda_function" "pipeline" {
  for_each = local.functions

  function_name    = each.key
  description      = each.value.description
  role             = data.aws_iam_role.runtime[each.key].arn
  handler          = each.value.handler
  runtime          = "python3.12"
  architectures    = ["arm64"]
  memory_size      = each.value.memory_size
  timeout          = 300 # as long as the longest state that calls a function (PLAN.md D8)
  filename         = each.value.package
  source_code_hash = filebase64sha256(each.value.package)
  publish          = false

  logging_config {
    log_format = "Text"
    log_group  = aws_cloudwatch_log_group.function[each.key].name
  }
}
