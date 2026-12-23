terraform {
  required_version = "~> 1.17"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 6.75.0, < 7.0.0"
    }
  }

  # State lives in the owner's shared state bucket, with S3 native locking. The bucket name holds the
  # account ID, so it is not written here: it comes from the gitignored backend.hcl (copy
  # backend.hcl.example) via
  #   terraform init -backend-config=backend.hcl
  backend "s3" {}
}

# Credentials come from the environment, never from this file.
provider "aws" {
  region = var.region
  default_tags {
    tags = local.tags
  }
}
