# What the gateway sends out: application logs to a log group, traces to X-Ray. Both are CloudWatch
# "vended" deliveries: a source (the gateway), a destination, and a delivery that pairs them.
#
# The application log is where a policy decision is recorded together with its caller, and the only place
# to read decisions in LOG_ONLY (docs/reference-agentcore.md, section 8). It also holds the arguments and
# the results of every call, hence the short retention.
#
# The resource policies that let the delivery service write belong to the shared bootstrap, so that the
# apply role needs no PutResourcePolicy. They must cover these names:
#   log group         /aws/vendedlogs/bedrock-agentcore/gateway/APPLICATION_LOGS/<gateway name>
#   delivery sources  <gateway name>-logs, <gateway name>-traces
#
# The trace delivery waits for the log delivery, so the two never change CloudWatch Logs at the same
# moment. That is a precaution from Brief 6; AWS does not say it is needed.

locals {
  deliveries = var.deliveries ? toset(["logs", "traces"]) : toset([])
  log_group  = "/aws/vendedlogs/bedrock-agentcore/gateway/APPLICATION_LOGS/${var.name}"
}

resource "aws_cloudwatch_log_group" "gateway" {
  count = var.deliveries ? 1 : 0

  name              = local.log_group
  retention_in_days = var.log_retention_days
  tags              = var.tags
}

resource "aws_cloudwatch_log_delivery_source" "this" {
  for_each = local.deliveries

  name         = "${var.name}-${each.key}"
  log_type     = each.key == "logs" ? "APPLICATION_LOGS" : "TRACES"
  resource_arn = aws_bedrockagentcore_gateway.this.gateway_arn
  tags         = var.tags
}

resource "aws_cloudwatch_log_delivery_destination" "logs" {
  count = var.deliveries ? 1 : 0

  name                      = "${var.name}-logs"
  delivery_destination_type = "CWL"

  delivery_destination_configuration {
    destination_resource_arn = aws_cloudwatch_log_group.gateway[0].arn
  }

  tags = var.tags
}

resource "aws_cloudwatch_log_delivery_destination" "traces" {
  count = var.deliveries ? 1 : 0

  name                      = "${var.name}-traces"
  delivery_destination_type = "XRAY"
  tags                      = var.tags
}

resource "aws_cloudwatch_log_delivery" "logs" {
  count = var.deliveries ? 1 : 0

  delivery_source_name     = aws_cloudwatch_log_delivery_source.this["logs"].name
  delivery_destination_arn = aws_cloudwatch_log_delivery_destination.logs[0].arn
  tags                     = var.tags
}

resource "aws_cloudwatch_log_delivery" "traces" {
  count = var.deliveries ? 1 : 0

  delivery_source_name     = aws_cloudwatch_log_delivery_source.this["traces"].name
  delivery_destination_arn = aws_cloudwatch_log_delivery_destination.traces[0].arn
  tags                     = var.tags

  depends_on = [aws_cloudwatch_log_delivery.logs]
}
