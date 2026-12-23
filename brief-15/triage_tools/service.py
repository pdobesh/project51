"""The evidence tools: pure functions over one snapshot (docs/interfaces.md, sections 3 and 4).

    EvidenceService(snapshot).call(tool, arguments) -> dict
    evidence_ids(result) -> list[str]

No clock, no randomness, no I/O: the same snapshot and arguments give the same answer, in a replay and in a
live function that fills the snapshot from its queries. The standard library is enough, so the module fits
into a Lambda zip as it is.

What a result can hold:
- Every result is built key by key from the names in this file. A snapshot with a label, a reason, a stage
  or an object key gives the same results as one without.
- Every value is checked for its type: a number, a time, a day, an ID, a word of a closed list. Free text has
  one way out, untrusted().
- A name is trusted when the contract has it. For fields, the contract is the list of keys of
  snapshot["columns"]: the recorder takes them from the contract, never from the batch. A field that is not
  there is untrusted text, wherever it appears. Event types have the closed list vocabulary.EVENT_TYPES. The
  validator's `detail` is always untrusted, because its messages quote field names.

A value of the wrong type makes the whole result `unavailable`. It is never passed on, and never dropped
without a word: a block check that disappears would read as a batch with no failed check.

call() never raises for bad input of any type. An error body names the arguments, tools or contract columns
that exist, never what the caller sent and never a name from the data.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from datetime import datetime

from triage_tools import vocabulary
from triage_tools.schema import BATCHES_MAX, DAYS_MAX, SAMPLES_MAX, TEXT_MAX, TOOLS

RETRYABLE = {
    "invalid_arguments": False,
    "unknown_tool": False,
    "unknown_batch": False,
    "unknown_source": False,
    "unknown_column": False,
    "agent disabled": False,  # the switch of Brief 14; only the live function answers it
    "unavailable": True,
}
LISTED_MAX = 20  # field names and validator failures per list; the producer decides how many there are

BATCH_ID = re.compile(r"[0-9a-f]{16}")
IDENTIFIER = re.compile(r"[a-z][a-z0-9_]{0,63}")
QUERY_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
DAY_SECONDS = 86400
NUMBER_MAX = 10**18

ARGUMENTS = {tool["name"]: tool["inputSchema"]["properties"] for tool in TOOLS}


class _Refused(Exception):
    """An expected failure. `names` holds lists of names that the caller may use."""

    def __init__(self, code: str, **names: list[str]):
        super().__init__(code)
        self.body = {"error": code, "retryable": RETRYABLE[code], **names}


# --- values: each function returns the value when it has its type, else raises ------------------------


def _unavailable() -> _Refused:
    return _Refused("unavailable")


def _match(pattern: re.Pattern) -> Callable[[object], str]:
    def convert(value: object) -> str:
        if isinstance(value, str) and pattern.fullmatch(value):
            return value
        raise _unavailable()
    return convert


def _one_of(words: tuple[str, ...]) -> Callable[[object], str]:
    def convert(value: object) -> str:
        if isinstance(value, str) and value in words:
            return value
        raise _unavailable()
    return convert


def _number(value: object) -> int | float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not -NUMBER_MAX <= value <= NUMBER_MAX:
        raise _unavailable()  # NaN fails the comparison
    return value


def _count(value: object) -> int:
    if not isinstance(value, int) or _number(value) < 0:
        raise _unavailable()
    return value


def _failed(value: object) -> int:
    """The size of a failure: at least one, or it would not be one."""
    if _count(value) < 1:
        raise _unavailable()
    return value


def epoch(value: str) -> int:
    """Seconds since 1970 of a time in the form of the snapshot. Raises ValueError for any other text."""
    if not TIME.fullmatch(value):
        raise ValueError("not a time")
    return math.floor(datetime.fromisoformat(value).timestamp())


def _time(value: object) -> str:
    try:
        epoch(value)
    except (TypeError, ValueError, OverflowError, OSError):
        raise _unavailable() from None
    return value


def _or_none(convert: Callable) -> Callable:
    return lambda value: None if value is None else convert(value)


def _object(value: object) -> dict:
    if not isinstance(value, dict):
        raise _unavailable()
    return value


def _objects(value: object) -> list[dict]:
    if not isinstance(value, list):
        raise _unavailable()
    return [_object(item) for item in value]


def _pick(row: dict, columns: dict[str, Callable]) -> dict:
    """The allow list of a tool: only these columns, each through its check."""
    return {name: convert(row.get(name)) for name, convert in columns.items()}


# --- text from the data -------------------------------------------------------------------------------


def untrusted(text: str) -> dict:
    """The only form in which text from the data leaves this module.

    Every character that does not print (control and format characters, line separators, unusual spaces)
    becomes U+FFFD, so text cannot hide, reorder itself or start a new line.
    """
    cut = "".join(c if c.isprintable() else "\ufffd" for c in text[:TEXT_MAX])
    return {"untrusted_data": cut, "truncated": len(text) > TEXT_MAX}


def _name(known: frozenset[str]) -> Callable[[object], str | dict | None]:
    """A name of the contract as it is, any other text wrapped."""
    def convert(value: object) -> str | dict | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise _unavailable()
        return value if value in known else untrusted(value)
    return convert


def _text(value: object) -> dict:
    if not isinstance(value, str):
        raise _unavailable()
    return untrusted(value)


def contract_columns(snapshot: object) -> frozenset[str]:
    """The trusted field names: the keys of `columns` that are plain identifiers and hold statistics."""
    columns = snapshot.get("columns") if isinstance(snapshot, dict) else None
    if not isinstance(columns, dict):
        return frozenset()
    return frozenset(name for name, stats in columns.items()
                     if isinstance(name, str) and IDENTIFIER.fullmatch(name) and isinstance(stats, dict))


# --- allow lists: every column a tool may return, with its type ---------------------------------------

_batch_id, _word, _day, _query_id = _match(BATCH_ID), _match(IDENTIFIER), _match(DAY), _match(QUERY_ID)
_status, _severity = _one_of(vocabulary.STATUSES), _one_of(vocabulary.SEVERITIES)
_event_type = _name(vocabulary.EVENT_TYPES)

BATCH = {
    "batch_id": _batch_id, "source": _word, "dt": _day, "row_count": _count, "bytes": _count, "status": _status,
    "landed_at": _time, "published_at": _or_none(_time), "occurred_min": _or_none(_time), "occurred_max": _or_none(_time),
    "rows_inserted": _or_none(_count), "rows_existing": _or_none(_count),
}
CHECK_NUMBERS = {
    "severity": _severity, "failing_rows": _count, "row_count": _count, "metric_name": _word,
    "metric_value": _or_none(_number), "limit_value": _or_none(_number),
}
NUMBERS = {"null_rate": _or_none(_number), "median": _or_none(_number), "spread": _or_none(_number)}
RECENT = {
    "batch_id": _batch_id, "dt": _day, "status": _status, "row_count": _or_none(_count), "landed_at": _time,
    "lag_seconds": _or_none(_count),
}


def _shown(failures: list[dict]) -> list[dict]:
    """The validator failures to list: the first of every rule, then the others in their order.

    A long list is cut, but no rule disappears: every failed block check keeps its name and its evidence ID.
    """
    first = {}
    for failure in failures:
        first.setdefault(_word(failure.get("rule")), id(failure))
    ranked = sorted(failures, key=lambda failure: id(failure) not in first.values())  # stable
    return ranked[:max(LISTED_MAX, len(first))]


class EvidenceService:
    """The five tools over one snapshot. A replay and a live function use the same object."""

    def __init__(self, snapshot: dict):
        self._snapshot = snapshot if isinstance(snapshot, dict) else {}
        self._tools: dict[str, Callable[[dict], dict]] = {
            "get_batch_summary": self._batch_summary,
            "get_check_results": self._check_results,
            "get_schema_diff": self._schema_diff,
            "get_column_stats": self._column_stats,
            "get_recent_batches": self._recent_batches,
        }

    def call(self, tool: str, arguments: dict) -> dict:
        """The result of one tool, or {"error", "retryable"} with lists of names. Never raises."""
        try:
            if not isinstance(tool, str) or tool not in self._tools:
                raise _Refused("unknown_tool", tools=list(self._tools))
            self._check_arguments(tool, arguments)
            return self._tools[tool](arguments)
        except _Refused as refused:
            return refused.body

    def _check_arguments(self, tool: str, arguments: object) -> None:
        wanted = ARGUMENTS[tool]
        good = isinstance(arguments, dict) and set(arguments) == set(wanted) and all(
            type(arguments[name]) is (int if spec["type"] == "integer" else str) for name, spec in wanted.items())
        if not good or ("days" in wanted and not 1 <= arguments["days"] <= DAYS_MAX):
            raise _Refused("invalid_arguments", arguments=list(wanted))
        batch = _pick(self._section("batch"), {"batch_id": _batch_id, "source": _word})
        if batch["source"] in vocabulary.ANSWER_SOURCES:
            raise _unavailable()
        if "batch_id" in wanted and arguments["batch_id"] != batch["batch_id"]:
            raise _Refused("unknown_batch")
        if "source" in wanted and arguments["source"] != batch["source"]:
            raise _Refused("unknown_source")

    def _section(self, name: str) -> dict:
        return _object(self._snapshot.get(name))

    @property
    def _fields(self) -> Callable:
        return _name(contract_columns(self._snapshot))

    # --- tools ----------------------------------------------------------------------------------------

    def _batch_summary(self, arguments: dict) -> dict:
        return {"evidence_id": f"ev:batch:{arguments['batch_id']}", **_pick(self._section("batch"), BATCH)}

    def _check_results(self, arguments: dict) -> dict:
        batch_id, validation = arguments["batch_id"], self._section("validation")
        failures = _objects(validation.get("failures"))
        if validation.get("ok") is not (not failures):
            raise _unavailable()  # the two halves contradict each other
        rows = _count(self._section("batch").get("row_count"))
        checks = [self._validator_failure(failure, rows, batch_id) for failure in _shown(failures)]
        for check in _objects(self._snapshot.get("checks")):
            name = _word(check.get("check_name"))
            if name in vocabulary.SOURCE_CHECKS:
                raise _unavailable()  # not a check of a batch, and its presence would name the fault
            checks.append({"evidence_id": f"ev:dq:{name}@{batch_id}", "check_name": name,
                           "event_type": _event_type(check.get("event_type")),
                           "column_name": self._fields(check.get("column_name")), **_pick(check, CHECK_NUMBERS)})
        return {"evidence_id": f"ev:dq:all@{batch_id}", "batch_id": batch_id, "validation_ok": validation["ok"],
                "checks": checks, "omitted_failures": len(failures) - len(_shown(failures))}

    def _validator_failure(self, failure: dict, rows: int, batch_id: str) -> dict:
        """A validator failure in the shape of a check. The validator has no metric and no limit."""
        name = f"validation.{_word(failure.get('rule'))}"
        return {"evidence_id": f"ev:dq:{name}@{batch_id}", "check_name": name,
                "event_type": _event_type(failure.get("event_type")), "column_name": self._fields(failure.get("field")),
                "severity": "block", "failing_rows": _failed(failure.get("count")), "row_count": rows,
                "metric_name": None, "metric_value": None, "limit_value": None,
                "detail": _or_none(_text)(failure.get("detail"))}

    def _schema_diff(self, arguments: dict) -> dict:
        diff, found = self._section("schema_diff"), _one_of(vocabulary.FOUND_TYPES)
        common = {"event_type": _event_type, "field": self._fields}
        lists = {
            "added": {**common, "type": found, "rows": _count},
            "missing": {**common, "rows": _count},
            "retyped": {**common, "expected": found, "found": found, "rows": _count},
        }
        rows = {name: _objects(diff.get(name)) for name in lists}
        return {"evidence_id": self._query(diff), "batch_id": arguments["batch_id"],
                **{name: [_pick(row, columns) for row in rows[name][:LISTED_MAX]] for name, columns in lists.items()},
                "omitted_fields": sum(max(0, len(listed) - LISTED_MAX) for listed in rows.values())}

    def _column_stats(self, arguments: dict) -> dict:
        columns, known = self._section("columns"), contract_columns(self._snapshot)
        if arguments["column"] not in known:
            raise _Refused("unknown_column", columns=sorted(known))
        column = columns[arguments["column"]]
        samples = column.get("samples")
        if not isinstance(samples, list):
            raise _unavailable()
        return {"evidence_id": self._query(column), "batch_id": arguments["batch_id"], "column": arguments["column"],
                "type": _one_of(vocabulary.COLUMN_TYPES)(column.get("type")), "count": _count(column.get("count")),
                **_pick(column, NUMBERS), "samples": [_text(sample) for sample in samples[:SAMPLES_MAX]],
                "history": _pick(_object(column.get("history")), {"batches": _count, **NUMBERS})}

    def _recent_batches(self, arguments: dict) -> dict:
        recent, as_of = self._section("recent"), _time(self._snapshot.get("as_of"))
        rows = [_pick(row, RECENT) for row in _objects(recent.get("batches"))]
        # The last landing counts whatever `days` is: a short window must not hide that nothing came since.
        last = max([_time(self._section("batch").get("landed_at")), *(row["landed_at"] for row in rows)], key=epoch)
        age = epoch(as_of) - epoch(last)
        if age < 0:
            raise _unavailable()  # a landing after the moment of the snapshot
        inside = [row for row in rows if epoch(row["landed_at"]) >= epoch(as_of) - arguments["days"] * DAY_SECONDS]
        inside.sort(key=lambda row: (epoch(row["landed_at"]), row["batch_id"]), reverse=True)
        return {"evidence_id": self._query(recent), "source": arguments["source"], "days": arguments["days"],
                "as_of": as_of, "last_landed_at": last, "age_seconds": age,
                "window_seconds": _count(recent.get("window_seconds")), "batches": inside[:BATCHES_MAX],
                "omitted_batches": max(0, len(inside) - BATCHES_MAX)}

    @staticmethod
    def _query(section: dict) -> str:
        return f"ev:athena:{_query_id(section.get('query_id'))}"


def evidence_ids(result: dict) -> list[str]:
    """Every evidence ID of a result, once, in order: the top one and those of the checks.

    Only the places where the tools write an ID are read, so an ID inside a sample is not one.
    """
    if not isinstance(result, dict):
        return []
    checks = result.get("checks")
    parts = [result, *(checks if isinstance(checks, list) else [])]
    found = [part.get("evidence_id") for part in parts if isinstance(part, dict)]
    return list(dict.fromkeys(value for value in found if isinstance(value, str)))
