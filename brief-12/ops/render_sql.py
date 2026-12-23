"""Render every statement the state machine runs, from ops/sql/<kind>.sql.

The Lambda ``rl-data-fn-validate`` (action ``render``) and the DuckDB tests call the same function:

    sql = render("merge", {"batch": {...}})
    sql = render_set("intake", {"batch": {...}})["lookup_sha"]

``render_set`` renders in one Lambda call every statement whose values are known at that point
(PLAN.md D28). ``payload`` is the Lambda payload of the render state; fields a kind does not use are ignored.
Conventions (the ``${name}`` syntax, the allow lists, ``RenderError``) come from render_check.py.

``batch`` is what Register returns. Used here: ``batch_id``, ``source``, ``dt``, ``s3_key``,
``version_id``, ``object_sha256``, ``bytes``, ``row_count``, ``execution_name``, ``landed_at``,
``occurred_min``, ``occurred_max`` (the column names of ops_batches) and ``quarantine_key``.

How values enter the SQL:

* identifiers, hashes, keys, dates and numbers must match an allow list or a strict type;
* free text (error causes, reasons, failed checks) is cleaned, cut, then quoted. It cannot fail;
* a placeholder ending in ``_lit`` stands for a complete literal or a typed NULL, every other
  string placeholder is quoted in the template;
* substitution is one pass: a value containing ``${...}`` is never expanded.

An optional section or field that is missing, ``None``, ``{}`` or ``""`` becomes NULL.
Standard library only, except that render_check.py imports PyYAML for the limits.
"""

from __future__ import annotations

import json
import math
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from ops.render_check import CHECK_NAMES, PATTERNS, RenderError, _sub, load_limits, render_check

SQL_DIR = Path(__file__).resolve().parent / "sql"

DEPLOYED_TABLES = {
    "events_table": "rl_raw.events",
    "stg_table": "rl_stg.stg_events",
    "batches_table": "rl_ops.ops_batches",
    "dq_table": "rl_ops.ops_dq_results",
    "quarantine_table": "rl_ops.ops_quarantine",
    "status_view": "rl_ops.v_batch_status",
}

# Every column of rl_raw.events plus batch_id, as data-interfaces-v1.md section 7 promises to the readers
# of stg_events, and the only place that names them: (published column, expression over rl_raw.events).
# None may be left out: a column missing here is NULL in every published row, and the marts' filter
# "not synthetic" drops such a row without an error. AT TIME ZONE keeps an offset other than Z from being
# dropped by the cast.
STG_COLUMNS = (
    ("event_id", "event_id"),
    ("event_type", "event_type"),
    ("schema_version", "schema_version"),
    ("source", "source"),
    ("dt", "dt"),
    ("occurred_at", "CAST(from_iso8601_timestamp(occurred_at) AT TIME ZONE 'UTC' AS TIMESTAMP(6))"),
    ("source_repo", "source_repo"),
    ("source_commit", "source_commit"),
    ("source_path", "source_path"),
    ("synthetic", "synthetic"),
    ("payload", "payload"),
    ("content_sha256", "content_sha256"),
    ("batch_id", "'${batch_id}'"),
)

# The statuses the ingest machine writes. "unpublished" is written by unpublished_row.sql only (D17).
STATUSES = ("received", "validated", "audited", "published", "quarantined", "duplicate_object", "error")
STAGES = ("validate", "audit")

MAX_REASON = 1000          # characters of free text in ops_batches.reason
MAX_NAME = 200             # a column name reported by the diagnoser can come from the data
MAX_FINDINGS = 50          # rows in failed_checks
MAX_FAILED_CHECKS = 20000  # characters of ops_quarantine.failed_checks
MAX_SOURCES = 100
LOCK_SECONDS = 3600        # a lock whose holder cannot be read counts as left behind after this (D6); Register uses it too

# Statement sets: name of the statement -> (kind, fields the state machine does not send).
# "intake" also holds "checks", see render_set.
SETS = {
    "intake": {
        "lookup_sha": ("lookup_sha", {}),
        "duplicate_object": ("status", {"status": "duplicate_object"}),
        "received": ("status", {"status": "received"}),
        "validated": ("status", {"status": "validated"}),
        "summary": ("summary", {}),
    },
    "publish": {
        "audited": ("status", {"status": "audited"}),
        "count_existing": ("count_existing", {}),
        "merge": ("merge", {}),
        "count_after": ("count_after", {}),
        "snapshot": ("snapshot", {}),
    },
    "unpublish": {
        "count_rows": ("unpublish_count", {}),
        "delete_rows": ("unpublish_delete", {}),
        "snapshot": ("snapshot", {}),
    },
}

_PATTERNS = {
    **PATTERNS,
    "sha256": re.compile(r"[0-9a-f]{64}"),
    "version_id": re.compile(r"[A-Za-z0-9._~+/=-]{1,1024}"),
    "execution_name": re.compile(r"[A-Za-z0-9_.-]{1,80}"),
    "integer": re.compile(r"[0-9]{1,19}"),
    "epoch": re.compile(r"[0-9]{9,13}(?:\.[0-9]{1,9})?"),
}
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]+")

NULL_TEXT = "CAST(NULL AS VARCHAR)"
NULL_INT = "CAST(NULL AS BIGINT)"
NULL_TS = "CAST(NULL AS TIMESTAMP(6))"


# --- strict values ----------------------------------------------------------------------------

def _allow(kind: str, value: Any) -> str:
    """fullmatch and ASCII: ``$`` alone would accept a trailing newline, ``\\d`` other digits."""
    if not isinstance(value, str) or not value.isascii() or not _PATTERNS[kind].fullmatch(value):
        raise RenderError(f"value {_shorten(repr(value), 80)} is not a valid {kind}")
    return value


def _one_of(name: str, value: Any, allowed: tuple[str, ...]) -> str:
    if value not in allowed:
        raise RenderError(f"{name} {_shorten(repr(value), 80)} is not one of {', '.join(allowed)}")
    return value


def _int(name: str, value: Any) -> int:
    """A non-negative BIGINT, as a number or as the string Athena returns."""
    if isinstance(value, str) and value.isascii() and _PATTERNS["integer"].fullmatch(value):
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < 2**63:
        raise RenderError(f"{name} {_shorten(repr(value), 80)} is not a non-negative integer")
    return value


def _moment(value: Any) -> datetime:
    text = _allow("timestamp", value)
    try:
        return datetime.fromisoformat(text)
    except ValueError as exc:
        raise RenderError(f"value {text!r} is not a valid timestamp") from exc


def _completed_at(value: Any) -> datetime:
    """The merge query's CompletionDateTime. Step Functions' Athena integration may give epoch
    milliseconds instead of ISO 8601 (confirm on the skeleton), so both are read; anything below
    10**11 is seconds."""
    if isinstance(value, bool):
        raise RenderError("completion time is a boolean")
    if isinstance(value, (int, float)):
        value = str(value)
    if isinstance(value, str) and value.isascii() and _PATTERNS["epoch"].fullmatch(value):
        number = float(value)
        seconds = number / 1000 if number >= 1e11 else number
        return datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=seconds)
    return _moment(value)


def _day(value: Any) -> str:
    text = _allow("dt", value)
    try:
        datetime.strptime(text, "%Y-%m-%d")
    except ValueError as exc:
        raise RenderError(f"value {text!r} is not a valid dt") from exc
    return text


def _ts_lit(moment: datetime) -> str:
    """Six fraction digits make the literal a timestamp(6), the type of the Iceberg columns."""
    return f"TIMESTAMP '{moment.replace(tzinfo=None).isoformat(sep=' ', timespec='microseconds')}'"


def _missing(value: Any) -> bool:
    return value is None or value == "" or value == {}


def _opt(value: Any, null: str, literal: Callable[[Any], str]) -> str:
    return null if _missing(value) else literal(value)


def _opt_int(name: str, value: Any) -> str:
    return _opt(value, NULL_INT, lambda v: str(_int(name, v)))


def _opt_ts(value: Any) -> str:
    return _opt(value, NULL_TS, lambda v: _ts_lit(_moment(v)))


def _opt_name(kind: str, value: Any) -> str:
    return _opt(value, NULL_TEXT, lambda v: _quote(_allow(kind, v)))


# --- free text --------------------------------------------------------------------------------

def _clean(value: Any) -> str:
    """One line of valid UTF-8: control characters become a space, lone surrogates a "?"."""
    text = value if isinstance(value, str) else json.dumps(value, default=str)
    return _CONTROL.sub(" ", text.encode("utf-8", "replace").decode("utf-8")).strip()


def _shorten(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _quote(text: str) -> str:
    """A standard SQL string literal; Trino has no backslash escapes."""
    return "'" + text.replace("'", "''") + "'"


def _text(value: Any, limit: int) -> str:
    """Cut first, quote second: the other order could cut a doubled quote in half."""
    text = "" if _missing(value) else _shorten(_clean(value), limit)
    return _quote(text) if text else NULL_TEXT


def _clip_value(value: Any) -> Any:
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, (int, float)) and abs(value) < 2**63:
        return value
    return _shorten(_clean(value), MAX_NAME)


def _clip_item(item: Any) -> dict:
    if not isinstance(item, dict):
        return {"detail": _clip_value(item)}
    return {_shorten(_clean(k), 64): _clip_value(v) for k, v in list(item.items())[:12]}


def _json_list(items: list) -> str:
    """A JSON array within MAX_FAILED_CHECKS. Whole items are dropped, never half of one, so the
    stored string always parses; the last item then says how many are missing."""
    out: list[dict] = []
    size = 2
    for item in items[:MAX_FINDINGS]:
        clipped = _clip_item(item)
        size += len(json.dumps(clipped)) + 2
        if size > MAX_FAILED_CHECKS - 40:
            break
        out.append(clipped)
    if len(out) < len(items):
        out.append({"omitted": len(items) - len(out)})
    return json.dumps(out)


def _parse_list(text: str) -> list | None:
    try:
        parsed = json.loads(text)
    except (ValueError, RecursionError):
        return None
    return parsed if isinstance(parsed, list) else None


# --- payload sections -------------------------------------------------------------------------

def _section(payload: dict, name: str) -> dict:
    """An optional object of the payload; the state machine sends {} where nothing was recorded."""
    value = payload.get(name)
    return value if isinstance(value, dict) else {}


def _batch(payload: dict) -> dict:
    batch = _section(payload, "batch")
    if not batch:
        raise RenderError("payload has no batch")
    return batch


def _identity(batch: dict) -> dict[str, str]:
    return {"batch_id": _allow("batch_id", batch.get("batch_id")),
            "source": _allow("source", batch.get("source")),
            "dt": _day(batch.get("dt"))}


def _key(batch: dict, field: str, prefix: str) -> str:
    """The object key must be the fixed layout of this very batch, so it needs no pattern."""
    ids = _identity(batch)
    expected = f"{prefix}/source={ids['source']}/dt={ids['dt']}/batch={ids['batch_id']}/events.ndjson"
    if batch.get(field) != expected:
        raise RenderError(f"{field} {_shorten(repr(batch.get(field)), 200)} is not the key of this batch")
    return expected


def _occurred_range(batch: dict) -> dict[str, str]:
    """D12's partition predicate, widened to whole milliseconds: Trino's from_iso8601_timestamp
    keeps only milliseconds, so a bound with microseconds could exclude the batch's own first row."""
    low, high = _moment(batch.get("occurred_min")), _moment(batch.get("occurred_max"))
    if low > high:
        raise RenderError("occurred_min is later than occurred_max")
    low -= timedelta(microseconds=low.microsecond % 1000)
    high += timedelta(microseconds=-high.microsecond % 1000)
    return {"occurred_from_lit": _ts_lit(low), "occurred_to_lit": _ts_lit(high)}


def _findings(payload: dict) -> list:
    """summary.failed_checks as a list; text that is not a JSON list becomes one item."""
    raw = _section(payload, "summary").get("failed_checks")
    if _missing(raw):
        return []
    parsed = _parse_list(_clean(raw))
    return [raw] if parsed is None else parsed


def _failed_checks(payload: dict, stage: str) -> str:
    if stage == "validate":
        failures = _section(payload, "validation").get("failures")
        if _missing(failures):
            return "[]"
        return _json_list(failures if isinstance(failures, list) else [failures])
    raw = _section(payload, "summary").get("failed_checks")
    if isinstance(raw, str):
        text = _clean(raw)
        if len(text) <= MAX_FAILED_CHECKS and _parse_list(text) is not None:
            return text  # the summary's own string, unchanged
    return _json_list(_findings(payload))


# --- one mapping per kind ---------------------------------------------------------------------

def _lookup_sha(payload: dict, tables: dict, limits: dict | None) -> dict[str, str]:
    batch = _batch(payload)
    return {"object_sha256": _allow("sha256", batch.get("object_sha256")),
            "batch_id": _allow("batch_id", batch.get("batch_id"))}


def _published(payload: dict) -> dict[str, str]:
    publish = _section(payload, "publish")
    existing, after = _int("existing", publish.get("existing")), _int("after", publish.get("after"))
    if after < existing:
        raise RenderError(f"{after} rows after the merge, {existing} before it")
    newest, before = publish.get("snapshot_after"), publish.get("snapshot_before")
    if after == existing:
        # A merge that inserts nothing may commit no snapshot (open in D12); the second newest is
        # then the state before an earlier batch. The newest one holds the right content either way.
        before = newest
    return {"published_at_lit": _ts_lit(_completed_at(publish.get("published_at"))),
            "rows_inserted_lit": str(after - existing),
            "rows_existing_lit": str(existing),
            "snapshot_before_lit": _opt_int("snapshot_before", before),
            "snapshot_after_lit": _opt_int("snapshot_after", newest)}


def _reason(status: str, payload: dict) -> Any:
    if status == "audited":  # passed, but the warnings are worth reading in the log
        named = [f for f in _findings(payload) if isinstance(f, dict)]
        return "; ".join(f"{f.get('severity')} {f.get('check_name')}.{f.get('column_name')} {f.get('metric_name')}"
                         for f in named)
    if status == "quarantined":
        return _section(payload, "diagnosis").get("rule")
    if status == "published":  # the lock had already expired or been taken: recorded, not fatal
        failed = _section(payload, "lock_release").get("Error")
        return None if _missing(failed) else f"lock_release: {_clean(failed)}"
    if status == "error":
        if not _missing(payload.get("error_reason")):
            return payload["error_reason"]
        error = _section(payload, "error")
        return ": ".join(_clean(error[k]) for k in ("Error", "Cause") if not _missing(error.get(k)))
    return None


def _status(payload: dict, tables: dict, limits: dict | None) -> dict[str, str]:
    status = _one_of("status", payload.get("status"), STATUSES)
    batch = _batch(payload)
    mapping = {
        **_identity(batch),
        "s3_key": _key(batch, "s3_key", "incoming"),
        "version_id_lit": _opt_name("version_id", batch.get("version_id")),
        "object_sha256": _allow("sha256", batch.get("object_sha256")),
        "bytes_lit": _opt_int("bytes", batch.get("bytes")),
        "row_count_lit": _opt_int("row_count", batch.get("row_count")),
        "execution_name": _allow("execution_name", batch.get("execution_name")),
        "landed_at_lit": _ts_lit(_moment(batch.get("landed_at"))),
        # missing when no line of the object had a readable occurred_at; validation then fails it
        "occurred_min_lit": _opt_ts(batch.get("occurred_min")),
        "occurred_max_lit": _opt_ts(batch.get("occurred_max")),
        "status": status,
        "reason_lit": _text(_reason(status, payload), MAX_REASON),
        "stage_lit": NULL_TEXT, "label_lit": NULL_TEXT,
        "label_table_lit": NULL_TEXT, "label_column_lit": NULL_TEXT,
        "published_at_lit": NULL_TS,
        "rows_inserted_lit": NULL_INT, "rows_existing_lit": NULL_INT,
        "snapshot_before_lit": NULL_INT, "snapshot_after_lit": NULL_INT,
        "lock_acquired_at_lit": _opt_ts(_section(payload, "lock").get("acquired_at")),
        "lock_released_at_lit": _opt_ts(_section(payload, "lock_release").get("released_at")),
    }
    if status == "published":
        mapping.update(_published(payload))
    if status == "quarantined":
        diagnosis = _section(payload, "diagnosis")
        mapping.update({
            "stage_lit": _quote(_one_of("stage", payload.get("stage"), STAGES)),
            "label_lit": _quote(_allow("field", diagnosis.get("label"))),
            "label_table_lit": _opt_name("table", diagnosis.get("table")),
            "label_column_lit": _text(diagnosis.get("column"), MAX_NAME),
        })
    return mapping


def _check_insert(payload: dict, tables: dict, limits: dict | None) -> dict[str, str]:
    name = _one_of("check", payload.get("check"), CHECK_NAMES)
    batch = _batch(payload)
    ids = _identity(batch)
    ctx = dict(ids)
    for key in ("landed_at", "occurred_min", "occurred_max"):
        _moment(batch.get(key))
        ctx[key] = batch[key]
    select = render_check(name, ctx, load_limits() if limits is None else limits, tables)
    return {**ids, "check_select": select.strip()}


def _summary(payload: dict, tables: dict, limits: dict | None) -> dict[str, str]:
    return {**_identity(_batch(payload)), "max_findings": str(MAX_FINDINGS)}


def _count_existing(payload: dict, tables: dict, limits: dict | None) -> dict[str, str]:
    batch = _batch(payload)
    return {**_identity(batch), **_occurred_range(batch)}


def _count_after(payload: dict, tables: dict, limits: dict | None) -> dict[str, str]:
    batch = _batch(payload)
    return {**_identity(batch), **_occurred_range(batch),
            "row_count": str(_int("row_count", batch.get("row_count")))}


def _merge(payload: dict, tables: dict, limits: dict | None) -> dict[str, str]:
    batch = _batch(payload)
    ids = _identity(batch)
    return {**ids, **_occurred_range(batch),
            "stg_select": ",\n        ".join(f"{_sub(expr, ids)} AS {column}" for column, expr in STG_COLUMNS),
            "stg_columns": ", ".join(column for column, _ in STG_COLUMNS),
            "stg_values": ", ".join(f"s.{column}" for column, _ in STG_COLUMNS)}


def _snapshot(payload: dict, tables: dict, limits: dict | None) -> dict[str, str]:
    *database, table = tables["stg_table"].split(".")
    return {"stg_snapshots_table": ".".join([*(f'"{d}"' for d in database), f'"{table}$snapshots"'])}


def _quarantine_row(payload: dict, tables: dict, limits: dict | None) -> dict[str, str]:
    batch = _batch(payload)
    stage = _one_of("stage", payload.get("stage"), STAGES)
    return {**_identity(batch),
            "s3_key": _key(batch, "s3_key", "incoming"),
            "version_id_lit": _opt_name("version_id", batch.get("version_id")),
            "quarantine_key": _key(batch, "quarantine_key", "quarantine"),
            "stage_lit": _quote(stage),
            "failed_checks_lit": _quote(_failed_checks(payload, stage))}


def _freshness_lookup(payload: dict, tables: dict, limits: dict | None) -> dict[str, str]:
    sources = payload.get("sources")
    if not isinstance(sources, list) or not 1 <= len(sources) <= MAX_SOURCES:
        raise RenderError(f"sources must be a list of 1 to {MAX_SOURCES} names")
    return {"now_lit": _ts_lit(_moment(payload.get("now"))),
            "window_seconds": str(_int("window_seconds", payload.get("window_seconds"))),
            "source_list": ", ".join(_quote(s) for s in sorted({_allow("source", s) for s in sources}))}


def _freshness_result(payload: dict, tables: dict, limits: dict | None) -> dict[str, str]:
    return {"dt": _moment(payload.get("now")).date().isoformat(),
            "source": _allow("source", payload.get("source")),
            "age_seconds": str(_int("age_seconds", payload.get("age_seconds"))),
            "window_seconds": str(_int("window_seconds", payload.get("window_seconds")))}


def _unpublish_lookup(payload: dict, tables: dict, limits: dict | None) -> dict[str, str]:
    return {"batch_id": _allow("batch_id", _batch(payload).get("batch_id")), "lock_seconds": str(LOCK_SECONDS)}


def _unpublish_rows(payload: dict, tables: dict, limits: dict | None) -> dict[str, str]:
    batch = _batch(payload)
    return {"batch_id": _allow("batch_id", batch.get("batch_id")), **_occurred_range(batch)}


def _unpublished_row(payload: dict, tables: dict, limits: dict | None) -> dict[str, str]:
    removal = _section(payload, "removal")
    deleted = _int("rows_deleted", removal.get("rows_deleted"))
    newest, before = removal.get("snapshot_after"), removal.get("snapshot_before")
    return {"batch_id": _allow("batch_id", _batch(payload).get("batch_id")),
            "execution_name": _allow("execution_name", payload.get("execution_name")),
            "reason_lit": _text(payload.get("reason"), MAX_REASON),
            "rows_deleted_lit": str(deleted),
            # Nothing deleted: an earlier run removed the rows and could not record it. The second
            # newest snapshot then need not be the state before the removal.
            "snapshot_before_lit": _opt_int("snapshot_before", before if deleted else None),
            "snapshot_after_lit": _opt_int("snapshot_after", newest),
            "lock_acquired_at_lit": _opt_ts(_section(payload, "lock").get("acquired_at")),
            "lock_released_at_lit": _opt_ts(_section(payload, "lock_release").get("released_at"))}


_MAPPINGS: dict[str, Callable[[dict, dict, dict | None], dict[str, str]]] = {
    "lookup_sha": _lookup_sha,
    "status": _status,
    "check": _check_insert,
    "summary": _summary,
    "count_existing": _count_existing,
    "merge": _merge,
    "count_after": _count_after,
    "snapshot": _snapshot,
    "quarantine_row": _quarantine_row,
    "freshness_lookup": _freshness_lookup,
    "freshness_result": _freshness_result,
    "unpublish_lookup": _unpublish_lookup,
    "unpublish_count": _unpublish_rows,
    "unpublish_delete": _unpublish_rows,
    "unpublished_row": _unpublished_row,
}
KINDS = tuple(_MAPPINGS)


def _template(kind: str) -> str:
    """The template without its comment lines, so the statement starts with its verb."""
    lines = (SQL_DIR / f"{kind}.sql").read_text(encoding="utf-8").splitlines()
    return "\n".join(line for line in lines if not line.lstrip().startswith("--")).strip()


def render(kind: str, payload: dict, tables: dict[str, str] | None = None, limits: dict | None = None) -> str:
    """SQL text of one statement. ``tables`` overrides DEPLOYED_TABLES; ``limits`` is the parsed
    checks/limits.yaml, read from the file when a check needs it and none was given."""
    if not isinstance(kind, str) or kind not in _MAPPINGS:
        raise RenderError(f"unknown kind {_shorten(repr(kind), 80)}")
    if not isinstance(payload, dict):
        raise RenderError("payload is not an object")
    names = {key: _allow("table", name) for key, name in {**DEPLOYED_TABLES, **(tables or {})}.items()}
    return _sub(_template(kind), {**names, **_MAPPINGS[kind](payload, names, limits)}) + "\n"


def render_set(name: str, payload: dict, tables: dict[str, str] | None = None, limits: dict | None = None) -> dict[str, Any]:
    """The statements of one set, by name. The set "intake" adds ``checks``: one {check, sql} per
    audit check, in the order of CHECK_NAMES.

    The intake is rendered before the validation. An object without a single readable occurred_at
    must still reach quarantine, and the checks cannot be rendered for it, so ``checks`` is then
    empty. The state machine refuses to publish unless every check has run (AllChecksRan).

    Indentation is taken out: the statements travel through the state, which may hold 256 KiB, and the
    checks have one block per payload field. No template has a string literal over a line end."""
    if not isinstance(name, str) or name not in SETS:
        raise RenderError(f"unknown set {_shorten(repr(name), 80)}")
    if not isinstance(payload, dict):
        raise RenderError("payload is not an object")
    def flat(kind: str, fields: dict) -> str:
        return re.sub(r"\n[ \t]+", "\n", render(kind, {**payload, **fields}, tables, limits))

    out: dict[str, Any] = {statement: flat(kind, fixed)
                           for statement, (kind, fixed) in SETS[name].items()}
    if name == "intake":
        batch = _batch(payload)
        timed = not (_missing(batch.get("occurred_min")) or _missing(batch.get("occurred_max")))
        limits = load_limits() if limits is None else limits
        out["checks"] = [{"check": check, "sql": flat("check", {"check": check})}
                         for check in (CHECK_NAMES if timed else ())]
    return out
