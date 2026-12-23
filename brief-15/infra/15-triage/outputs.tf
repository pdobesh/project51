# Sensitive, because the log of a plan or an apply is public: the values hold the account ID and the gateway ID.
# The owner reads one with: terraform output -json <name>

output "evidence" {
  description = "Target ID, function ARN and policy IDs of the evidence tools."
  sensitive   = true
  value = {
    target_id    = module.evidence.target_id
    function_arn = module.evidence.function_arn
    policy_ids   = { for name, policy in aws_bedrockagentcore_policy.evidence : name => policy.policy_id }
  }
}

# The outputs below hold configuration only. The tests read them; nothing else should.

output "target_settings" {
  description = "Target, function and log group settings."
  sensitive   = true
  value       = module.evidence.settings
}

output "policy_documents" {
  description = "Name, engine, validation mode and Cedar statement of every policy."
  sensitive   = true
  value = {
    for name, policy in aws_bedrockagentcore_policy.evidence : name => {
      name             = policy.name
      description      = policy.description
      policy_engine_id = policy.policy_engine_id
      validation_mode  = policy.validation_mode
      statements       = [for d in policy.definition : [for c in d.cedar : c.statement]]
    }
  }
}
