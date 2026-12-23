output "target_id" {
  description = "Target ID."
  value       = aws_bedrockagentcore_gateway_target.this.target_id
}

output "function_arn" {
  description = "Function ARN."
  value       = aws_lambda_function.this.arn
}

# Everything that decides how the tools behave, from configuration only, so that a plan with the mocked
# provider knows every value and the tests can read it.
output "settings" {
  description = "Target, function and log group settings."
  value = {
    target = {
      name                = aws_bedrockagentcore_gateway_target.this.name
      credential_provider = aws_bedrockagentcore_gateway_target.this.credential_provider_configuration[0]
      tools = [
        for tool in aws_bedrockagentcore_gateway_target.this.target_configuration[0].mcp[0].lambda[0].tool_schema[0].inline_payload : {
          name        = tool.name
          description = tool.description
          type        = tool.input_schema[0].type
          properties = {
            for p in tool.input_schema[0].property : p.name => {
              type        = p.type
              description = p.description
              required    = p.required
              item_types  = [for i in p.items : i.type]
              properties = {
                for nested in p.property : nested.name => {
                  type        = nested.type
                  description = nested.description
                  required    = nested.required
                  items_json  = nested.items_json
                }
              }
            }
          }
        }
      ]
    }
    function = {
      name          = aws_lambda_function.this.function_name
      role          = aws_lambda_function.this.role
      handler       = aws_lambda_function.this.handler
      runtime       = aws_lambda_function.this.runtime
      architectures = aws_lambda_function.this.architectures
      memory_size   = aws_lambda_function.this.memory_size
      timeout       = aws_lambda_function.this.timeout
      vpc           = length(aws_lambda_function.this.vpc_config)
      layers        = aws_lambda_function.this.layers
      environment   = aws_lambda_function.this.environment[0].variables
      log_group     = aws_lambda_function.this.logging_config[0].log_group
      tags          = aws_lambda_function.this.tags
    }
    log_group = {
      name              = aws_cloudwatch_log_group.function.name
      retention_in_days = aws_cloudwatch_log_group.function.retention_in_days
      tags              = aws_cloudwatch_log_group.function.tags
    }
  }
}
