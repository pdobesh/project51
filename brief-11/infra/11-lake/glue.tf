# rl_serve belongs to Brief 14, rl_pr_<number> to dbt-pr.yml (reference-data-stack.md, section 4.3).
resource "aws_glue_catalog_database" "this" {
  for_each = {
    rl_raw  = "External tables over the raw bucket."
    rl_stg  = "Staging models of dbt."
    rl_core = "Facts and dimensions of dbt."
    rl_mart = "Marts of dbt."
    rl_ops  = "Operations tables: releases (dbt), batches and checks (Brief 12)."
  }

  name        = each.key
  description = each.value
}

locals {
  # What a line that is not JSON does to a query on rl_raw.events. "false", the default of the SerDe: the query
  # fails (HIVE_CURSOR_ERROR). "true": the line becomes a row of NULLs.
  # "true" because broken lines are expected here: the drills of Brief 12 land them on purpose, and an object
  # under incoming/ is never changed or removed, so one of them would stop every later query on its source and
  # day. Nothing gets lost unseen as long as stg_events leaves out rows without event_id and a test counts them.
  # Proven by probe test C15 on 2026-12-24: with the default, one broken line fails even a query that asks only for
  # another batch of the same day. With "true" the query works.
  ignore_malformed_json = "true"
}

# Proven by the probe on 2026-12-24 (docs/evidence/probe-2026-12-24.json, C5 and C6): Athena reads `payload`, a nested
# object, as JSON text. It is not the text of the file: spaces go, and keys come back in lower case. So keys are lower
# case on every level (data-interfaces-v1.md) and nobody hashes `payload` in Athena; content_sha256 is for that.
resource "aws_glue_catalog_table" "events" {
  name          = "events"
  database_name = aws_glue_catalog_database.this["rl_raw"].name
  description   = "Events as they landed, data-interfaces-v1.md section 7. Always filter source and dt."
  table_type    = "EXTERNAL_TABLE"

  parameters = {
    EXTERNAL                   = "TRUE"
    classification             = "json"
    "projection.enabled"       = "true"
    "projection.source.type"   = "enum"
    "projection.source.values" = join(",", sort(keys(yamldecode(file(var.sources_file)).sources)))
    "projection.dt.type"       = "date"
    "projection.dt.format"     = "yyyy-MM-dd"
    "projection.dt.range"      = "${var.events_first_day},NOW+1DAYS"
  }

  # `source` is an envelope field too, but a table cannot have it twice.
  partition_keys {
    name = "source"
    type = "string"
  }

  partition_keys {
    name = "dt"
    type = "string"
  }

  storage_descriptor {
    location      = "s3://${local.bucket_names["raw"]}/incoming/"
    input_format  = "org.apache.hadoop.mapred.TextInputFormat"
    output_format = "org.apache.hadoop.hive.ql.io.HiveIgnoreKeyTextOutputFormat"

    ser_de_info {
      serialization_library = "org.openx.data.jsonserde.JsonSerDe"
      parameters            = { "ignore.malformed.json" = local.ignore_malformed_json }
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
