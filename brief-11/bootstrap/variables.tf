# The Region is not a variable: the account's SCP allows eu-north-1 only (docs/lab-settings.md).

variable "owner_read_only_arns" {
  description = "The owner's read-only identities, which Claude uses too. They may assume the roles with `identities: owner_read_only`."
  type        = list(string)

  validation {
    condition = length(var.owner_read_only_arns) > 0 && alltrue([
      for arn in var.owner_read_only_arns : can(regex("^arn:aws:iam::[0-9]{12}:(user|role)/[A-Za-z0-9+=,.@_/-]+$", arn))
    ])
    error_message = "At least one ARN of an IAM user or role. No account root, no wildcard."
  }
}

variable "owner_operator_arns" {
  description = "The owner's own identities. They may assume the roles with `identities: owner_operator`. Never the read-only identity."
  type        = list(string)

  validation {
    condition = length(var.owner_operator_arns) > 0 && alltrue([
      for arn in var.owner_operator_arns : can(regex("^arn:aws:iam::[0-9]{12}:(user|role)/[A-Za-z0-9+=,.@_/-]+$", arn))
    ])
    error_message = "At least one ARN of an IAM user or role. No account root, no wildcard."
  }

  validation {
    condition     = length(setintersection(var.owner_operator_arns, var.owner_read_only_arns)) == 0
    error_message = "Claude works under the read-only identity, so it must not be an operator identity as well."
  }
}

variable "held_back_file" {
  description = "The list of roles that are not approved yet, relative to this folder. Only the tests use another file."
  type        = string
  default     = "held-back.yaml"

  validation {
    condition     = length(setsubtract(keys(yamldecode(file("${path.module}/${var.held_back_file}")).held_back), keys(local.handed_in))) == 0
    error_message = "held-back.yaml names a role that no roles.yaml has. Delete the line, or correct the name."
  }
}
