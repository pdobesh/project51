"""A drill result file as the payload of one event ``data_drill_run`` (PLAN.md D21, Q10).

Pure: a dict in, a dict out. Brief 14 reads these events from ``rl_stg.stg_events`` (source
``data_drill_results``). The payload follows the rules of Brief 11's draft interface: every key present,
null for a missing value, lowercase names, no free text. So ``abort_reason``, the evidence folder and
the object key stay in the result file.

The envelope, the event ID and the sending are not here yet: they use Brief 11's collector library, which
does not exist. Agreed for the envelope: ``source_path`` starts with ``brief-12/results/data-drills/``, and
``synthetic`` is false, because a drill run is a real run (the marts leave out synthetic events).
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

EVENT_TYPE = "data_drill_run"
SOURCE = "data_drill_results"

# payload field -> field of the result file, taken as it is
_SAME = {
    "run": "run", "drill_class": "class", "variant": "variant", "seed": "seed",
    "drill_source": "source", "drill_batch_id": "batch_id", "row_count": "row_count",
    "final_status": "final_status", "caught_at_stage": "caught_at_stage",
    "expected_stage": "expected_stage", "stage_as_expected": "stage_as_expected",
    "rows_inserted": "rows_inserted", "rows_existing": "rows_existing", "bad_rows_published": "bad_rows_published",
    "label": "label", "label_source": "label_source", "expected_label": "expected_label",
    "label_correct": "label_correct", "culprit_correct": "culprit_correct",
    "insufficient_history": "insufficient_history", "within_limit": "within_limit",
    "rows_deleted": "rows_deleted",
}
_TIMES = {"landed_at": "t_landed", "detected_at": "t_detected", "finished_at": "t_final",
          "decided_at": "t_decision", "corrected_at": "t_corrected_published", "marts_corrected_at": "t_marts_corrected"}
_SECONDS = {"detection_seconds": "seconds_to_detection", "correction_seconds": "seconds_decision_to_correct_data",
            "mart_correction_seconds": "seconds_to_mart_correction"}


def _time(text: str | None) -> str | None:
    """UTC with exactly three decimals; more precise times are cut, not rounded."""
    if text is None:
        return None
    whole, _, fraction = text.removesuffix("Z").partition(".")
    return f"{whole}.{fraction[:3]:0<3}Z"


def _seconds(value: float | None) -> float | None:
    return None if value is None else round(float(value), 1)


def occurred_at(result: dict) -> str:
    """Start of the run. It is part of the file name, so every run has it, also one that sent nothing."""
    stamp = re.match(r"\d{8}T\d{6}Z(?=-)", result["run"]).group()
    return datetime.strptime(stamp, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def natural_key(result: dict) -> tuple[str, ...]:
    """The parts of the event ID after the event type and the repository."""
    return (result["run"],)


def payload(result: dict) -> dict:
    """``result`` has passed drills/data/result.schema.json. Fields of one class only are null for the others."""
    return {
        **{name: result.get(field) for name, field in _SAME.items()},
        **{name: _time(result.get(field)) for name, field in _TIMES.items()},
        **{name: _seconds(result.get(field)) for name, field in _SECONDS.items()},
        "detection_limit_seconds": int(result["limit_seconds"]),
        "failed_checks": sorted({c["name"] for c in result["checks"] if c["severity"] in ("block", "warn") and (c["failing_rows"] or c["name"] == "freshness")}),
    }
