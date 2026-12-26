# Checks

One SQL file per check, the same file for the DuckDB tests and for Athena. A check is one
`SELECT` that reads the batch **in place** (`source`, `dt` and `"$path" LIKE '%/batch=<id>/%'` on
the raw events table) and returns zero or more rows with exactly these columns:

| Column | Meaning |
|---|---|
| `check_name` | `schema`, `completeness`, `uniqueness`, `timeliness`, `distribution` |
| `event_type` | the event type the row is about, or `NULL` for a batch-level row |
| `column_name` | the payload field, or the envelope column (`event_id`, `occurred_at`) |
| `severity` | `block`: a failed block check. `warn`: a failed warn check. `pass`: ran, within limits. `info`: a metric, not a judgement |
| `failing_rows` | rows that fail the condition (for `block`/`warn`), evidence for the diagnoser |
| `row_count` | rows the check looked at |
| `metric_name` | what `metric_value` is: `missing_rows`, `retyped_rows`, `null_rate`, `conflicting_ids`, `future_rows`, `late_rows`, `too_old_rows`, `median`, `robust_z`, `insufficient_history` |
| `metric_value` | the number |
| `limit_value` | the limit it was compared with, or `NULL` |

The SQL decides the severity; the state machine only counts `severity = 'block'` and
`severity = 'warn'` for the batch (`RunSummary`). Audit wraps every check in
`INSERT INTO rl_ops.ops_dq_results SELECT ... FROM (<check>)`, so the results are written by the
query itself; nothing is read back into the state except the summary.

## Placeholders

Deploy-time and runtime values are substituted by `ops/render_check.py` (and by the same code
inside the Lambda) as `${name}`, Terraform's own syntax. Every value is checked against an allow
list before it enters the SQL (identifiers, hex, dates, ISO timestamps, numbers), so a value can
never carry SQL.

| Placeholder | Value |
|---|---|
| `${events_table}` `${stg_table}` `${batches_table}` `${dq_table}` | deployed table names (`rl_raw.events`, `rl_stg.stg_events`, `rl_ops.ops_batches`, `rl_ops.ops_dq_results`); plain names in DuckDB |
| `${batch_id}` `${source}` `${dt}` | from the object key |
| `${landed_at}` | the S3 event time; timeliness is judged against landing, not against the clock, so a test is deterministic and a replayed batch is judged as it was |
| `${occurred_min}` `${occurred_max}` | from Register: the partition predicate on the published table |
| limits | every scalar of `checks/limits.yaml` |
| `${schema_blocks}` `${completeness_blocks}` `${distribution_blocks}` | generated from `event_types` in `limits.yaml` with the `*.field.sql` sub-templates, one `VALUES` row per (event type, field) |

## Fields per event type

`event_types` in `limits.yaml` follows the payload tables of `../../data-interfaces-v1.md` (sections 4 to 6)
and, for `data_drill_run`, the contract proposed in `handover/brief-11/contracts/`.
`tests/test_render_check.py` compares them, so a change of the interface fails there.

- `required`: every field that may never be null, with the limit 0, so one null blocks the batch. A field
  that may be null is never listed. Lists (`alerts`, `failed_graders`, `failed_checks`) are not listed
  either: `json_extract_scalar` of a list is NULL in Athena, but text in DuckDB. The contract covers them.
- `numeric`: measured values in s, ms, tokens and USD. Counts, configured limits and values that a whole
  source never has are left out; the reasons are in `limits.yaml`.
- `tool_call` and `data_drill_run` have no numeric field, so no distribution check.

## What each check sees, and what it cannot

- `schema`: a required field whose key is **missing** (`json_extract(...) IS NULL`; a JSON `null`
  is present, not missing) and a numeric field whose value is not a number (`TRY_CAST`). Unknown
  (extra) fields are the validator's job: the JSON Schema of the event type has
  `additionalProperties: false`. A field renamed is "missing" here and "null" for completeness;
  the diagnoser lets schema win.
- `completeness`: null or empty rate per required field against `null_rate_limit` (per-field
  override in `null_rate_limits`). A field blanked to `null` or `""` is caught here, not by schema.
- `uniqueness`: an `event_id` already in the published table with a different `content_sha256`.
  The same id with the same content is not a failure (the merge inserts nothing). The envelope
  carries `content_sha256`, computed by the producer and verified by the validator
  (`ops/events.py`).
- `timeliness`: `occurred_at` after landing + `future_tolerance_seconds` (block), older than
  `max_age_seconds` (block), older than `late_window_seconds` (warn: `late_data`).
- `distribution`: for every numeric field with a unit, the batch median (`info` row) and its robust
  z-score against the medians of the last `history_batches` published batches of the same source,
  read from `rl_ops.ops_dq_results`, not recomputed from the published table. Fewer than
  `min_history` batches: `warn`, `insufficient_history`. The MAD is widened by
  √(usual batch rows / this batch's rows) and never narrowed: a 20-row batch's median wanders
  more than a 100-row batch's by sampling alone, and the first fixtures showed exactly that false
  block. It cannot see a value shifted inside the normal spread (the `bad_publish` recovery
  drill), a wrong value in one row, or a shift in a field that is not listed as `numeric`.

## Freshness, the check without a batch

A batch that never comes cannot be checked, so freshness is not a file of this folder. The state machine
`rl-data-freshness` runs `ops/sql/freshness_lookup.sql` on a schedule, which is off by default, and compares the time since the last landing of
every source in `freshness_sources` with `freshness_window_seconds`. For the stalest source over the limit it writes
one row into `ops_dq_results`: `check_name` `freshness`, severity `warn`, `metric_name` `age_seconds`, no `batch_id`,
and the source in `column_name`. A source that never landed a batch is not reported.

## Columns the checks read

As fixed in `../../data-interfaces-v1.md`, section 7. Raw events table: `event_id`, `event_type`,
`occurred_at` (ISO 8601 string), `payload` (JSON string), `content_sha256`; partitions `source`, `dt`;
`"$path"`. The published table has every column of the raw table, with `occurred_at` as a UTC timestamp,
plus `batch_id`; the `MERGE` fills them all (`STG_COLUMNS` in `ops/render_sql.py`).
