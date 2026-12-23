terraform {
  required_providers {
    aws = {
      source = "hashicorp/aws"
      # The AgentCore gateway resources need 6.75.0; the root module pins the same (docs/lab-settings.md).
      version = ">= 6.75.0, < 7.0.0"
    }
  }
}
