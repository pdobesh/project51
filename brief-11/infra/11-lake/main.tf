# The lake of project51 (Brief 11, phases A6 and B12). Here: names and buckets. Glue is in glue.tf, the
# workgroups in athena.tf, the weekly table care in care.tf. Iceberg tables are made by dbt, never here.
#
# No account ID is in Git: names that need it take it from the caller identity. Other stacks find
# everything by name (reference-data-stack.md, section 4), so there are no outputs.

data "aws_caller_identity" "current" {}

locals {
  region     = "eu-north-1"
  account_id = data.aws_caller_identity.current.account_id

  tags = {
    Project   = "aws-reliability-lab"
    Repo      = "project51"
    ManagedBy = "11-lake"
  }

  # The policies take the names from here and not from the resources, so a plan shows them whole.
  bucket_names = {
    for name in ["raw", "lake", "athena-results"] : name => "rl-data-${name}-${local.account_id}-${local.region}"
  }
}

resource "aws_s3_bucket" "this" {
  for_each = local.bucket_names

  bucket = each.value
  # Always, by the lab settings. The owner empties the buckets with a tool before a destroy.
  force_destroy = false
}

resource "aws_s3_bucket_public_access_block" "this" {
  for_each = local.bucket_names

  bucket                  = aws_s3_bucket.this[each.key].id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_ownership_controls" "this" {
  for_each = local.bucket_names

  bucket = aws_s3_bucket.this[each.key].id
  rule {
    object_ownership = "BucketOwnerEnforced" # ACLs off
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "this" {
  for_each = local.bucket_names

  bucket = aws_s3_bucket.this[each.key].id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256" # SSE-S3
    }
  }
}

resource "aws_s3_bucket_policy" "tls_only" {
  for_each = local.bucket_names

  bucket = aws_s3_bucket.this[each.key].id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "DenyWithoutTls"
      Effect    = "Deny"
      Principal = "*"
      Action    = "s3:*"
      Resource  = ["arn:aws:s3:::${each.value}", "arn:aws:s3:::${each.value}/*"]
      Condition = { Bool = { "aws:SecureTransport" = "false" } }
    }]
  })

  depends_on = [aws_s3_bucket_public_access_block.this]
}

resource "aws_s3_bucket_versioning" "raw" {
  bucket = aws_s3_bucket.this["raw"].id
  versioning_configuration {
    status = "Enabled"
  }
}

# Every object event of the bucket goes to EventBridge. No rule listens until Brief 12 turns its own on.
resource "aws_s3_bucket_notification" "raw" {
  bucket      = aws_s3_bucket.this["raw"].id
  eventbridge = true
}

resource "aws_s3_bucket_lifecycle_configuration" "results" {
  bucket = aws_s3_bucket.this["athena-results"].id

  rule {
    id     = "expire-after-7-days"
    status = "Enabled"
    filter {}
    expiration {
      days = 7
    }
    abort_incomplete_multipart_upload {
      days_after_initiation = 7
    }
  }
}
