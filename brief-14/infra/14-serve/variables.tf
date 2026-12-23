# The Region is not a variable: the account's SCP allows eu-north-1 only (docs/lab-settings.md).

variable "metric_package" {
  description = "Zip of the tool function rl-data-tool-metric, relative to this folder."
  type        = string
  default     = "../../build/lambda/rl-data-tool-metric.zip"

  validation {
    condition     = fileexists(var.metric_package)
    error_message = "The function package is missing: run python -m tools.package_lambda metric --download in brief-14/ first."
  }
}

variable "boundary_package" {
  description = "Zip of the boundary function rl-data-fn-boundary, relative to this folder."
  type        = string
  default     = "../../build/lambda/rl-data-fn-boundary.zip"

  validation {
    condition     = fileexists(var.boundary_package)
    error_message = "The function package is missing: run python -m tools.package_lambda boundary in brief-14/ first."
  }
}

variable "policy_mode" {
  description = <<-EOT
    Mode of the policy engine on the gateway rl-data-tools: LOG_ONLY until the live matrix agrees with the
    offline one, then ENFORCE in a one-line pull request that changes this default. After ENFORCE it never
    goes back (PLAN.md, U10): the mode belongs to the whole gateway, so LOG_ONLY for a new tool of Brief 15
    would also let every denied call of Brief 14 through, the internal metrics included. A new tool does not
    need LOG_ONLY: without a permit it is refused.
  EOT
  type        = string
  default     = "LOG_ONLY"

  validation {
    condition     = contains(["LOG_ONLY", "ENFORCE"], var.policy_mode)
    error_message = "policy_mode is LOG_ONLY or ENFORCE."
  }
}

variable "gateway_deliveries" {
  description = "Deliver the gateway's application log and traces. The live matrix reads its decisions from that log. Needs the two resource policies of the shared bootstrap; turning this off removes the log group and its logs."
  type        = bool
  default     = true
}
