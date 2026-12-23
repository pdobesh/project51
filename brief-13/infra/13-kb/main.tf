# The knowledge index (PLAN.md, phase 3): where index versions, documents and the two parameters live,
# and the search function.
#
# Not here, on purpose:
#   indexes   Index versions rl-kb-v<n> are data. The build job creates them through the API, because
#             every argument of an index forces its replacement (docs/adr/0003-own-index-pipeline.md).
#   roles     Every role is created by the shared bootstrap of Brief 11 from bootstrap/roles.yaml. The
#             stack derives the ARN from the name, so it needs no right to read IAM.
#   secrets   There are none.

data "aws_caller_identity" "current" {}

locals {
  partition  = "aws"
  account_id = data.aws_caller_identity.current.account_id

  tags = {
    Project   = "aws-reliability-lab"
    Repo      = "project51"
    ManagedBy = "brief-13/infra/13-kb"
  }

  # The account ID is not in Git, and the policies in bootstrap/ use the same names.
  vector_bucket = "rl-data-kb-${local.account_id}-${var.region}"
  docs_bucket   = "rl-data-kb-docs-${local.account_id}-${var.region}"

  function_name = "rl-data-fn-kb-search"
  function_role = "arn:${local.partition}:iam::${local.account_id}:role/rl/data/${local.function_name}"

  # Name -> first value. Both mean "do not answer" until the owner changes them.
  parameters = {
    "/rl/data/kb/enabled"    = { value = "false", description = "Switch of the knowledge search. Only the owner writes it; anything but true means off." }
    "/rl/data/kb/index_live" = { value = "none", description = "Live index version: the n of rl-kb-v<n>. The release job and the owner write it." }
  }
}

# --- index versions ---------------------------------------------------------------------------------

resource "aws_s3vectors_vector_bucket" "kb" {
  vector_bucket_name = local.vector_bucket
  # A destroy never takes index versions along; tools/kb_empty.py removes them first.
  force_destroy = false

  encryption_configuration {
    sse_type = "AES256"
  }
}

# --- documents, embedding cache, manifests ----------------------------------------------------------

resource "aws_s3_bucket" "docs" {
  bucket        = local.docs_bucket
  force_destroy = false
}

resource "aws_s3_bucket_public_access_block" "docs" {
  bucket                  = aws_s3_bucket.docs.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_ownership_controls" "docs" {
  bucket = aws_s3_bucket.docs.id
  rule {
    object_ownership = "BucketOwnerEnforced" # ACLs off
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "docs" {
  bucket = aws_s3_bucket.docs.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256" # SSE-S3
    }
  }
}

resource "aws_s3_bucket_versioning" "docs" {
  bucket = aws_s3_bucket.docs.id
  versioning_configuration {
    status = "Enabled"
  }
}

# The name comes from the locals, not from the resource, so that a plan shows the whole document.
resource "aws_s3_bucket_policy" "docs" {
  bucket = aws_s3_bucket.docs.id
  policy = templatefile("${path.module}/policies/docs-bucket.json.tftpl", {
    partition = local.partition
    bucket    = local.docs_bucket
  })

  depends_on = [aws_s3_bucket_public_access_block.docs]
}

# --- switch and pointer -----------------------------------------------------------------------------

resource "aws_ssm_parameter" "kb" {
  for_each = local.parameters

  name        = each.key
  description = each.value.description
  type        = "String"
  value       = each.value.value

  lifecycle {
    # Terraform sets the first value only. Otherwise an apply would undo a release or a rollback.
    ignore_changes = [value]
  }
}

# --- search function --------------------------------------------------------------------------------

resource "aws_cloudwatch_log_group" "search" {
  name              = "/aws/lambda/${local.function_name}"
  retention_in_days = 7
}

resource "aws_lambda_function" "search" {
  function_name    = local.function_name
  description      = "Brief 13: searches the live version of the knowledge index. Reviewed chunks only."
  role             = local.function_role
  handler          = "search.handler.lambda_handler"
  runtime          = "python3.12"
  architectures    = ["arm64"]
  memory_size      = 256
  timeout          = 30
  filename         = var.function_package
  source_code_hash = filebase64sha256(var.function_package)
  publish          = false

  environment {
    variables = {
      VECTOR_BUCKET        = local.vector_bucket
      ENABLED_PARAMETER    = aws_ssm_parameter.kb["/rl/data/kb/enabled"].name
      INDEX_LIVE_PARAMETER = aws_ssm_parameter.kb["/rl/data/kb/index_live"].name
    }
  }

  logging_config {
    log_format = "Text"
    log_group  = aws_cloudwatch_log_group.search.name
  }
}
