locals {
  # Bytes one query may scan (reference-data-stack.md, section 4.4).
  workgroups = {
    "rl-data-etl" = { prefix = "etl", scan_limit = 1000000000, description = "Brief 11: dbt builds and table care." }
    "rl-data-ci"  = { prefix = "ci", scan_limit = 100000000, description = "Brief 11: dbt builds of pull requests." }
  }
}

resource "aws_athena_workgroup" "this" {
  for_each = local.workgroups

  name        = each.key
  description = each.value.description
  state       = "ENABLED"
  # A workgroup with query history cannot be deleted without this.
  force_destroy = true

  configuration {
    # Without this a caller could name its own settings and leave the scan limit behind.
    enforce_workgroup_configuration    = true
    publish_cloudwatch_metrics_enabled = true
    bytes_scanned_cutoff_per_query     = each.value.scan_limit

    result_configuration {
      output_location = "s3://${aws_s3_bucket.this["athena-results"].bucket}/${each.value.prefix}/"
      encryption_configuration {
        encryption_option = "SSE_S3"
      }
    }

    engine_version {
      selected_engine_version = "Athena engine version 3"
    }
  }
}
