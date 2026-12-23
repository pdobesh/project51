# The Region is not a variable: the account's SCP allows eu-north-1 only (docs/lab-settings.md).

variable "sources_file" {
  description = "The one list of sources, relative to this folder. A new source is invisible to Athena until it is in this file and the stack is applied."
  type        = string
  default     = "../../collectors/sources.yaml"

  validation {
    condition = try(
      length(yamldecode(file(var.sources_file)).sources) > 0
      && alltrue([for s in keys(yamldecode(file(var.sources_file)).sources) : can(regex("^[a-z][a-z0-9_]{0,63}$", s))]),
      false
    )
    error_message = "sources_file is YAML with a map `sources`; its keys are lower-case names (data-interfaces-v1.md, section 2)."
  }
}

variable "events_first_day" {
  # Covers the generated volume (from 2026-10-01) and the real events (December 2026). An earlier start costs
  # money: a query that does not filter source and dt lists every source on every day, one S3 request each.
  # Before the first load of kb_index move it to 2024-10-01: the events of that source carry the commit time of
  # their document, the oldest is of 2024-10-03. The upload tool refuses a file of an earlier day.
  description = "First dt that rl_raw.events shows, YYYY-MM-DD. Athena returns no row and no error for an earlier day."
  type        = string
  default     = "2026-10-01"

  validation {
    condition     = can(regex("^[0-9]{4}-[0-9]{2}-[0-9]{2}$", var.events_first_day)) && can(timeadd("${var.events_first_day}T00:00:00Z", "0s"))
    error_message = "events_first_day is a date, YYYY-MM-DD."
  }
}

variable "care_tables" {
  description = "Tables of rl_core that the table care compacts and vacuums, in this order. A table that does not exist makes the run fail after the others are done."
  type        = list(string)
  default     = ["dim_config", "dim_task", "fct_agent_runs", "fct_drill_runs", "fct_eval_results", "fct_tool_calls"]

  validation {
    condition     = length(var.care_tables) > 0 && alltrue([for t in var.care_tables : can(regex("^[a-z][a-z0-9_]*$", t))])
    error_message = "care_tables holds table names only. The database is always rl_core."
  }
}

variable "care_schedule_enabled" {
  description = "Run the table care every Sunday at 03:00 UTC. On for a session only."
  type        = bool
  default     = false
}
