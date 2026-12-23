resource "aws_athena_workgroup" "ingest" {
  name        = "rl-data-ingest"
  description = "Brief 12: queries of the ingestion pipeline and of the owner's drill tools."
  state       = "ENABLED"
  # A workgroup with query history cannot be deleted without this.
  force_destroy = true

  configuration {
    # Without this a caller could name its own settings and leave the scan limit behind. Athena then ignores
    # the OutputLocation the state machines send; it is the same location.
    enforce_workgroup_configuration    = true
    publish_cloudwatch_metrics_enabled = true
    bytes_scanned_cutoff_per_query     = 200000000 # 200 MB, reference-data-stack.md 4.4

    result_configuration {
      output_location = local.output_location
    }

    engine_version {
      selected_engine_version = "Athena engine version 3"
    }
  }
}
