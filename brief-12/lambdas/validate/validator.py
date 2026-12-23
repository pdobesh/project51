"""The rules a landed object must pass before any query runs (PLAN.md D7).

Pure functions over the lines of the object: no AWS, no clock. ``handler.py`` reads the object and the
limits, the tests pass lists of lines.

    contracts = load_contracts(Path("contracts"))
    validate(split_lines(chunks), batch, limits, contracts)
    -> {"ok": False, "failure_count": 120, "failures": [{"rule": "event_schema", "event_type": "...",
        "field": "...", "count": 120, "detail": "required", "samples": ["line 1", ...]}]}

Rules, with the names ``ops/diagnose_rules.py`` knows. The first two are its schema failures, the third
is a repeated event, every other one is "no rule fits":

* ``envelope_schema``: the envelope breaks its contract, ``occurred_at`` is no time in UTC, or no
  contract exists for the event type or its version;
* ``event_schema``: the payload breaks the contract of its event type and version. A null in a field that
  the check "completeness" covers does not count here;
* ``duplicate_event_id``: the ID is also on an earlier line;
* ``malformed_line``: the line is not one readable JSON object;
* ``content_hash_mismatch``: ``content_sha256`` is not the hash of the event;
* ``partition_mismatch``: source, batch or day differ from the object key;
* ``source_not_allowed``: the source is not listed, or the event type belongs to another one;
* ``size_limit``: too many bytes, too many rows, or no row at all.

One failure stands for all rows with the same (rule, event type, field), and ``count`` is the number of
those rows. The answer travels through the state of the state machine and into a table that an agent
reads later, so it holds line numbers and fixed words, never a value from the data. Two names do come
from the data, the event type and an unknown field, and only when they look like names.
"""

from __future__ import annotations

import json
import math
import re
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Any, Iterable, Iterator, NamedTuple

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError, ValidationError
from jsonschema.validators import extend

from ops.events import HASH_FIELD, content_sha256
from ops.render_check import PATTERNS

MAX_SAMPLES = 5
MAX_TEXT = 200      # characters of a sample and of a detail
MAX_FAILURES = 50   # as many as the ops_quarantine row keeps
MAX_GROUPS = 1000   # a line may invent a new field name; later ones are counted under their rule only

ENVELOPE_FILE = "envelope-v1.schema.json"
CONTRACT_FILE = re.compile(r"([a-z][a-z0-9_]*)-v([1-9][0-9]*)\.schema\.json")
FIELD_NAME = re.compile(r"[A-Za-z0-9_.-]{1,64}")

# The checks below read these. They must be required by the contract, or a missing one would switch a
# check off without a word.
FIELDS_READ = {"event_id", "event_type", "schema_version", "source", "occurred_at", "batch_id", HASH_FIELD, "synthetic", "payload"}


class ContractError(ValueError):
    """The contracts cannot be used. A fault of the deployment, not of the batch."""


class LineError(ValueError):
    """The line is not one JSON object. The message is a fixed text."""


class Contracts(NamedTuple):
    envelope: Any
    payloads: dict[tuple[str, int], Any]


# --- contracts --------------------------------------------------------------------------------

def _pattern(validator, pattern: str, instance: Any, schema: dict) -> Iterator[ValidationError]:
    """JSON Schema means the end of the text by ``$``; Python also accepts a newline behind it."""
    if validator.is_type(instance, "string"):
        if not re.search(pattern, instance) or (pattern.endswith("$") and instance.endswith("\n")):
            yield ValidationError("pattern")


ContractValidator = extend(Draft202012Validator, {"pattern": _pattern})


def load_contracts(folder: Path) -> Contracts:
    """``envelope-v1.schema.json`` and one ``<event_type>-v<version>.schema.json`` per payload."""
    envelope, payloads = None, {}
    for path in sorted(folder.glob("*.schema.json")):
        name = CONTRACT_FILE.fullmatch(path.name)
        if name is None:
            raise ContractError(f"{path.name}: the name is not <event_type>-v<version>.schema.json")
        try:
            schema = json.loads(path.read_text(encoding="utf-8"))
            ContractValidator.check_schema(schema)
        except (SchemaError, ValueError):
            raise ContractError(f"{path.name}: not a JSON Schema") from None
        if path.name == ENVELOPE_FILE:
            envelope = schema
        else:
            payloads[name[1], int(name[2])] = ContractValidator(schema)
    if envelope is None:
        raise ContractError(f"{ENVELOPE_FILE}: missing")
    if missing := FIELDS_READ - set(envelope.get("required", [])):
        raise ContractError(f"{ENVELOPE_FILE}: does not require {', '.join(sorted(missing))}")
    return Contracts(ContractValidator(envelope), payloads)


def _json_type(value: Any) -> str:
    kinds = {bool: "boolean", int: "integer", float: "number", str: "string", list: "array", dict: "object"}
    return kinds.get(type(value), "null")


def _reason(error: ValidationError) -> str:
    if error.validator == "type":
        wanted = error.validator_value
        return f"{_json_type(error.instance)} instead of {wanted if isinstance(wanted, str) else ' or '.join(wanted)}"
    return "null" if error.instance is None else str(error.validator)


def schema_errors(contract, instance: dict) -> Iterator[tuple[str | None, str]]:
    """(field, reason) per broken rule. The field of a nested object is a dotted path without list
    positions, so a list of a hundred bad items is one finding. None: the object as a whole, or an
    unknown field whose name is no name."""
    for error in contract.iter_errors(instance):
        path = [part for part in error.absolute_path if isinstance(part, str)]
        names, reason = [], _reason(error)
        if error.validator == "required":
            names, reason = [n for n in error.validator_value if n not in error.instance], "required"
        elif error.validator == "additionalProperties":
            known = error.schema.get("properties", {})
            names, reason = sorted(n for n in error.instance if n not in known), "additional"
        for name in names or [None]:
            parts = path if name is None or not FIELD_NAME.fullmatch(name) else [*path, name]
            yield ".".join(parts) or None, reason


# --- lines ------------------------------------------------------------------------------------

def split_lines(chunks: Iterable[bytes]) -> Iterator[bytes]:
    """The lines without their LF. A last line without LF counts, a CR stays in its line."""
    rest = b""
    for chunk in chunks:
        *lines, rest = (rest + chunk).split(b"\n")
        yield from lines
    if rest:
        yield rest


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict:
    out = dict(pairs)
    if len(out) != len(pairs):
        raise LineError("a key is there twice")
    return out


def _finite(text: str) -> float:
    number = float(text)
    if not math.isfinite(number):
        raise LineError("a number out of range")
    return number


def _no_constant(name: str) -> None:
    raise LineError("NaN or Infinity")


# The engines of the later steps read these cases in another way than Python, or not at all.
_DECODER = json.JSONDecoder(object_pairs_hook=_unique_keys, parse_float=_finite, parse_constant=_no_constant)


def parse_line(line: bytes) -> dict:
    if b"\r" in line:
        raise LineError("a CR; lines end with LF only")
    try:
        event = _DECODER.decode(line.decode("utf-8"))
    except LineError:
        raise
    except (ValueError, RecursionError):
        raise LineError("not readable as JSON") from None
    if not isinstance(event, dict):
        raise LineError("not a JSON object")
    return event


def moment(value: Any) -> datetime | None:
    """A time as the interface and the SQL renderer accept it: ISO 8601, UTC, with a Z."""
    if not isinstance(value, str) or not value.isascii() or not PATTERNS["timestamp"].fullmatch(value):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def survey(lines: Iterable[bytes], read_times: bool = True) -> dict[str, Any]:
    """What Register reports before anything is judged: the number of lines, and the oldest and newest
    ``occurred_at`` as written. Null when no line has a readable one, or when nobody may read them."""
    rows, oldest, newest = 0, None, None
    for rows, line in enumerate(lines, 1):
        try:
            text = parse_line(line).get("occurred_at") if read_times else None
        except LineError:
            continue
        if (when := moment(text)) is None:
            continue
        if oldest is None or when < oldest[0]:
            oldest = when, text
        if newest is None or when > newest[0]:
            newest = when, text
    return {"row_count": rows, "occurred_min": oldest and oldest[1], "occurred_max": newest and newest[1]}


# --- validation -------------------------------------------------------------------------------

class _Findings:
    """Findings by (rule, event type, field), one count per row."""

    def __init__(self) -> None:
        self.groups: dict[tuple, dict] = {}
        self.total = 0

    def add(self, rule: str, detail: str, field: str | None = None, event_type: str | None = None, line: int = 0) -> None:
        key = (rule, event_type, field)
        if key not in self.groups and len(self.groups) >= MAX_GROUPS:
            key = (rule, None, None)
        group = self.groups.setdefault(key, {"count": 0, "detail": detail, "samples": [], "line": None})
        if group["line"] == line:
            return  # this row is counted already
        group["line"] = line
        group["count"] += 1
        self.total += 1
        if line and len(group["samples"]) < MAX_SAMPLES:
            group["samples"].append(f"line {line}" if detail == group["detail"] else f"line {line}: {detail}"[:MAX_TEXT])

    def answer(self) -> dict[str, Any]:
        """The most frequent failures first: the diagnoser names the field that is there most often."""
        ranked = sorted(self.groups.items(), key=lambda g: (-g[1]["count"], *(part or "" for part in g[0])))
        return {"ok": not self.groups, "failure_count": self.total,
                "failures": [{"rule": rule, "event_type": event_type, "field": field, "count": group["count"],
                              "detail": group["detail"][:MAX_TEXT], "samples": group["samples"]}
                             for (rule, event_type, field), group in ranked[:MAX_FAILURES]]}


def _check_payload(event: dict, kind: str | None, counted: set[str], contracts: Contracts, add) -> None:
    """``counted``: the fields in which the check "completeness" counts the nulls. A null there is left to
    that check, which knows how many are too many (PLAN.md D9). Everywhere else the contract decides."""
    version = event.get("schema_version")
    contract = contracts.payloads.get((kind, version)) if type(version) is int else None
    if contract is None:
        known = any(name == kind for name, _ in contracts.payloads)
        add("envelope_schema", "no contract for it", "schema_version" if known else "event_type")
    elif isinstance(event.get("payload"), dict):
        for field, reason in schema_errors(contract, event["payload"]):
            if field not in counted or event["payload"].get(field, reason) is not None:
                add("event_schema", reason, field)
    else:
        add("envelope_schema", "not an object", "payload")


def _check_line(line: bytes, number: int, batch: dict, limits: dict, contracts: Contracts, seen: set[str], found: _Findings) -> None:
    try:
        event = parse_line(line)
        content_hash = content_sha256(event)
    except LineError as exc:
        return found.add("malformed_line", str(exc), line=number)
    except RecursionError:
        return found.add("malformed_line", "nested too deeply", line=number)

    kind = event.get("event_type")
    if not isinstance(kind, str) or not kind.isascii() or not PATTERNS["event_type"].fullmatch(kind):
        kind = None
    add = partial(found.add, event_type=kind, line=number)

    for field, reason in schema_errors(contracts.envelope, event):
        add("envelope_schema", reason, field)
    settings = (limits.get("event_types") or {}).get(kind) or {}
    _check_payload(event, kind, set(settings.get("required") or ()), contracts, add)

    when = moment(event.get("occurred_at"))
    if when is None:
        add("envelope_schema", "not a time in UTC", "occurred_at")
    elif when.date().isoformat() != batch["dt"]:
        add("partition_mismatch", "not on the day of the key", "occurred_at")
    # A missing field is a finding of the envelope contract already.
    for field in ("source", "batch_id"):
        if field in event and event[field] != batch[field]:
            add("partition_mismatch", "not the one of the key", field)
    if HASH_FIELD in event and event[HASH_FIELD] != content_hash:
        add("content_hash_mismatch", "not the hash of this event", HASH_FIELD)

    only = settings.get("only_source")
    if only is not None and batch["source"] != only:
        add("source_not_allowed", "this event type belongs to one other source", "source")
    if only is not None and event.get("synthetic") is not True:
        add("source_not_allowed", "this event type must be synthetic", "synthetic")

    event_id = event.get("event_id")
    if isinstance(event_id, str):
        if event_id in seen:
            found.add("duplicate_event_id", "also on an earlier line", "event_id", line=number)
        seen.add(event_id)


def validate(lines: Iterable[bytes], batch: dict, limits: dict, contracts: Contracts) -> dict[str, Any]:
    """``batch`` has source, dt and batch_id from the object key, and bytes. ``lines`` is not touched
    when the object is too large; otherwise it is read to its end."""
    found = _Findings()
    if batch["source"] not in limits["allowed_sources"]:
        found.add("source_not_allowed", "not in allowed_sources", "source")
    if batch["bytes"] > limits["max_object_bytes"]:
        found.add("size_limit", f"{batch['bytes']} bytes, the limit is {limits['max_object_bytes']}")
        return found.answer()
    rows, seen = 0, set()
    for rows, line in enumerate(lines, 1):
        if rows <= limits["max_rows"]:
            _check_line(line, rows, batch, limits, contracts, seen, found)
    if rows > limits["max_rows"]:
        found.add("size_limit", f"{rows} rows, the limit is {limits['max_rows']}")
    if rows == 0:
        found.add("size_limit", "no rows")
    return found.answer()
