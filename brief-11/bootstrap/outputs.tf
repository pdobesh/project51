output "role_arns" {
  description = "ARN of every role in this module."
  value       = { for name, role in aws_iam_role.this : name => role.arn }
}

# Everything that decides what a role may do. tests/roles.tftest.hcl compares both outputs with
# tests/golden/, rendered for account 111122223333.
output "role_documents" {
  description = "Path, session length, trust policy, inline policy and names of the managed policies of every role."
  value = {
    for name, role in aws_iam_role.this : name => {
      path                 = role.path
      max_session_duration = role.max_session_duration
      trust_policy         = jsondecode(role.assume_role_policy)
      inline_policies      = { (aws_iam_role_policy.this[name].name) = jsondecode(aws_iam_role_policy.this[name].policy) }
      exclusive_inline     = aws_iam_role_policies_exclusive.this[name].policy_names
      managed_policies     = [for key, part in local.managed_parts : aws_iam_policy.part[key].name if part.role == name]
    }
  }
}

output "managed_documents" {
  description = "The managed policies: what one brief adds to rl-data-ci-apply or rl-data-ci-plan."
  value = {
    for name, policy in aws_iam_policy.part : name => {
      path        = policy.path
      attached_to = local.managed_parts[name].role
      policy      = jsondecode(policy.policy)
    }
  }
}
