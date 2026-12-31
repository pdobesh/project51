"""Where the rows come from: the Reader protocol, a reader over local JSON files, the queries of the live reader.

A reader returns rows as the source has them, with more columns or fewer; triage_tools/record_task.py picks the
allowed ones, checks every value and refuses a row that lacks one. Numbers may be text, as Athena returns them.

The rows of each method:

    batch(batch_id)          one row of v_batch_status
    validation(batch)        one row per failure of the validator: rule, event_type, field, count, detail
    checks(batch)            rows of ops_dq_results, with batch_id
    fields(batch)            one row per event type, field and JSON type found in the batch:
                             event_type, field, type, row_count (rows with the field), event_rows (rows of the type), and
                             one row per event type with field and type null, so that rows without any field count.
                             The envelope columns are fields too.
    recent(batch, as_of, days)   rows of v_batch_status of the same source, up to as_of
    column(batch, name, event_types)   a ColumnRows: the statistics, those of the last published batches, and the
                             text values, all three over the rows of these event types only; None: over every row.
                             Another type does not have the field, and its rows would count as lost values.

Every query has its own ID, one per column too. With one query for all columns, an evidence ID would not say
which column was read, and "grounded" would mean nothing.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True)
class Rows:
    query_id: str
    rows: list[dict]


@dataclass(frozen=True)
class ColumnRows:
    """stats: row_count, null_count, median, spread. history: batches, null_rate, median, spread.
    values: one row per distinct text value, value and row_count; empty for a column without text."""

    query_id: str
    stats: dict
    history: dict
    values: list[dict]


class ReaderError(Exception):
    """The source gave no rows. The text names the method and a code, never a query, a row or an AWS message."""


class Reader(Protocol):
    def batch(self, batch_id: str) -> Rows: ...
    def validation(self, batch: dict) -> Rows: ...
    def checks(self, batch: dict) -> Rows: ...
    def fields(self, batch: dict) -> Rows: ...
    def recent(self, batch: dict, as_of: str, days: int) -> Rows: ...
    def column(self, batch: dict, name: str, event_types: list[str] | None) -> ColumnRows: ...


class LocalReader:
    """Rows from a folder: batch.json, validation.json, checks.json, fields.json, recent.json, each
    {"query_id", "rows"}, and columns/<name>.json, {"query_id", "stats", "history", "values"}."""

    def __init__(self, folder: Path):
        self._folder = Path(folder)

    def _load(self, name: str) -> dict:
        return json.loads((self._folder / f"{name}.json").read_text(encoding="utf-8"))

    def _rows(self, name: str) -> Rows:
        return Rows(**self._load(name))

    def batch(self, batch_id: str) -> Rows:
        found = self._rows("batch")
        return Rows(found.query_id, [row for row in found.rows if row.get("batch_id") == batch_id])

    def validation(self, batch: dict) -> Rows:
        return self._rows("validation")

    def checks(self, batch: dict) -> Rows:
        return self._rows("checks")

    def fields(self, batch: dict) -> Rows:
        return self._rows("fields")

    def recent(self, batch: dict, as_of: str, days: int) -> Rows:
        return self._rows("recent")

    def column(self, batch: dict, name: str, event_types: list[str] | None) -> ColumnRows:
        return ColumnRows(**self._load(f"columns/{name}"))


# --- Athena: the queries -----------------------------------------------------------------------------------
# triage_tools/athena_reader.py runs them. Trino SQL (Athena engine version 3) over the tables of
# ../brief-12/ops/migrations/0001_ops_tables.sql and over rl_raw.events (../data-interfaces-v1.md,
# section 7). No Athena has run them; the tests run them on DuckDB.
#
# - Every list of columns is explicit: ops_batches and ops_quarantine hold the label, and `reason` holds the
#   diagnoser's rule, which gives the label away.
# - `?` is an execution parameter. The only value that enters a text is a column name, checked by render().
# - Every query but the first one filters by the source of the incident: another source names the classes.
# - The raw rows are read, not rl_stg.stg_events: a quarantined batch is not published, a batch that only repeats
#   events has no row of its own there, and that table keeps every source in the same files. Nothing under
#   incoming/ is ever deleted (Brief 12, CopyToQuarantine), so the rows of an old batch are still there.

HISTORY_BATCHES = 30  # history_batches of ../brief-12/checks/limits.yaml: the check and the tool look back equally far
COLUMN_NAME = re.compile(r"[a-z][a-z0-9_]{0,63}")

# The envelope: {field: (its text in rl_raw.events, its JSON type)}, the fields of contracts/event-fields.json. A field
# that is only here would be "added" in every batch, one that is only there "missing". `source`, `batch_id` and
# `payload` are in neither: the first two come from the object key, so when a line lacks one of them or carries
# another value, only the validator's failures say so.
ENVELOPE = {
    "event_id": ("event_id", "string"),
    "event_type": ("event_type", "string"),
    "schema_version": ("CAST(schema_version AS VARCHAR)", "number"),
    "occurred_at": ("occurred_at", "string"),
    "source_repo": ("source_repo", "string"),
    "source_commit": ("source_commit", "string"),
    "source_path": ("source_path", "string"),
    "content_sha256": ("content_sha256", "string"),
    "synthetic": ("CAST(synthetic AS VARCHAR)", "boolean"),
}

BATCH_COLUMNS = ("batch_id", "source", "dt", "row_count", "bytes", "status", "landed_at", "published_at", "occurred_min",
                 "occurred_max", "rows_inserted", "rows_existing")
CHECK_COLUMNS = ("batch_id", "check_name", "event_type", "column_name", "severity", "failing_rows", "row_count", "metric_name",
                 "metric_value", "limit_value")
RECENT_COLUMNS = ("batch_id", "dt", "status", "row_count", "landed_at", "published_at")

BATCH_SQL = f"SELECT {', '.join(BATCH_COLUMNS)}\nFROM rl_ops.v_batch_status\nWHERE batch_id = ?"

# The condition on batch_id also leaves out the freshness findings, whose batch_id is null. DISTINCT: the state
# machine repeats an INSERT that seemed to fail, and a finding must not count twice.
CHECKS_SQL = f"""SELECT DISTINCT {', '.join(CHECK_COLUMNS)}
FROM rl_ops.ops_dq_results
WHERE source = ? AND dt = ? AND batch_id = ? AND check_name <> 'freshness'
ORDER BY check_name, event_type, column_name, metric_name"""

RECENT_SQL = f"""SELECT {', '.join(RECENT_COLUMNS)}
FROM rl_ops.v_batch_status
WHERE source = ? AND landed_at >= CAST(from_iso8601_timestamp(?) AS TIMESTAMP)
  AND landed_at <= CAST(from_iso8601_timestamp(?) AS TIMESTAMP)
ORDER BY landed_at DESC, batch_id"""

# The failures of the validator are the JSON text ops_quarantine.failed_checks of the row with stage 'validate'; a
# batch that the audit stopped has its findings in ops_dq_results. Brief 12 cuts a long list and ends it with
# {"omitted": n}, an item without a rule. One row only: that INSERT can be repeated as well.
# In the validator's order, which the tools keep when they cut the list again.
VALIDATION_SQL = """SELECT json_extract_scalar(f.item, '$.rule') AS rule,
       json_extract_scalar(f.item, '$.event_type') AS event_type,
       json_extract_scalar(f.item, '$.field') AS field,
       json_extract_scalar(f.item, '$.count') AS "count",
       json_extract_scalar(f.item, '$.detail') AS detail
FROM (
    SELECT failed_checks
    FROM rl_ops.ops_quarantine
    WHERE source = ? AND dt = ? AND batch_id = ? AND stage = 'validate'
    ORDER BY recorded_at DESC
    LIMIT 1
) q
CROSS JOIN UNNEST(CAST(json_parse(q.failed_checks) AS ARRAY(JSON))) WITH ORDINALITY AS f (item, place)
WHERE json_extract_scalar(f.item, '$.rule') IS NOT NULL
ORDER BY f.place"""

# One row per event type, field and JSON type, and one per event type without a field: a line that is empty has no field at
# all, and without that row the batch would look as if it had fewer rows and no missing field. A payload that is not an object has no fields. In
# the envelope a missing field and a null are the same: the table shows NULL.
# The table is read once: Athena reads it again for every mention of a WITH query, and `"$path" LIKE` does not narrow what it
# reads, so three mentions were three whole days under the workgroup's limit. Each row carries its fields as one list: a character for the type and the
# name behind it. In the payload that is the first one of the value's JSON text; the envelope has letters that no JSON value
# starts with, so a payload field with the name of an envelope field stays a row of its own.
ENVELOPE_START = {"string": "S", "number": "N", "boolean": "B"}
FIELDS_SQL = f"""WITH batch AS (
    SELECT event_type, TRY(CAST(json_parse(payload) AS MAP(VARCHAR, JSON))) AS fields, count(*) OVER (PARTITION BY event_type) AS event_rows,
           ARRAY[{', '.join(f"CASE WHEN {name} IS NOT NULL THEN '{ENVELOPE_START[kind]}{name}' END" for name, (_, kind) in ENVELOPE.items())}, ''] AS envelope
    FROM rl_raw.events
    WHERE source = ? AND dt = ? AND "$path" LIKE ?
),
listed AS (
    SELECT event_type, event_rows, envelope,
           transform(map_keys(fields), name -> concat(coalesce(substr(json_format(fields[name]), 1, 1), 'n'), name)) AS found
    FROM batch
)
SELECT l.event_type, CASE WHEN f.item <> '' THEN substr(f.item, 2) END AS field,
       CASE substr(f.item, 1, 1) WHEN '"' THEN 'string' WHEN 'S' THEN 'string' WHEN '{{' THEN 'object' WHEN '[' THEN 'array'
            WHEN 't' THEN 'boolean' WHEN 'f' THEN 'boolean' WHEN 'B' THEN 'boolean' WHEN 'n' THEN 'null' WHEN '' THEN NULL
            ELSE 'number' END AS type,
       count(*) AS row_count, max(l.event_rows) AS event_rows
FROM listed l CROSS JOIN UNNEST(concat(coalesce(l.found, ARRAY[]), l.envelope)) AS f (item)
WHERE f.item IS NOT NULL
GROUP BY 1, 2, 3, substr(f.item, 1, 1) IN ('S', 'N', 'B')"""

# The published batches before this one: what the distribution check of Brief 12 compared it with, as long as none
# of them was removed since. A batch that landed later is no history, also when the recording is made much later.
PREVIOUS_SQL = f"""SELECT batch_id, dt
FROM rl_ops.v_batch_status
WHERE source = ? AND status = 'published' AND batch_id <> ? AND landed_at < CAST(from_iso8601_timestamp(?) AS TIMESTAMP)
ORDER BY published_at DESC, batch_id
LIMIT {HISTORY_BATCHES}"""

# Three queries over one column. ${text}: its value as text. ${types}: the condition on the event types that have the
# field, joined by commas in one parameter. A value counts as lost when the field is missing, null or empty, as in Brief 12's
# completeness check; only that check also counts every list as lost. 1e18 is service.NUMBER_MAX: a larger number, and the
# text "NaN", has no part in the median.
COLUMN_SQL = """WITH batch AS (
    SELECT text, CASE WHEN abs(TRY_CAST(text AS DOUBLE)) < 1e18 THEN TRY_CAST(text AS DOUBLE) END AS number
    FROM (
        SELECT ${text} AS text
        FROM rl_raw.events
        WHERE source = ? AND dt = ? AND "$path" LIKE ?${types}
    ) e
),
middle AS (SELECT approx_percentile(number, 0.5) AS median FROM batch)
SELECT count(*) AS row_count, count_if(b.text IS NULL OR b.text = '') AS null_count, max(m.median) AS median,
       approx_percentile(abs(b.number - m.median), 0.5) AS spread
FROM batch b CROSS JOIN middle m"""

# The usual batch: the same numbers for each of the previous batches, then the middle one of the batches. So a large
# batch counts as much as a small one, and `median` is the history median of Brief 12's distribution check.
# `batches` counts those that have rows of these event types at all.
HISTORY_SQL = f"""WITH batch AS (
    SELECT file, text, CASE WHEN abs(TRY_CAST(text AS DOUBLE)) < 1e18 THEN TRY_CAST(text AS DOUBLE) END AS number
    FROM (
        SELECT "$path" AS file, ${{text}} AS text
        FROM rl_raw.events
        WHERE source = ? AND dt IN ({', '.join('?' * HISTORY_BATCHES)})
          AND regexp_extract("$path", '/batch=([0-9a-f]{{16}})/', 1) IN ({', '.join('?' * HISTORY_BATCHES)})${{types}}
    ) e
),
middle AS (SELECT file, approx_percentile(number, 0.5) AS median FROM batch GROUP BY file),
one AS (
    SELECT b.file, CAST(count_if(b.text IS NULL OR b.text = '') AS DOUBLE) / count(*) AS null_rate, max(m.median) AS median,
           approx_percentile(abs(b.number - m.median), 0.5) AS spread
    FROM batch b JOIN middle m ON m.file = b.file
    GROUP BY b.file
)
SELECT count(*) AS batches, approx_percentile(null_rate, 0.5) AS null_rate, approx_percentile(median, 0.5) AS median,
       approx_percentile(spread, 0.5) AS spread
FROM one"""

# The candidates of assemble.choose(): the same three orders, so its choice is that of the full list. Texts only: a
# number that came as a text is one, and seeing it is the point.
VALUES_SQL = """WITH counted AS (
    SELECT value, count(*) AS row_count
    FROM (
        SELECT ${string} AS value
        FROM rl_raw.events
        WHERE source = ? AND dt = ? AND "$path" LIKE ?${types}
    ) e
    WHERE value <> ''
    GROUP BY value
),
ranked AS (
    SELECT value, row_count,
           row_number() OVER (ORDER BY length(value) DESC, value) AS by_length,
           row_number() OVER (ORDER BY row_count DESC, value) AS by_rows,
           row_number() OVER (ORDER BY value) AS by_value
    FROM counted
)
SELECT value, row_count FROM ranked WHERE by_length = 1 OR by_rows <= 2 OR by_value <= 3"""

# A payload field as text, and the same only when it is no number and no boolean. json_extract_scalar gives nothing for a
# list, and assemble.Contract.columns() wants a list as JSON text. So an empty list is a value, not a lost one.
FIELD_JSON = "json_format(json_extract(payload, '$.${column}'))"
FIELD_LIST = f"CASE WHEN substr({FIELD_JSON}, 1, 1) IN ('[', '{{') THEN {FIELD_JSON} END"
FIELD_TEXT = f"coalesce({FIELD_LIST}, json_extract_scalar(payload, '$.${{column}}'))"
FIELD_STRING = f"CASE WHEN substr({FIELD_JSON}, 1, 1) IN ('\"', '[', '{{') THEN {FIELD_TEXT} END"
TYPES = " AND contains(split(?, ','), event_type)"


def has_strings(name: str, event_types: list[str] | None) -> bool:
    """False for an envelope column that is no text in the table, so there is nothing to ask for."""
    return event_types is not None or ENVELOPE[name][1] == "string"


def render(template: str, name: str, event_types: list[str] | None) -> str:
    """One of the three column queries for one column. event_types as in Reader.column(): None is a column of the
    envelope, a list a field of the payload.

    The callers take the name from the contract (assemble.Contract.columns). The check here is the last line, because
    this is the one place where a value gets into the text of a query.
    """
    known = name in ENVELOPE if event_types is None else COLUMN_NAME.fullmatch(name)
    if not known:
        raise ReaderError("column: wrong_name")
    if event_types is None:
        text = string = ENVELOPE[name][0]
    else:
        text, string = (part.replace("${column}", name) for part in (FIELD_TEXT, FIELD_STRING))
    types = "" if event_types is None else TYPES
    return template.replace("${text}", text).replace("${string}", string).replace("${types}", types)
