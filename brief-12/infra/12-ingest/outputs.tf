# Names only: an ARN or a bucket name would put the account ID into plan comments and logs.

output "state_machines" {
  description = "Names of the state machines."
  value       = [for machine in aws_sfn_state_machine.pipeline : machine.name]
}

output "functions" {
  description = "Names of the Lambda functions."
  value       = [for function in aws_lambda_function.pipeline : function.function_name]
}

output "workgroup" {
  description = "Athena workgroup of the pipeline and of the drill tools."
  value       = aws_athena_workgroup.ingest.name
}

output "lock_table" {
  description = "DynamoDB table with the lock on stg_events."
  value       = aws_dynamodb_table.locks.name
}

output "triggers" {
  description = "Whether a landed object starts the pipeline, and whether and through what the freshness check runs."
  value = {
    ingest            = var.ingest_rule_enabled ? "on" : "off"
    freshness         = var.freshness_enabled ? "on" : "off"
    freshness_trigger = var.freshness_trigger
  }
}
