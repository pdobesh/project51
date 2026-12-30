output "gateway" {
  description = "IDs and MCP endpoint of the gateway. Brief 15 adds its target with gateway_id."
  value = {
    gateway_id  = module.data_gateway.gateway_id
    gateway_arn = module.data_gateway.gateway_arn
    gateway_url = module.data_gateway.gateway_url
    targets     = module.data_gateway.targets
  }
}

output "policy_engine" {
  description = "ID and ARN of the policy engine rl_data_tools, and the IDs of its policies."
  value = {
    policy_engine_id  = aws_bedrockagentcore_policy_engine.data_tools.policy_engine_id
    policy_engine_arn = aws_bedrockagentcore_policy_engine.data_tools.policy_engine_arn
    policy_ids        = { for name, policy in aws_bedrockagentcore_policy.data_tools : name => policy.policy_id }
  }
}

# The outputs below hold configuration only. The tests read them; nothing else should.

output "gateway_settings" {
  description = "Gateway settings, and the target, function and log group settings per target."
  value       = module.data_gateway.settings
}

output "shared_ids" {
  description = "The parameters with the IDs that Brief 15 reads."
  value       = { for name, p in aws_ssm_parameter.shared_id : name => { value = p.insecure_value, type = p.type, tags = p.tags } }
}

output "gateway_deliveries" {
  description = "Log group, delivery sources, destinations and deliveries of the gateway, or null when off."
  value       = module.data_gateway.deliveries
}

output "policy_documents" {
  description = "Name, description, validation mode and Cedar statement of every policy, and the engine."
  value = {
    engine = {
      name = aws_bedrockagentcore_policy_engine.data_tools.name
      tags = aws_bedrockagentcore_policy_engine.data_tools.tags
    }
    policies = {
      for name, policy in aws_bedrockagentcore_policy.data_tools : name => {
        name            = policy.name
        description     = policy.description
        validation_mode = policy.validation_mode
        statements      = [for d in policy.definition : [for c in d.cedar : c.statement]]
      }
    }
  }
}

output "serve_settings" {
  description = "Settings of the database, the workgroup, the budget table, the parameters and the boundary function."
  value = {
    database = {
      name     = aws_glue_catalog_database.serve.name
      location = aws_glue_catalog_database.serve.location_uri
      tags     = aws_glue_catalog_database.serve.tags
    }
    workgroup = {
      name          = aws_athena_workgroup.agent.name
      state         = aws_athena_workgroup.agent.state
      force_destroy = aws_athena_workgroup.agent.force_destroy
      enforced      = aws_athena_workgroup.agent.configuration[0].enforce_workgroup_configuration
      scan_limit    = aws_athena_workgroup.agent.configuration[0].bytes_scanned_cutoff_per_query
      managed       = aws_athena_workgroup.agent.configuration[0].managed_query_results_configuration[0].enabled
      result_config = length(aws_athena_workgroup.agent.configuration[0].result_configuration)
      tags          = aws_athena_workgroup.agent.tags
    }
    budget = {
      name         = aws_dynamodb_table.budget.name
      billing_mode = aws_dynamodb_table.budget.billing_mode
      hash_key     = aws_dynamodb_table.budget.hash_key
      range_key    = aws_dynamodb_table.budget.range_key
      attributes   = { for a in aws_dynamodb_table.budget.attribute : a.name => a.type }
      ttl          = { for t in aws_dynamodb_table.budget.ttl : t.attribute_name => t.enabled }
      tags         = aws_dynamodb_table.budget.tags
    }
    # No value: the owner and the dbt deployment change both outside Terraform, and an output that follows them
    # would make every plan show a change that waits for approval.
    parameters = {
      for key, parameter in { enabled = aws_ssm_parameter.enabled, release = aws_ssm_parameter.release } : key => {
        name                          = parameter.name
        type                          = parameter.type
        allowed_pattern               = parameter.allowed_pattern
        tags                          = parameter.tags
      }
    }
    boundary = {
      name              = aws_lambda_function.boundary.function_name
      role              = aws_lambda_function.boundary.role
      handler           = aws_lambda_function.boundary.handler
      runtime           = aws_lambda_function.boundary.runtime
      architectures     = aws_lambda_function.boundary.architectures
      timeout           = aws_lambda_function.boundary.timeout
      vpc               = length(aws_lambda_function.boundary.vpc_config)
      environment       = aws_lambda_function.boundary.environment[0].variables
      log_group         = aws_lambda_function.boundary.logging_config[0].log_group
      created_log_group = aws_cloudwatch_log_group.boundary.name
      retention_in_days = aws_cloudwatch_log_group.boundary.retention_in_days
      tags              = aws_lambda_function.boundary.tags
      log_group_tags    = aws_cloudwatch_log_group.boundary.tags
    }
  }
}
