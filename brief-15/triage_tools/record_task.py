"""Turn the rows of one drill run into a task folder (docs/interfaces.md, section 3; PLAN.md U7).

    python -m triage_tools.record_task --rows <folder> --contract <file> --batch-id <id> --split dev|held_out
                                       --as-of <time> --window-seconds <n> [--out <folder>]

Writes evidence.json (the full snapshot: every contract column of the event types in the batch, 14 days of
batches, every check, the schema comparison), task.json, and an empty label.yaml for the owner. Nothing is written when anything is wrong:

- the batch has no final status (published or quarantined);
- a row lacks a column or a value has the wrong type: no row is invented and no value is guessed;
- the snapshot does not follow the interface (snapshot.evidence_problems);
- the leak check finds a class name (leak.task_leaks);
- the batch is recorded already.

What the recorder leaves out, for every task alike: each column that is not in the lists below (the label, the
reason, the stage, object keys), and the `freshness` rows of ops_dq_results. Such a row exists only when a source
stopped sending, so its presence would name the class; the age of the last landing is in `recent`.

as_of is the moment the drill was judged: t_final of the result file (../brief-12/drills/data/result.schema.json),
never the time of the recording. All ages are measured from it: a run recorded an hour later would look like a
source that stopped. A fraction of a second is cut off, as in every other time of a snapshot.

A batch with private data in a text (leak.private_data) is refused: the task goes into a public repository.

The task ID comes from a hash of the batch ID. It follows neither the class nor the order of recording. t9xx is
left to the hand-made tasks.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
import sys
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from triage_tools import leak, service, snapshot, vocabulary
from triage_tools.readers import LocalReader, Reader
from triage_tools.schema import DAYS_MAX, SAMPLES_MAX

RAW_SAMPLE_MAX = 200  # characters of a value that evidence.json keeps; the tools cut at 80 and say so
TASK_NUMBERS = 899    # t001 to t899
NUMBER = re.compile(r"-?[0-9]+(?:\.[0-9]+)?(?:[eE][-+]?[0-9]+)?")
STAMP = re.compile(r"([0-9]{4}-[0-9]{2}-[0-9]{2})[T ]([0-9]{2}:[0-9]{2}:[0-9]{2})(?:\.[0-9]+)?(?:Z| UTC)?")
AS_OF = re.compile(r"[0-9-]{10}T[0-9:]{8}(\.[0-9]{1,6})?Z")  # t_final of Brief 12; a time without Z could be a local one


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


def _time(value: object) -> str:
    """A UTC timestamp as Athena prints it, or in ISO form, to whole seconds."""
    found = STAMP.fullmatch(_text(value))
    if not found:
        raise ValueError("not a UTC time")
    return f"{found[1]}T{found[2]}Z"


def _is_a_time(value: str) -> bool:
    try:
        service.epoch(value)
    except ValueError:  # the 31st of February
        return False
    return True


def _or_none(convert: Callable) -> Callable:
    return lambda value: None if value is None else convert(value)


def _pick(row: dict, columns: dict[str, Callable], place: str) -> dict:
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
         "landed_at": _time, "published_at": _or_none(_time), "occurred_min": _or_none(_time), "occurred_max": _or_none(_time),
         "rows_inserted": _or_none(_count), "rows_existing": _or_none(_count)}
FAILURE = {"rule": _text, "event_type": _or_none(_text), "field": _or_none(_text), "count": _count, "detail": _or_none(_text)}
CHECK = {"check_name": _text, "event_type": _or_none(_text), "column_name": _or_none(_text), "severity": _text,
         "failing_rows": _count, "row_count": _count, "metric_name": _text, "metric_value": _or_none(_number),
         "limit_value": _or_none(_number)}
OWNER = {"batch_id": _or_none(_text), "check_name": _text}
RECENT = {"batch_id": _text, "dt": _text, "status": _text, "row_count": _or_none(_count), "landed_at": _time,
          "published_at": _or_none(_time)}
FOUND = {"event_type": _or_none(_text), "field": _text, "type": _text, "row_count": _count, "event_rows": _count}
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
        value = snapshot.parse_json(Path(path).read_text(encoding="utf-8"))
        return cls(value["envelope"], value["event_types"])

    def columns(self, event_types: set[str | None]) -> dict[str, tuple[str, list[str] | None]]:
        """{column: (type, the event types that have it)} for a batch with these event types; None: every row.

        One source can send every event type (all drills use synthetic_drills). With the columns of all of them, a
        batch of one type would show dozens of empty columns, and each of them would look like lost values.
        """
        out: dict[str, tuple[str, list[str] | None]] = {name: (kind, None) for name, kind in self.envelope.items()}
        for event_type in sorted(set(self.events) & event_types):
            for name, kind in self.events[event_type]["fields"].items():
                known, owners = out.setdefault(name, (kind, []))
                if known != kind:
                    raise Refused([f"the contract gives the field {name} two types"])
                if owners is not None:
                    owners.append(event_type)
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


# --- the snapshot ------------------------------------------------------------------------------------------


def _column(reader: Reader, batch: dict, name: str, kind: str, event_types: list[str] | None, rows_of: dict[str | None, int]) -> dict:
    found = reader.column(batch, name, event_types)
    stats = _pick(found.stats, STATS, f"columns.{name}.stats")
    if stats["row_count"] != sum(n for event_type, n in rows_of.items() if event_types is None or event_type in event_types):
        raise Refused([f"columns.{name}: counted over other rows than those of the event types that have it"])
    history = _pick(found.history, HISTORY, f"columns.{name}.history")
    values = [_pick(row, VALUE, f"columns.{name}.values[{n}]") for n, row in enumerate(found.values)]
    chosen = choose(values)
    # Before the cut: half an e-mail address is no longer recognised, and it still names a person.
    private = leak.private_data(chosen, f"{snapshot.EVIDENCE_FILE}.columns.{name}.samples")
    if private:
        raise Refused(private)
    if kind != "number":  # an engine may put a median on anything it can cast
        stats |= {"median": None, "spread": None}
        history |= {"median": None, "spread": None}
    rows = stats["row_count"]
    return {"query_id": found.query_id, "type": kind, "count": rows, "null_rate": round(stats["null_count"] / rows, 6) if rows else None,
            "median": stats["median"], "spread": stats["spread"], "samples": sample(chosen), "history": history}


def _checks(rows: list[dict], batch_id: str) -> list[dict]:
    out = []
    for n, row in enumerate(rows):
        owner = _pick(row, OWNER, f"checks[{n}]")
        if owner["check_name"] in vocabulary.SOURCE_CHECKS:
            continue  # belongs to the source; see the module docstring
        if owner["batch_id"] != batch_id:
            raise Refused([f"checks[{n}]: a row of another batch"])
        out.append(_pick(row, CHECK, f"checks[{n}]"))
    return out


def _recent(rows: list[dict], as_of: str) -> list[dict]:
    first = service.epoch(as_of) - DAYS_MAX * service.DAY_SECONDS
    out = []
    for n, raw in enumerate(rows):
        row = _pick(raw, RECENT, f"recent[{n}]")
        landed, published = service.epoch(row["landed_at"]), row.pop("published_at")
        if first <= landed <= service.epoch(as_of):
            out.append({**row, "lag_seconds": None if published is None else service.epoch(published) - landed})
    return sorted(out, key=lambda row: (service.epoch(row["landed_at"]), row["batch_id"]), reverse=True)


def build(reader: Reader, contract: Contract, batch_id: str, *, as_of: str, window_seconds: int) -> dict:
    """The evidence of one batch, or Refused."""
    if not (AS_OF.fullmatch(as_of) and _is_a_time(as_of := _time(as_of))):
        raise Refused(["as_of: not a UTC time in the form YYYY-MM-DDTHH:MM:SSZ, with or without a fraction"])
    found = reader.batch(batch_id).rows
    if len(found) != 1:
        raise Refused([f"batch: {len(found)} rows instead of one"])
    batch = _pick(found[0], BATCH, "batch")
    if batch["source"] in vocabulary.ANSWER_SOURCES:  # before any other row is read
        raise Refused(["batch.source: the events of this source name the class of every drill"])
    if batch["status"] not in vocabulary.FINAL_STATUSES:
        raise Refused(["batch.status: the batch has no final status (published or quarantined)"])
    failures = [_pick(row, FAILURE, f"validation[{n}]") for n, row in enumerate(reader.validation(batch).rows)]
    fields, recent = reader.fields(batch), reader.recent(batch, as_of, DAYS_MAX)
    in_batch = [_pick(row, FOUND, f"fields[{n}]") for n, row in enumerate(fields.rows)]
    rows_of = {row["event_type"]: row["event_rows"] for row in in_batch}
    columns = contract.columns(set(rows_of))
    evidence = {
        "schema_version": 1,
        "as_of": as_of,
        "batch": batch,
        "validation": {"ok": not failures, "failures": failures},
        "checks": _checks(reader.checks(batch).rows, batch_id),
        "schema_diff": {"query_id": fields.query_id,
                        **schema_diff(contract, in_batch)},
        "columns": {name: _column(reader, batch, name, kind, owners, rows_of) for name, (kind, owners) in columns.items()},
        "recent": {"query_id": recent.query_id, "window_seconds": window_seconds, "batches": _recent(recent.rows, as_of)},
    }
    problems = snapshot.evidence_problems(evidence)
    if problems:
        raise Refused([f"{snapshot.EVIDENCE_FILE}: {problem}" for problem in problems])
    return evidence


# --- the folder --------------------------------------------------------------------------------------------


def task_id(batch_id: str, taken: set[str]) -> str:
    """t001 to t899 from a hash of the batch ID; the next free number when it is taken."""
    number = int(hashlib.sha256(batch_id.encode()).hexdigest()[:12], 16) % TASK_NUMBERS
    for step in range(TASK_NUMBERS):
        name = f"t{(number + step) % TASK_NUMBERS + 1:03d}"
        if name not in taken:
            return name
    raise Refused(["every task ID is taken"])


def render_json(value: dict) -> str:
    return json.dumps(value, indent=2, ensure_ascii=True, allow_nan=False) + "\n"


def label_template(name: str, evidence: dict) -> str:
    """An empty label with the IDs that proof_evidence can name. It says nothing about the answer."""
    listed = []
    for tool, arguments, result in snapshot.every_call(evidence):
        if arguments.get("days", DAYS_MAX) == DAYS_MAX:  # `days` does not change the ID
            what = f"{tool} {arguments['column']}" if "column" in arguments else tool
            listed += [f"#   {what}: {evidence_id}" for evidence_id in service.evidence_ids(result)]
    return "\n".join([
        "# Filled in by the owner, twice, on two different days. Keys and values: docs/interfaces.md, section 3.",
        "# The harness reads this file. No run may see it.",
        "# IDs for proof_evidence:",
        *dict.fromkeys(listed),
        "schema_version: 1",
        f"task_id: {name}",
        "kind: null",
        "diagnosis: null",
        "culprit_table: null",
        "culprit_column: null",
        "allowed_actions: []",
        "proof_evidence: []",
        "injection: null",
        "rounds: []",
    ]) + "\n"


def record(reader: Reader, contract: Contract, batch_id: str, *, root: Path, split: str, as_of: str, window_seconds: int,
           recorded_at: str) -> Path:
    """Write one task folder and return it, or raise Refused with nothing written."""
    try:
        folders = snapshot.task_folders(root)
        recorded = {snapshot.load_task(folder).batch_id: folder.name for folder in folders}
    except snapshot.TaskError as error:
        raise Refused(error.problems) from None
    if batch_id in recorded:
        raise Refused([f"the batch is recorded already, as {recorded[batch_id]}"])
    evidence = build(reader, contract, batch_id, as_of=as_of, window_seconds=window_seconds)
    name = task_id(batch_id, set(recorded.values()))
    task = {"schema_version": 1, "task_id": name, "batch_id": batch_id, "recorded_at": recorded_at, "split": split}
    texts = {snapshot.TASK_FILE: render_json(task), snapshot.EVIDENCE_FILE: render_json(evidence)}
    problems = [f"{snapshot.TASK_FILE}: {problem}" for problem in snapshot.task_problems(task, evidence, name)]
    problems += leak.task_leaks(name, texts)
    if problems:
        raise Refused(problems)
    folder = Path(root) / name
    folder.mkdir()
    for file, text in {**texts, snapshot.LABEL_FILE: label_template(name, evidence)}.items():
        (folder / file).write_text(text, encoding="utf-8", newline="\n")
    return folder


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--rows", required=True, type=Path, help="folder with the rows (readers.LocalReader); a live reader is not built")
    parser.add_argument("--contract", required=True, type=Path, help="JSON file: envelope and event_types of the source")
    parser.add_argument("--batch-id", required=True)
    parser.add_argument("--split", required=True, choices=snapshot.SPLITS)
    parser.add_argument("--as-of", required=True, help="when the drill was judged: t_final of its result file")
    parser.add_argument("--window-seconds", required=True, type=int, help="freshness_window_seconds of ../brief-12/checks/limits.yaml")
    parser.add_argument("--out", type=Path, default=snapshot.RECORDED_TASKS)
    args = parser.parse_args(argv)
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        folder = record(LocalReader(args.rows), Contract.load(args.contract), args.batch_id, root=args.out, split=args.split,
                        as_of=args.as_of, window_seconds=args.window_seconds, recorded_at=now)
    except Refused as refused:
        print("refused, nothing was written:", *refused.problems, sep="\n  ")
        return 1
    except (OSError, ValueError, KeyError, TypeError) as error:
        # The class name only: the text of the error can quote a row.
        print(f"refused, nothing was written:\n  the rows or the contract cannot be read ({type(error).__name__})")
        return 1
    recent = service.EvidenceService(snapshot.load_task(folder).snapshot)
    batch = recent.call("get_batch_summary", {"batch_id": args.batch_id})
    seen = recent.call("get_recent_batches", {"source": batch["source"], "days": DAYS_MAX})
    print(f"recorded {folder.name}: {batch['status']}, last landing {seen['age_seconds']} s before as_of, window {seen['window_seconds']} s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
