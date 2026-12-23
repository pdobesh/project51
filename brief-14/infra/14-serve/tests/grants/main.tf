# A helper of the tests, not a part of the stack: which of the needed calls does a policy not allow?
#
# It compares action and resource only. It does not read conditions, so a test that needs one (a tag, a
# Region) has to check it itself, and it does not know Deny statements: the fragments of this brief hold
# Allow only.

terraform {
  required_version = "~> 1.17"
}

variable "statements" {
  description = "The statements of a golden role policy or of a golden fragment (bootstrap/tests/golden/)."
  type        = any
}

variable "needs" {
  description = "The calls that must be allowed."
  type        = list(object({ action = string, resource = string }))
}

locals {
  # A wildcard of IAM as a regular expression. `$${*}` is IAM's literal asterisk; no ARN here holds an @,
  # so it can stand for it while the wildcards are replaced.
  allowed = [
    for s in var.statements : {
      actions   = flatten([s.Action])
      resources = [for r in flatten([s.Resource]) : "^${replace(replace(replace(r, "$${*}", "@"), "*", ".*"), "@", "[*]")}$"]
    }
  ]
}

output "missing" {
  description = "The needed calls that no statement allows, as `action on resource`."
  value = [
    for need in var.needs : "${need.action} on ${need.resource}" if !anytrue([
      for s in local.allowed : contains(s.actions, need.action) && anytrue([for r in s.resources : can(regex(r, need.resource))])
    ])
  ]
}
