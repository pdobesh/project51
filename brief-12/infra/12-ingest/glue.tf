# External table over the copies of refused batches (PLAN.md D13), for the tools of Brief 15. Columns and
# partitions are those of rl_raw.events (data-interfaces-v1.md): the copy keeps the key after the prefix.
resource "aws_glue_catalog_table" "quarantine" {
  name          = "quarantine_events"
  database_name = var.raw_database
  description   = "Brief 12: batches the pipeline refused, as they landed."
  table_type    = "EXTERNAL_TABLE"

  parameters = {
    EXTERNAL             = "TRUE"
    classification       = "json"
    "projection.enabled" = "true"
    # Only a source of this list starts the pipeline, so no other source can be in quarantine.
    "projection.source.type"   = "enum"
    "projection.source.values" = join(",", local.limits.allowed_sources)
    "projection.dt.type"       = "date"
    "projection.dt.format"     = "yyyy-MM-dd"
    "projection.dt.range"      = "${var.quarantine_first_day},NOW+1DAYS"
  }

  partition_keys {
    name = "source"
    type = "string"
  }

  partition_keys {
    name = "dt"
    type = "string"
  }

  storage_descriptor {
    location      = "s3://${data.aws_s3_bucket.raw.bucket}/quarantine/"
    input_format  = "org.apache.hadoop.mapred.TextInputFormat"
    output_format = "org.apache.hadoop.hive.ql.io.HiveIgnoreKeyTextOutputFormat"

    ser_de_info {
      serialization_library = "org.openx.data.jsonserde.JsonSerDe"
      # A broken line may be the reason a batch was refused. Without this it would fail every query on it.
      parameters = { "ignore.malformed.json" = "true" }
    }

    dynamic "columns" {
      for_each = [
        ["event_id", "string"],
        ["event_type", "string"],
        ["schema_version", "int"],
        ["occurred_at", "string"],
        ["source_repo", "string"],
        ["source_commit", "string"],
        ["source_path", "string"],
        ["content_sha256", "string"],
        ["synthetic", "boolean"],
        ["payload", "string"],
      ]
      content {
        name = columns.value[0]
        type = columns.value[1]
      }
    }
  }
}
