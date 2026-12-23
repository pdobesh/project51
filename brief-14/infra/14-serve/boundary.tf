# The boundary function (PLAN.md, O7): it tries what the role of the metric tool must not be able to do.
# Only Lambda may assume that role, so nobody can try it by hand. The owner invokes the function once with
# tools/layers.py.
#
# It is not a gateway target and has no trigger and no resource policy: an agent must never reach it. That
# is why it is written here and does not use the module tool-target.

# The role may write only the log group of rl-data-tool-metric, so this one stays empty. It exists because
# Lambda would otherwise leave a group without retention behind if the role ever got the right to log.
resource "aws_cloudwatch_log_group" "boundary" {
  name              = "/aws/lambda/rl-data-fn-boundary"
  retention_in_days = 7
  tags              = local.tags
}

resource "aws_lambda_function" "boundary" {
  function_name = "rl-data-fn-boundary"
  description   = "Tries what the role rl-data-tool-metric must not do (project51, Brief 14). Invoked by the owner only."
  # The same role as the tool function: with another role the attempts would prove nothing.
  role             = "${local.role_arn_prefix}/rl-data-tool-metric"
  handler          = "gateway.functions.boundary.handler.lambda_handler"
  runtime          = "python3.12"
  architectures    = ["arm64"]
  memory_size      = 256
  timeout          = 60
  filename         = var.boundary_package
  source_code_hash = filebase64sha256(var.boundary_package)
  publish          = false

  environment {
    variables = { LAKE_BUCKET = data.aws_s3_bucket.lake.bucket }
  }

  logging_config {
    log_format = "Text"
    log_group  = aws_cloudwatch_log_group.boundary.name
  }

  tags = local.tags
}
