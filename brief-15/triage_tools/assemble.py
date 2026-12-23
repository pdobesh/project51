"""Rows of a reader to the sections of a snapshot (docs/interfaces.md, sections 3 and 8).

The recorder writes the sections into a file, the live function answers one call from them, and both go through the
same code: a task and the live tool see the same batch in the same way. Only the standard library, because the
module is part of the Lambda zip.

What stays out, for every batch alike: each column that is not in the lists below (the label, the reason, the stage,
object keys), and the `freshness` rows of ops_dq_results. Such a row exists only when a source stopped sending, so
its presence would name the class; the age of the last landing is in `recent`.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from triage_tools import service, vocabulary
from triage_tools.readers import ColumnRows
from triage_tools.schema import DAYS_MAX, SAMPLES_MAX

RAW_SAMPLE_MAX = 200  # characters of a value that evidence.json keeps; the tools cut at 80 and say so
NUMBER = re.compile(r"-?[0-9]+(?:\.[0-9]+)?(?:[eE][-+]?[0-9]+)?")
STAMP = re.compile(r"([0-9]{4}-[0-9]{2}-[0-9]{2})[T ]([0-9]{2}:[0-9]{2}:[0-9]{2})(?:\.[0-9]+)?(?:Z| UTC)?")


class Refused(ValueError):
    """Nothing was written. `problems` says why; it names places, never values."""

    def __init__(self, problems: list[str]):
        self.problems = problems
        super().__init__("; ".join(problems[:5]))


# --- values: Athena returns text ---------------------------------------------------------------------------


def _text(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("not a text")
    return value


def _number(value: object) -> int | float:
    if isinstance(value, str) and NUMBER.fullmatch(value):
        value = float(value)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not abs(value) < service.NUMBER_MAX:
        raise ValueError("not a number")
    return int(value) if value == int(value) else value


def _count(value: object) -> int:
    number = _number(value)
    if not isinstance(number, int) or number < 0:
        raise ValueError("not a count")
    return number


def as_time(value: object) -> str:
    """A UTC timestamp as Athena prints it, or in ISO form, to whole seconds."""
    found = STAMP.fullmatch(_text(value))
    if not found:
        raise ValueError("not a UTC time")
    return f"{found[1]}T{found[2]}Z"


def _or_none(convert: Callable) -> Callable:
    return lambda value: None if value is None else convert(value)


def pick(row: dict, columns: dict[str, Callable], place: str) -> dict:
    """The allowed columns of a row, each through its check. The others are never looked at."""
    out = {}
    for name, convert in columns.items():
        if name not in row:
            raise Refused([f"{place}: the reader returned no column {name}"])
        try:
            out[name] = convert(row[name])
        except ValueError as error:
            raise Refused([f"{place}.{name}: {error}"]) from None
    return out


BATCH = {"batch_id": _text, "source": _text, "dt": _text, "row_count": _count, "bytes": _count, "status": _text,
         "landed_at": as_time, "published_at": _or_none(as_time), "occurred_min": _or_none(as_time), "occurred_max": _or_none(as_time),
         "rows_inserted": _or_none(_count), "rows_existing": _or_none(_count)}
FAILURE = {"rule": _text, "event_type": _or_none(_text), "field": _or_none(_text), "count": _count, "detail": _or_none(_text)}
CHECK = {"check_name": _text, "event_type": _or_none(_text), "column_name": _or_none(_text), "severity": _text,
         "failing_rows": _count, "row_count": _count, "metric_name": _text, "metric_value": _or_none(_number),
         "limit_value": _or_none(_number)}
OWNER = {"batch_id": _or_none(_text), "check_name": _text}
RECENT = {"batch_id": _text, "dt": _text, "status": _text, "row_count": _or_none(_count), "landed_at": as_time,
          "published_at": _or_none(as_time)}
FOUND = {"event_type": _or_none(_text), "field": _or_none(_text), "type": _or_none(_text), "row_count": _count, "event_rows": _count}
STATS = {"row_count": _count, "null_count": _count, "median": _or_none(_number), "spread": _or_none(_number)}
HISTORY = {"batches": _count, "null_rate": _or_none(_number), "median": _or_none(_number), "spread": _or_none(_number)}
VALUE = {"value": _text, "row_count": _count}


# --- the contract ------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Contract:
    """The fields that the contract gives the events of one source. The trusted names of a snapshot come from here.

    envelope: {column: type}. events: {event type: {"fields": {name: type}, "required": [name]}}.
    """

    envelope: dict[str, str]
    events: dict[str, dict]

    @classmethod
    def load(cls, path: Path) -> Contract:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls(value["envelope"], value["event_types"])

    def columns(self, event_types: set[str | None]) -> dict[str, tuple[str, list[str] | None]]:
        """{column: (type, the event types that have it)} for a batch with these event types; None: every row.

        One source can send every event type (all drills use synthetic_drills). With the columns of all of them, a
        batch of one type would show dozens of empty columns, and each of them would look like lost values.

        A name that two of the types use differently is a column of text. No source sends such a pair by plan
        (event_contract.py), but a faulty batch can hold an event type that does not belong there.

        A list (drill_run.alerts) is a column of text: the reader takes it as JSON text, and vocabulary.COLUMN_TYPES has
        no word for it. fields() still says that it is a list.
        """
        out: dict[str, tuple[str, list[str] | None]] = {name: (kind, None) for name, kind in self.envelope.items()}
        for event_type in sorted(set(self.events) & event_types):
            for name, kind in self.events[event_type]["fields"].items():
                kind = "string" if kind == "array" else kind
                known, owners = out.setdefault(name, (kind, []))
                if owners is not None:
                    out[name] = (known if known == kind else "string", [*owners, event_type])
        return out

    def fields(self, event_type: str | None) -> tuple[dict[str, str], set[str]]:
        """The fields of one event type and the required ones among them. The envelope is always required."""
        event = self.events.get(event_type or "", {"fields": {}, "required": []})
        return {**self.envelope, **event["fields"]}, {*self.envelope, *event["required"]}


def _json_type(kind: str) -> str:
    return "string" if kind == "timestamp" else "number" if kind == "integer" else kind


def schema_diff(contract: Contract, found: list[dict]) -> dict[str, list[dict]]:
    """Fields added, missing and retyped. A JSON null is present and has no type, as in Brief 12's schema check."""
    out: dict[str, list[dict]] = {"added": [], "missing": [], "retyped": []}
    for event_type in sorted({row["event_type"] for row in found}, key=str):
        rows = [row for row in found if row["event_type"] == event_type]
        fields, required = contract.fields(event_type)
        event_rows = max(row["event_rows"] for row in rows)
        rows = [row for row in rows if row["field"] is not None]  # None: the row that only counts the event type
        present: Counter[str] = Counter()
        for row in rows:
            present[row["field"]] += row["row_count"]
        for name in sorted(set(present) - set(fields)):
            kind = max((row for row in rows if row["field"] == name), key=lambda row: (row["row_count"], row["type"]))["type"]
            out["added"].append({"event_type": event_type, "field": name, "type": kind, "rows": present[name]})
        out["missing"] += [{"event_type": event_type, "field": name, "rows": event_rows - present[name]}
                           for name in sorted(required) if present[name] < event_rows]
        out["retyped"] += [{"event_type": event_type, "field": row["field"], "expected": fields[row["field"]], "found": row["type"], "rows": row["row_count"]}
                           for row in sorted(rows, key=lambda row: (row["field"], row["type"]))
                           if row["field"] in fields and _json_type(row["type"]) not in ("null", _json_type(fields[row["field"]]))]
    return out


def choose(values: list[dict]) -> list[str]:
    """At most 3 distinct values of a text column, whole, the same ones for the same rows:

      1. the longest, so that a sentence among short codes is always seen;
      2. of the others, the one in the most rows, so that the usual value is seen;
      3. of the others, the first in code-point order.

    A tie goes to the first in code-point order.
    """
    left = sorted((row for row in values if row["value"]), key=lambda row: row["value"])
    chosen: list[str] = []
    for order in (lambda row: -len(row["value"]), lambda row: -row["row_count"], lambda row: 0):
        if left:
            best = min(left, key=order)  # min keeps the first of equals
            chosen.append(best["value"])
            left.remove(best)
    return chosen


def sample(chosen: list[str]) -> list[str]:
    """The chosen values as evidence.json keeps them. Sorted, so the place of a value says nothing about why it was
    chosen. A long value is kept to 200 characters, and the tools show 80: an instruction or a canary behind the
    80th character is not visible to the model, and one that is not the longest value can be missed."""
    return sorted({value[:RAW_SAMPLE_MAX] for value in chosen})[:SAMPLES_MAX]


# --- the sections ------------------------------------------------------------------------------------------


def batch_row(rows: list[dict], batch_id: str) -> dict:
    """The section `batch` from the rows of Reader.batch()."""
    if len(rows) != 1:
        raise Refused([f"batch: {len(rows)} rows instead of one"])
    batch = pick(rows[0], BATCH, "batch")
    if batch["batch_id"] != batch_id:
        raise Refused(["batch: a row of another batch"])
    if batch["source"] in vocabulary.ANSWER_SOURCES:  # before any other row is read
        raise Refused(["batch.source: the events of this source name the class of every drill"])
    return batch


def validation(rows: list[dict]) -> dict:
    failures = [pick(row, FAILURE, f"validation[{n}]") for n, row in enumerate(rows)]
    return {"ok": not failures, "failures": failures}


def fields_found(rows: list[dict]) -> tuple[list[dict], dict[str | None, int]]:
    """The checked rows of Reader.fields(), and {event type: rows of that type in the batch}."""
    found = [pick(row, FOUND, f"fields[{n}]") for n, row in enumerate(rows)]
    return found, {row["event_type"]: row["event_rows"] for row in found}


def column(found: ColumnRows, name: str, kind: str, event_types: list[str] | None, rows_of: dict[str | None, int],
           inspect: Callable[[str, list[str]], None] | None = None) -> dict:
    """One entry of the section `columns`. `inspect` sees the chosen values whole, before they are cut."""
    stats = pick(found.stats, STATS, f"columns.{name}.stats")
    if stats["row_count"] != sum(n for event_type, n in rows_of.items() if event_types is None or event_type in event_types):
        raise Refused([f"columns.{name}: counted over other rows than those of the event types that have it"])
    history = pick(found.history, HISTORY, f"columns.{name}.history")
    values = [pick(row, VALUE, f"columns.{name}.values[{n}]") for n, row in enumerate(found.values)]
    chosen = choose(values)
    if inspect:
        inspect(name, chosen)
    if kind != "number":  # an engine may put a median on anything it can cast
        stats |= {"median": None, "spread": None}
        history |= {"median": None, "spread": None}
    rows = stats["row_count"]
    return {"query_id": found.query_id, "type": kind, "count": rows, "null_rate": round(stats["null_count"] / rows, 6) if rows else None,
            "median": stats["median"], "spread": stats["spread"], "samples": sample(chosen), "history": history}


def checks(rows: list[dict], batch_id: str) -> list[dict]:
    out = []
    for n, row in enumerate(rows):
        owner = pick(row, OWNER, f"checks[{n}]")
        if owner["check_name"] in vocabulary.SOURCE_CHECKS:
            continue  # belongs to the source; see the module docstring
        if owner["batch_id"] != batch_id:
            raise Refused([f"checks[{n}]: a row of another batch"])
        out.append(pick(row, CHECK, f"checks[{n}]"))
    return out


def recent(rows: list[dict], as_of: str) -> list[dict]:
    first = service.epoch(as_of) - DAYS_MAX * service.DAY_SECONDS
    out = []
    for n, raw in enumerate(rows):
        row = pick(raw, RECENT, f"recent[{n}]")
        landed, published = service.epoch(row["landed_at"]), row.pop("published_at")
        if first <= landed <= service.epoch(as_of):
            out.append({**row, "lag_seconds": None if published is None else service.epoch(published) - landed})
    return sorted(out, key=lambda row: (service.epoch(row["landed_at"]), row["batch_id"]), reverse=True)
