# Resource policies for the two log deliveries of the gateway of Brief 14 (brief-14/infra/modules/tool-gateway/
# deliveries.tf). They are here, so that rl-data-ci-apply needs no PutResourcePolicy. Approved by the owner on
# 2026-12-25. The names and ARNs are those of the gateway rl-data-tools. Not tried on AWS.

locals {
  gateway_name  = "rl-data-tools"
  gateway_logs  = "/aws/vendedlogs/bedrock-agentcore/gateway/APPLICATION_LOGS/${local.gateway_name}"
  logs_arn      = "arn:${local.partition}:logs:${local.region}:${local.account_id}"
  log_deliverer = { Service = "delivery.logs.amazonaws.com" }
}

resource "aws_cloudwatch_log_resource_policy" "gateway_logs" {
  policy_name = "${local.gateway_name}-log-delivery"
  policy_document = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "GatewayLogDelivery"
      Effect    = "Allow"
      Principal = local.log_deliverer
      Action    = ["logs:CreateLogStream", "logs:PutLogEvents"]
      Resource  = "${local.logs_arn}:log-group:${local.gateway_logs}:log-stream:*"
      Condition = {
        StringEquals = { "aws:SourceAccount" = local.account_id }
        ArnLike      = { "aws:SourceArn" = "${local.logs_arn}:*" }
      }
    }]
  })
}

resource "aws_xray_resource_policy" "gateway_traces" {
  policy_name = "${local.gateway_name}-trace-delivery"
  policy_document = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "GatewayTraceDelivery"
      Effect    = "Allow"
      Principal = local.log_deliverer
      Action    = "xray:PutTraceSegments"
      Resource  = "*"
      Condition = {
        StringEquals = { "aws:SourceAccount" = local.account_id }
        "ForAllValues:ArnLike" = {
          "logs:LogGeneratingResourceArns" = "arn:${local.partition}:bedrock-agentcore:${local.region}:${local.account_id}:gateway/${local.gateway_name}-*"
        }
        ArnLike = { "aws:SourceArn" = "${local.logs_arn}:delivery-source:${local.gateway_name}-traces" }
      }
    }]
  })
}
