variable "region" {
  description = "The one Region of the lab. Bucket names and the policies in bootstrap/ use it."
  type        = string
  default     = "eu-north-1"

  validation {
    condition     = var.region == "eu-north-1"
    error_message = "The lab works in eu-north-1 only (docs/lab-settings.md)."
  }
}

variable "function_package" {
  description = "Zip of the search function, relative to this folder. python tools/package_lambda.py builds it."
  type        = string
  default     = "../../build/lambda/rl-data-fn-kb-search.zip"

  validation {
    condition     = fileexists(var.function_package)
    error_message = "The function package is missing: run python tools/package_lambda.py in brief-13/ first."
  }
}
