"""Rule diagnoser: from the failed checks and their numbers to one label, a table and a column.

Labels (the brief): ``schema_drift``, ``duplicate_batch``, ``late_data``, ``null_explosion``,
``unit_change``, ``upstream_outage``, ``nothing_wrong``. One more, ``unknown``, is returned for a
quarantined batch whose failures match no rule; it is not a drill class, and Brief 15's proposal
schema has the same value. Brief 15 measures an agent against this function, so it is pure: no
AWS, no clock, no randomness, deterministic tie-breaks.

Input (``evidence``), every key optional::

    {
      "batch": {"batch_id", "source", "dt", "row_count", "status",            # final status
                "rows_inserted", "rows_existing", "occurred_min", "occurred_max"},
      "validation": {"ok": bool,
                     "failures": [{"rule": "envelope_schema|event_schema|duplicate_event_id|"
                                           "source_not_allowed|size_limit|partition_mismatch|"
                                           "malformed_line|content_hash_mismatch",
                                   "event_type", "field", "count", "detail"}]},
      "checks": [{"check_name", "event_type", "column_name", "severity": "block|warn|pass|info",
                  "failing_rows", "row_count", "metric_name", "metric_value", "limit_value"}],
      "freshness": {"source", "last_landed_at", "window_seconds", "age_seconds"}
    }

Output::

    {"label", "table", "column", "rule", "evidence": [evidence ids]}

Rule order matters and is documented in ``RULES``: the first rule that fires wins. A renamed field
fails the schema check *and* the completeness check; schema comes first because it is the cause.
"""

from __future__ import annotations

from collections import Counter
from typing import Any, Callable

LABELS = ("schema_drift", "duplicate_batch", "late_data", "null_explosion", "unit_change",
          "upstream_outage", "nothing_wrong", "unknown")

DEFAULT_TABLES = {
    "raw": "rl_raw.events",
    "stg": "rl_stg.stg_events",
    "batches": "rl_ops.ops_batches",
}

SCHEMA_VALIDATION_RULES = {"envelope_schema", "event_schema"}
CHECK_PRECEDENCE = ("schema", "completeness", "uniqueness", "distribution", "timeliness")

Diagnosis = dict[str, Any]


def _num(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _batch_id(evidence: dict) -> str:
    return str((evidence.get("batch") or {}).get("batch_id") or "?")


def _ev_check(check: dict, evidence: dict) -> str:
    return f"ev:dq:{check.get('check_name')}@{_batch_id(evidence)}"


def _ev_batch(evidence: dict) -> str:
    return f"ev:batch:{_batch_id(evidence)}"


def _blocks(evidence: dict) -> list[dict]:
    out = []
    for check in evidence.get("checks") or []:
        if check.get("severity") == "block" and _num(check.get("failing_rows")) > 0:
            out.append(check)
    # deterministic order: precedence, then column name
    rank = {name: i for i, name in enumerate(CHECK_PRECEDENCE)}
    out.sort(key=lambda c: (rank.get(c.get("check_name"), len(rank)), str(c.get("column_name") or "")))
    return out


def _warns(evidence: dict) -> list[dict]:
    out = [c for c in (evidence.get("checks") or [])
           if c.get("severity") == "warn" and _num(c.get("failing_rows")) > 0]
    out.sort(key=lambda c: (str(c.get("check_name")), str(c.get("column_name") or "")))
    return out


def _dominant_field(failures: list[dict]) -> str | None:
    """The field named most often. On a tie an unknown field comes last: a renamed field is reported
    twice, as missing and as unknown, and the table knows the old name. Then alphabetical order."""
    counts: Counter[str] = Counter()
    unknown = set()
    for f in failures:
        field = f.get("field")
        if field:
            counts[str(field)] += int(_num(f.get("count"), 1)) or 1
            if f.get("detail") == "additional":
                unknown.add(str(field))
    if not counts:
        return None
    best = max(counts.values())
    return min((k for k, v in counts.items() if v == best), key=lambda k: (k in unknown, k))


def _first_block(evidence: dict, name: str) -> dict | None:
    for check in _blocks(evidence):
        if check.get("check_name") == name:
            return check
    return None


# --- rules -------------------------------------------------------------------------------------
# Each rule returns a Diagnosis or None. ``tables`` maps raw/stg/batches to deployed names.

def rule_upstream_outage(evidence: dict, tables: dict) -> Diagnosis | None:
    fresh = evidence.get("freshness")
    if not fresh:
        return None
    if _num(fresh.get("age_seconds")) > _num(fresh.get("window_seconds")) > 0:
        return {"label": "upstream_outage", "table": tables["batches"], "column": "landed_at",
                "rule": "freshness_window_exceeded",
                "evidence": [f"ev:freshness:{fresh.get('source')}"]}
    return None


def rule_schema_validation(evidence: dict, tables: dict) -> Diagnosis | None:
    failures = [f for f in (evidence.get("validation") or {}).get("failures") or []
                if f.get("rule") in SCHEMA_VALIDATION_RULES]
    if not failures:
        return None
    return {"label": "schema_drift", "table": tables["raw"], "column": _dominant_field(failures),
            "rule": "validation_schema_failure", "evidence": [_ev_batch(evidence)]}


def rule_duplicate_in_batch(evidence: dict, tables: dict) -> Diagnosis | None:
    failures = [f for f in (evidence.get("validation") or {}).get("failures") or []
                if f.get("rule") == "duplicate_event_id"]
    if not failures:
        return None
    return {"label": "duplicate_batch", "table": tables["raw"], "column": "event_id",
            "rule": "validation_duplicate_event_id", "evidence": [_ev_batch(evidence)]}


def rule_schema_check(evidence: dict, tables: dict) -> Diagnosis | None:
    check = _first_block(evidence, "schema")
    if not check:
        return None
    return {"label": "schema_drift", "table": tables["raw"], "column": check.get("column_name"),
            "rule": "schema_check_block", "evidence": [_ev_check(check, evidence)]}


def rule_completeness(evidence: dict, tables: dict) -> Diagnosis | None:
    check = _first_block(evidence, "completeness")
    if not check:
        return None
    return {"label": "null_explosion", "table": tables["raw"], "column": check.get("column_name"),
            "rule": "completeness_block", "evidence": [_ev_check(check, evidence)]}


def rule_uniqueness(evidence: dict, tables: dict) -> Diagnosis | None:
    check = _first_block(evidence, "uniqueness")
    if not check:
        return None
    return {"label": "duplicate_batch", "table": tables["stg"], "column": "event_id",
            "rule": "uniqueness_conflict_block", "evidence": [_ev_check(check, evidence)]}


def rule_distribution(evidence: dict, tables: dict) -> Diagnosis | None:
    check = _first_block(evidence, "distribution")
    if not check:
        return None
    return {"label": "unit_change", "table": tables["raw"], "column": check.get("column_name"),
            "rule": "distribution_block", "evidence": [_ev_check(check, evidence)]}


def rule_timeliness_block(evidence: dict, tables: dict) -> Diagnosis | None:
    check = _first_block(evidence, "timeliness")
    if not check:
        return None
    return {"label": "late_data", "table": tables["raw"], "column": "occurred_at",
            "rule": "timeliness_block", "evidence": [_ev_check(check, evidence)]}


def rule_other_validation(evidence: dict, tables: dict) -> Diagnosis | None:
    failures = (evidence.get("validation") or {}).get("failures") or []
    if not failures or (evidence.get("validation") or {}).get("ok") is True:
        return None
    return {"label": "unknown", "table": tables["raw"], "column": _dominant_field(failures),
            "rule": "validation_other_failure", "evidence": [_ev_batch(evidence)]}


def rule_quarantined_without_cause(evidence: dict, tables: dict) -> Diagnosis | None:
    if (evidence.get("batch") or {}).get("status") != "quarantined":
        return None
    return {"label": "unknown", "table": tables["raw"], "column": None,
            "rule": "quarantined_no_matching_rule", "evidence": [_ev_batch(evidence)]}


def rule_timeliness_warn(evidence: dict, tables: dict) -> Diagnosis | None:
    for check in _warns(evidence):
        if check.get("check_name") == "timeliness":
            return {"label": "late_data", "table": tables["stg"], "column": "occurred_at",
                    "rule": "timeliness_warn", "evidence": [_ev_check(check, evidence)]}
    return None


def rule_duplicate_batch_published(evidence: dict, tables: dict) -> Diagnosis | None:
    batch = evidence.get("batch") or {}
    row_count = _num(batch.get("row_count"))
    if batch.get("status") == "published" and row_count > 0 \
            and _num(batch.get("rows_inserted"), -1) == 0 and _num(batch.get("rows_existing")) == row_count:
        return {"label": "duplicate_batch", "table": tables["stg"], "column": "event_id",
                "rule": "published_zero_new_rows", "evidence": [_ev_batch(evidence)]}
    return None


RULES: tuple[Callable[[dict, dict], Diagnosis | None], ...] = (
    rule_upstream_outage,
    rule_schema_validation,
    rule_duplicate_in_batch,
    rule_schema_check,
    rule_completeness,
    rule_uniqueness,
    rule_distribution,
    rule_timeliness_block,
    rule_other_validation,
    rule_quarantined_without_cause,
    rule_timeliness_warn,
    rule_duplicate_batch_published,
)


def diagnose(evidence: dict, tables: dict | None = None) -> Diagnosis:
    """Apply the rules in order; the first that fires wins. Never raises on missing keys."""
    tables = {**DEFAULT_TABLES, **(tables or {})}
    for rule in RULES:
        result = rule(evidence, tables)
        if result is not None:
            assert result["label"] in LABELS
            return result
    return {"label": "nothing_wrong", "table": None, "column": None,
            "rule": "no_rule_fired", "evidence": [_ev_batch(evidence)]}
