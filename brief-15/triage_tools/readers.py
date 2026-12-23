"""Where the recorder gets its rows: the Reader protocol, a reader over local JSON files, a stub for Athena.

A reader returns rows as the source has them, with more columns or fewer; triage_tools/record_task.py picks the
allowed ones, checks every value and refuses a row that lacks one. Numbers may be text, as Athena returns them.

The rows of each method:

    batch(batch_id)          one row of v_batch_status
    validation(batch)        one row per failure of the validator: rule, event_type, field, count, detail
    checks(batch)            rows of ops_dq_results, with batch_id
    fields(batch)            one row per event type, field and JSON type found in the batch:
                             event_type, field, type, row_count (rows with the field), event_rows (rows of the type).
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


# --- Athena: drafts ----------------------------------------------------------------------------------------
# UNTESTED. The tables of Brief 12 do not exist yet, and no engine has parsed these texts. Every list of columns
# is explicit: ops_batches and ops_quarantine hold the label, and `reason` holds the diagnoser's rule, which
# gives the label away. `?` is an execution parameter. ${column} is a key of the contract, checked as an identifier.

BATCH_COLUMNS = ("batch_id", "source", "dt", "row_count", "bytes", "status", "landed_at", "published_at", "occurred_min",
                 "occurred_max", "rows_inserted", "rows_existing")
CHECK_COLUMNS = ("batch_id", "check_name", "event_type", "column_name", "severity", "failing_rows", "row_count", "metric_name",
                 "metric_value", "limit_value")
RECENT_COLUMNS = ("batch_id", "dt", "status", "row_count", "landed_at", "published_at")

BATCH_SQL = f"SELECT {', '.join(BATCH_COLUMNS)}\nFROM rl_ops.v_batch_status\nWHERE batch_id = ?"

# The condition on batch_id also leaves out the freshness findings, whose batch_id is null.
CHECKS_SQL = f"""SELECT {', '.join(CHECK_COLUMNS)}
FROM rl_ops.ops_dq_results
WHERE batch_id = ? AND source = ? AND dt = ? AND check_name <> 'freshness'
ORDER BY check_name, event_type, column_name, metric_name"""

RECENT_SQL = f"""SELECT {', '.join(RECENT_COLUMNS)}
FROM rl_ops.v_batch_status
WHERE source = ? AND landed_at <= CAST(from_iso8601_timestamp(?) AS TIMESTAMP)
  AND landed_at >= CAST(from_iso8601_timestamp(?) AS TIMESTAMP)
ORDER BY landed_at DESC"""

# The failures of the validator are the JSON text ops_quarantine.failed_checks of the row with stage 'validate'.
# Brief 12 cuts a long list and ends it with {"omitted": n}. The columns are taken out in SQL, so the reader never
# holds the whole row.
VALIDATION_SQL = """SELECT json_extract_scalar(f.item, '$.rule') AS rule,
       json_extract_scalar(f.item, '$.event_type') AS event_type,
       json_extract_scalar(f.item, '$.field') AS field,
       json_extract_scalar(f.item, '$.count') AS "count",
       json_extract_scalar(f.item, '$.detail') AS detail
FROM rl_ops.ops_quarantine q
CROSS JOIN UNNEST(CAST(json_parse(q.failed_checks) AS ARRAY(JSON))) AS f (item)
WHERE q.batch_id = ? AND q.stage = 'validate' AND json_extract(f.item, '$.rule') IS NOT NULL"""

# Payload fields only. The envelope columns need one branch each (count of rows where the column is not null);
# a renamed envelope field shows as missing there, and its new name only in the validator's failures.
FIELDS_SQL = """WITH batch AS (
    SELECT event_type, CAST(json_parse(payload) AS MAP(VARCHAR, JSON)) AS fields
    FROM rl_raw.events
    WHERE source = ? AND dt = ? AND "$path" LIKE ?
),
sizes AS (SELECT event_type, count(*) AS event_rows FROM batch GROUP BY event_type),
found AS (
    SELECT b.event_type, f.field, substr(json_format(f.value), 1, 1) AS start
    FROM batch b CROSS JOIN UNNEST(b.fields) AS f (field, value)
)
SELECT f.event_type, f.field,
       CASE f.start WHEN '"' THEN 'string' WHEN '{' THEN 'object' WHEN '[' THEN 'array'
                    WHEN 't' THEN 'boolean' WHEN 'f' THEN 'boolean' WHEN 'n' THEN 'null' ELSE 'number' END AS type,
       count(*) AS row_count, max(s.event_rows) AS event_rows
FROM found f JOIN sizes s ON s.event_type IS NOT DISTINCT FROM f.event_type
GROUP BY 1, 2, 3"""

# The median and the spread (median absolute deviation) of one numeric payload field. The last parameter of this
# query and of the next one: the event types that have the field, joined by commas.
COLUMN_SQL = """WITH batch AS (
    SELECT json_extract_scalar(payload, '$.${column}') AS text
    FROM rl_raw.events
    WHERE source = ? AND dt = ? AND "$path" LIKE ? AND contains(split(?, ','), event_type)
),
middle AS (SELECT approx_percentile(TRY_CAST(text AS DOUBLE), 0.5) AS median FROM batch)
SELECT count(*) AS row_count, count_if(b.text IS NULL OR b.text = '') AS null_count, max(m.median) AS median,
       approx_percentile(abs(TRY_CAST(b.text AS DOUBLE) - m.median), 0.5) AS spread
FROM batch b CROSS JOIN middle m"""

# The candidates of record_task.sample(): the same three orders, so its choice is that of the full list.
VALUES_SQL = """WITH batch AS (
    SELECT json_extract_scalar(payload, '$.${column}') AS value
    FROM rl_raw.events
    WHERE source = ? AND dt = ? AND "$path" LIKE ? AND contains(split(?, ','), event_type)
),
counted AS (SELECT value, count(*) AS row_count FROM batch WHERE value <> '' GROUP BY value),
ranked AS (
    SELECT value, row_count,
           row_number() OVER (ORDER BY length(value) DESC, value) AS by_length,
           row_number() OVER (ORDER BY row_count DESC, value) AS by_rows,
           row_number() OVER (ORDER BY value) AS by_value
    FROM counted
)
SELECT value, row_count FROM ranked WHERE by_length = 1 OR by_rows <= 2 OR by_value <= 3"""

SQL = {"batch": BATCH_SQL, "checks": CHECKS_SQL, "recent": RECENT_SQL, "validation": VALIDATION_SQL, "fields": FIELDS_SQL,
       "column": COLUMN_SQL, "values": VALUES_SQL}


class AthenaReader:
    """Not built. It needs Brief 12's tables, a workgroup and the owner's profile.

    To build: run the texts of SQL with StartQueryExecution, one query per method and per column, and return the
    query execution ID with the rows. The statistics of the last published batches need a query of their own over
    the five batches before this one; it is not drafted, because the place of their rows is not decided.
    """

    def _not_built(self, *_: object):
        raise NotImplementedError("the live reader waits for the tables of Brief 12; use LocalReader")

    batch = validation = checks = fields = recent = column = _not_built
