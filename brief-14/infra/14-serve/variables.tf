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

variable "sql_target_enabled" {
  description = <<-EOT
    Serve the target `sql` with the tool run_sql: free SQL, for arm F of the evaluation only. Off outside the
    evaluation. It needs ENFORCE: the function cannot see who calls, so in LOG_ONLY the agent's role could run
    SQL too. Only the policy sql_run_sql_eval keeps it out.
  EOT
  type        = bool
  default     = false

  validation {
    condition     = !var.sql_target_enabled || var.policy_mode == "ENFORCE"
    error_message = "sql_target_enabled needs policy_mode = ENFORCE: in LOG_ONLY every caller of the gateway could run free SQL."
  }
}

variable "sql_package" {
  description = "Zip of the tool function rl-data-tool-sql, relative to this folder. Read only when sql_target_enabled is true."
  type        = string
  default     = "../../build/lambda/rl-data-tool-sql.zip"

  validation {
    condition     = !var.sql_target_enabled || fileexists(var.sql_package)
    error_message = "The function package is missing: run python -m tools.package_lambda sql --download in brief-14/ first."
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
