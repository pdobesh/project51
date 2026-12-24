# The Region is not a variable: the account's SCP allows eu-north-1 only (docs/lab-settings.md).
# The IDs of the gateway and the policy engine are not variables either: ids.tf reads them.

variable "evidence_package" {
  description = "Zip of the tool function rl-data-tool-evidence, relative to this folder."
  type        = string
  default     = "../../build/lambda/rl-data-tool-evidence.zip"

  validation {
    condition     = fileexists(var.evidence_package)
    error_message = "The function package is missing: run python -m gateway.package_lambda evidence in brief-15/ first."
  }
}
