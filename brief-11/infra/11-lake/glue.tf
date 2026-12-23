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
  # NOT PROVEN: probe test C15 shows both settings on Athena and decides this value.
  ignore_malformed_json = "true"
}

# NOT PROVEN: the probe (reference-data-stack.md, C5 and C6) has not shown yet that `payload`, a nested object,
# arrives as JSON text. What changes, depending on its result; the files in S3 stay the same:
#   1. OpenX fails, the Hive SerDe works: only serialization_library, to
#      org.apache.hive.hcatalog.data.JsonSerDe.
#   2. Both fail (fallback of PLAN.md, section 5): the ten columns become one, `line string`, and the library
#      becomes org.apache.hadoop.hive.serde2.lazy.LazySimpleSerDe. Its default separator is the byte 0x01, which
#      canonical JSON never holds, so the column gets the whole line. The partitions stay. stg_events and the
#      checks of Brief 12 then take the envelope apart. ignore_malformed_json goes away: every line is text then.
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
