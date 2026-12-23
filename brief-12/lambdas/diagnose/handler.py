"""Lambda rl-data-fn-diagnose: one label for a quarantined batch or for a freshness finding.

A thin wrapper around ``ops/diagnose_rules.py``. The state ``Diagnose`` of two state machines
calls it:

* ``rl-data-ingest`` sends ``{"batch", "stage", "validation", "summary"}``. ``summary`` is ``{}``
  when validation failed, because no check ran then; otherwise ``summary["failed_checks"]`` is a
  JSON array in a string, one object per check row with severity block or warn.
* ``rl-data-freshness`` sends ``{"freshness": {"source", "last_landed_at", "age_seconds",
  "window_seconds"}}``.

The answer has exactly the fields both ``ResultSelector``s read: ``label``, ``table``, ``column``,
``rule``.

Athena returns every value as a string, so numbers are converted here, strictly: ``diagnose()``
counts an unusable number as 0, and a failed check with 0 failing rows is no finding. An error
stops the execution; a silent 0 would record a wrong label. Error messages name the field and
never the value, because they end up in the log and in the execution history.

Standard library only. Python 3.12, in Lambda and in the tests.
"""

from __future__ import annotations

import json
import math
import re
from typing import Any

from ops.diagnose_rules import diagnose

RESULT_FIELDS = ("label", "table", "column", "rule")
STAGES = ("validate", "audit")
SEVERITIES = ("block", "warn", "pass", "info")

# What the diagnoser documents as evidence. The batch summary also carries keys and SQL literals.
BATCH_TEXTS = ("batch_id", "source", "dt", "status", "occurred_min", "occurred_max")
BATCH_COUNTS = ("row_count", "rows_inserted", "rows_existing")

NUMBER = re.compile(r"-?[0-9]+(?:\.[0-9]+)?(?:[eE][-+]?[0-9]+)?")
LOGGED_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


class EvidenceError(ValueError):
    """The evidence cannot be read. The message names the field, never its value."""


def _object(value: Any, where: str) -> dict:
    if not isinstance(value, dict):
        raise EvidenceError(f"{where}: not an object")
    return value


def _section(event: dict, name: str) -> dict:
    value = event.get(name)
    return {} if value is None else _object(value, name)


def _objects(value: Any, where: str) -> list[dict]:
    if not isinstance(value, list):
        raise EvidenceError(f"{where}: not a list")
    return [_object(item, f"{where}[{i}]") for i, item in enumerate(value)]


def _text(value: Any, where: str, *, required: bool = False) -> str | None:
    if value is None and not required:
        return None
    if not isinstance(value, str) or (required and not value):
        raise EvidenceError(f"{where}: not a {'non-empty ' if required else ''}string")
    return value


def _number(value: Any, where: str) -> int | float:
    if isinstance(value, str) and NUMBER.fullmatch(value):
        value = float(value)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise EvidenceError(f"{where}: not a finite number")
    return value


def _count(value: Any, where: str) -> int:
    number = _number(value, where)
    if number < 0 or number != int(number):
        raise EvidenceError(f"{where}: not a count")
    return int(number)


def _optional(convert, value: Any, where: str):
    return None if value is None else convert(value, where)


def _failed_checks(summary: dict) -> list[dict]:
    text = summary.get("failed_checks")
    if text is None:
        return []  # no check ran
    where = "summary.failed_checks"
    if not isinstance(text, str):
        raise EvidenceError(f"{where}: not a JSON array in a string")
    try:
        rows = json.loads(text)
    except json.JSONDecodeError:
        raise EvidenceError(f"{where}: not valid JSON") from None
    checks = []
    for i, row in enumerate(_objects(rows, where)):
        at = f"{where}[{i}]"
        if row.get("severity") not in SEVERITIES:
            raise EvidenceError(f"{at}.severity: not one of {', '.join(SEVERITIES)}")
        checks.append({
            "check_name": _text(row.get("check_name"), f"{at}.check_name", required=True),
            "event_type": _text(row.get("event_type"), f"{at}.event_type"),
            "column_name": _text(row.get("column_name"), f"{at}.column_name"),
            "severity": row["severity"],
            # Required: the rules decide on it.
            "failing_rows": _count(row.get("failing_rows"), f"{at}.failing_rows"),
            "row_count": _optional(_count, row.get("row_count"), f"{at}.row_count"),
            "metric_name": _text(row.get("metric_name"), f"{at}.metric_name"),
            "metric_value": _optional(_number, row.get("metric_value"), f"{at}.metric_value"),
            "limit_value": _optional(_number, row.get("limit_value"), f"{at}.limit_value"),
        })
    return checks


def _validation(raw: dict) -> dict:
    ok = raw.get("ok")
    if ok is not None and not isinstance(ok, bool):
        raise EvidenceError("validation.ok: not a boolean")
    where = "validation.failures"
    listed = _objects(raw.get("failures", []), where)
    failures = [{
        "rule": _text(f.get("rule"), f"{where}[{i}].rule", required=True),
        "event_type": _text(f.get("event_type"), f"{where}[{i}].event_type"),
        "field": _text(f.get("field"), f"{where}[{i}].field"),
        "count": _optional(_count, f.get("count"), f"{where}[{i}].count"),
        "detail": _text(f.get("detail"), f"{where}[{i}].detail"),
    } for i, f in enumerate(listed)]
    return {"ok": ok, "failures": failures}


def batch_evidence(event: dict) -> dict:
    if "stage" not in event:
        raise EvidenceError("stage: missing")
    raw, stage = _object(event["batch"], "batch"), event["stage"]
    batch: dict[str, Any] = {k: _text(raw.get(k), f"batch.{k}") for k in BATCH_TEXTS}
    batch.update({k: _optional(_count, raw.get(k), f"batch.{k}") for k in BATCH_COUNTS})
    if stage is not None:
        if stage not in STAGES:
            raise EvidenceError(f"stage: not one of {', '.join(STAGES)}")
        # The machine names a stage only on the way to quarantine, and the batch summary dates from
        # Register. Without the status, failures that match no rule would read as nothing_wrong.
        batch["status"] = "quarantined"
    return {
        "batch": batch,
        "validation": _validation(_section(event, "validation")),
        "checks": _failed_checks(_section(event, "summary")),
    }


def freshness_evidence(event: dict) -> dict:
    raw = _object(event["freshness"], "freshness")
    window = _number(raw.get("window_seconds"), "freshness.window_seconds")
    if window <= 0:
        raise EvidenceError("freshness.window_seconds: not positive")
    return {"freshness": {
        "source": _text(raw.get("source"), "freshness.source", required=True),
        "last_landed_at": _text(raw.get("last_landed_at"), "freshness.last_landed_at", required=True),
        "window_seconds": window,
        "age_seconds": _number(raw.get("age_seconds"), "freshness.age_seconds"),
    }}


def _log(evidence: dict, label: str) -> None:
    """Ids, counts and the label. Field names, samples and metric values stay out of the log."""
    def safe(value: Any) -> str | None:
        return value if isinstance(value, str) and LOGGED_ID.fullmatch(value) else None

    checks = evidence.get("checks", [])
    print(json.dumps({
        "batch_id": safe(evidence.get("batch", {}).get("batch_id")),
        "source": safe((evidence.get("freshness") or evidence.get("batch") or {}).get("source")),
        "validation_failures": len(evidence.get("validation", {}).get("failures", [])),
        "blocks": sum(c["severity"] == "block" for c in checks),
        "warns": sum(c["severity"] == "warn" for c in checks),
        "label": label,
    }))


def handler(event: Any, context: Any = None) -> dict:
    event = _object(event, "event")
    if ("freshness" in event) == ("batch" in event):
        raise EvidenceError("event: exactly one of batch and freshness is expected")
    evidence = freshness_evidence(event) if "freshness" in event else batch_evidence(event)
    result = diagnose(evidence)
    _log(evidence, result["label"])
    return {field: result[field] for field in RESULT_FIELDS}
