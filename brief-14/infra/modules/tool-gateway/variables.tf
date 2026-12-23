variable "name" {
  description = "Gateway name, rl-data-<words>. The role policies in bootstrap/ match gateway/<name>-*."
  type        = string

  validation {
    condition     = can(regex("^rl-data-[a-z]+(-[a-z]+)*$", var.name)) && length(var.name) <= 48
    error_message = "The gateway name is rl-data-<lower-case words joined by hyphens>, at most 48 characters: bootstrap/ grants gateways by this name."
  }
}

variable "gateway_role_arn" {
  description = "Role the gateway assumes to call the functions and the policy engine (shared bootstrap, path /rl/data/)."
  type        = string
}

variable "targets" {
  description = "The Lambda targets of this root, by target name. tools_json is the text of a tools.schema.json file; it is a string because the tools of two targets have different types, which a map cannot hold."
  type = map(object({
    function_name     = string
    function_role_arn = string
    package           = string
    handler           = string
    tools_json        = string
    environment       = optional(map(string), {})
    runtime           = optional(string, "python3.12")
    architecture      = optional(string, "arm64")
    memory_size       = optional(number, 256)
    timeout           = optional(number, 30)
  }))

  validation {
    condition     = alltrue([for name, target in var.targets : try(jsondecode(target.tools_json).target, null) == name])
    error_message = "The key of a target must be the `target` its tools.schema.json names: Cedar policies and the function use that name."
  }
}

variable "mcp_version" {
  description = "The one MCP protocol version the gateway accepts."
  type        = string

  validation {
    # The versions CreateGateway accepted live in Brief 6 (docs/reference-agentcore.md, section 3).
    condition     = contains(["2025-03-26", "2025-06-18", "2025-11-25", "2026-07-28"], var.mcp_version)
    error_message = "mcp_version must be one of the versions the service accepted in Brief 6."
  }
}

variable "policy_engine" {
  description = "Policy engine ARN and mode (LOG_ONLY or ENFORCE), or null for no engine. The mode belongs to the gateway, so it holds for every target, also for one that another root adds."
  type = object({
    arn  = string
    mode = string
  })
  default = null

  validation {
    condition     = var.policy_engine == null || contains(["LOG_ONLY", "ENFORCE"], try(var.policy_engine.mode, ""))
    error_message = "policy_engine.mode is LOG_ONLY or ENFORCE."
  }
}

variable "deliveries" {
  description = "Deliver the gateway's application logs to a log group and its traces to X-Ray."
  type        = bool
  default     = false
}

variable "log_retention_days" {
  description = "Retention of the log groups of the gateway and of its functions."
  type        = number
  default     = 7
}

variable "tags" {
  description = "Tags of every resource that takes them. A gateway target takes none."
  type        = map(string)
}
