output "gateway_id" {
  description = "Gateway ID, <name>-<10 characters>. Another root adds its targets with it (module tool-target)."
  value       = aws_bedrockagentcore_gateway.this.gateway_id
}

output "gateway_arn" {
  description = "Gateway ARN."
  value       = aws_bedrockagentcore_gateway.this.gateway_arn
}

output "gateway_url" {
  description = "MCP endpoint of the gateway."
  value       = aws_bedrockagentcore_gateway.this.gateway_url
}

output "targets" {
  description = "Target ID and function ARN of every target of this root."
  value       = { for name, target in module.target : name => { target_id = target.target_id, function_arn = target.function_arn } }
}

# The deliveries from configuration only (null when off), for the tests.
output "deliveries" {
  description = "Log group, delivery sources, destinations and deliveries of the gateway, or null."
  value = var.deliveries ? {
    log_group = {
      name              = aws_cloudwatch_log_group.gateway[0].name
      retention_in_days = aws_cloudwatch_log_group.gateway[0].retention_in_days
      tags              = aws_cloudwatch_log_group.gateway[0].tags
    }
    sources = {
      for key, source in aws_cloudwatch_log_delivery_source.this : key => {
        name         = source.name
        log_type     = source.log_type
        resource_arn = source.resource_arn
        tags         = source.tags
      }
    }
    destinations = {
      logs = {
        name = aws_cloudwatch_log_delivery_destination.logs[0].name
        type = aws_cloudwatch_log_delivery_destination.logs[0].delivery_destination_type
        arn  = aws_cloudwatch_log_delivery_destination.logs[0].delivery_destination_configuration[0].destination_resource_arn
        tags = aws_cloudwatch_log_delivery_destination.logs[0].tags
      }
      traces = {
        name = aws_cloudwatch_log_delivery_destination.traces[0].name
        type = aws_cloudwatch_log_delivery_destination.traces[0].delivery_destination_type
        tags = aws_cloudwatch_log_delivery_destination.traces[0].tags
      }
    }
    deliveries = {
      logs   = { source = aws_cloudwatch_log_delivery.logs[0].delivery_source_name, tags = aws_cloudwatch_log_delivery.logs[0].tags }
      traces = { source = aws_cloudwatch_log_delivery.traces[0].delivery_source_name, tags = aws_cloudwatch_log_delivery.traces[0].tags }
    }
  } : null
}

# Everything that decides who reaches what, from configuration only, so a plan with the mocked provider
# knows every value.
output "settings" {
  description = "Gateway settings, and the target, function and log group settings per target."
  value = {
    gateway = {
      name               = aws_bedrockagentcore_gateway.this.name
      role_arn           = aws_bedrockagentcore_gateway.this.role_arn
      authorizer_type    = aws_bedrockagentcore_gateway.this.authorizer_type
      protocol_type      = aws_bedrockagentcore_gateway.this.protocol_type
      supported_versions = aws_bedrockagentcore_gateway.this.protocol_configuration[0].mcp[0].supported_versions
      search_type        = aws_bedrockagentcore_gateway.this.protocol_configuration[0].mcp[0].search_type
      authorizers        = length(aws_bedrockagentcore_gateway.this.authorizer_configuration)
      interceptors       = length(aws_bedrockagentcore_gateway.this.interceptor_configuration)
      exception_level    = aws_bedrockagentcore_gateway.this.exception_level
      policy_engine      = aws_bedrockagentcore_gateway.this.policy_engine_configuration
      tags               = aws_bedrockagentcore_gateway.this.tags
    }
    targets = { for name, target in module.target : name => target.settings }
  }
}
