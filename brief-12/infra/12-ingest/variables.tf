# The Region is not a variable: the account's SCP allows eu-north-1 only (docs/lab-settings.md).

variable "ingest_rule_enabled" {
  description = "Let landed objects start rl-data-ingest. On since dbt no longer builds stg_events; a file that lands while it is off is not processed later (PLAN.md, section 4)."
  type        = bool
  default     = true
}

variable "freshness_enabled" {
  description = "Run rl-data-freshness every five minutes. On for a drill session only: outside a session nothing lands, so every check would report an outage."
  type        = bool
  default     = false
}

variable "freshness_trigger" {
  description = "What starts rl-data-freshness: scheduler (EventBridge Scheduler), or rule (a scheduled EventBridge rule of the same name) if the account refuses to create a schedule (PLAN.md D14)."
  type        = string
  default     = "scheduler"

  validation {
    condition     = contains(["scheduler", "rule"], var.freshness_trigger)
    error_message = "freshness_trigger is scheduler or rule."
  }
}

variable "validate_package" {
  description = "Zip of the function rl-data-fn-validate, relative to this folder."
  type        = string
  default     = "../../build/rl-data-fn-validate.zip"

  validation {
    condition     = fileexists(var.validate_package)
    error_message = "The function package is missing: build it with tools/package_lambda.py in brief-12/ first."
  }
}

variable "diagnose_package" {
  description = "Zip of the function rl-data-fn-diagnose, relative to this folder."
  type        = string
  default     = "../../build/rl-data-fn-diagnose.zip"

  validation {
    condition     = fileexists(var.diagnose_package)
    error_message = "The function package is missing: build it with tools/package_lambda.py in brief-12/ first."
  }
}

variable "raw_database" {
  description = "Glue database of the external tables, created by 11-lake."
  type        = string
  default     = "rl_raw"
}

variable "stg_database" {
  description = "Glue database of stg_events, created by 11-lake."
  type        = string
  default     = "rl_stg"
}

variable "quarantine_first_day" {
  description = "First dt that rl_raw.quarantine_events shows. Athena returns no row and no error for an earlier day."
  type        = string
  default     = "2026-01-01"

  validation {
    condition     = can(formatdate("YYYY-MM-DD", "${var.quarantine_first_day}T00:00:00Z"))
    error_message = "quarantine_first_day is a date, YYYY-MM-DD."
  }
}
