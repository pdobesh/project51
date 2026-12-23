# The name only: the ARN would put the account ID into plan comments and logs.

output "state_machine" {
  description = "Name of the state machine."
  value       = aws_sfn_state_machine.action.name
}
