# The Region is not a variable: the account's SCP allows eu-north-1 only (docs/lab-settings.md).
#
# The two IDs have a random suffix, and provider 6.75.0 has no data source for a gateway or a policy engine.
# They have no default, so that nobody deploys against a value from an example. README.md says where the owner
# reads them. The gateway's ARN is built from its ID (main.tf), so the two can never name different gateways.

variable "gateway_id" {
  description = "ID of the gateway rl-data-tools of Brief 14: output gateway.gateway_id of the stack 14-serve."
  type        = string

  validation {
    condition     = can(regex("^rl-data-tools-[0-9a-z]{10}$", var.gateway_id))
    error_message = "gateway_id is rl-data-tools-<10 lower-case letters or digits>: the ID and not the ARN, and no other gateway."
  }
}

variable "policy_engine_id" {
  description = "ID of the policy engine rl_data_tools of Brief 14: output policy_engine.policy_engine_id of the stack 14-serve."
  type        = string

  validation {
    condition     = can(regex("^rl_data_tools-[0-9a-z_]{10}$", var.policy_engine_id))
    error_message = "policy_engine_id is rl_data_tools-<10 characters>: the ID and not the ARN, and no other engine."
  }
}

variable "evidence_package" {
  description = "Zip of the tool function rl-data-tool-evidence, relative to this folder."
  type        = string
  default     = "../../build/lambda/rl-data-tool-evidence.zip"

  validation {
    condition     = fileexists(var.evidence_package)
    error_message = "The function package is missing: run python -m gateway.package_lambda evidence in brief-15/ first."
  }
}
