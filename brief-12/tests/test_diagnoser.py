"""The rule diagnoser on recorded check results (fixtures/dq/*.json).

Each fixture holds the evidence as the pipeline records it and the expected label, table, column
and rule. Brief 15 reuses these fixtures as the baseline's unit tests.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ops.diagnose_rules import LABELS, RULES, diagnose

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = sorted((ROOT / "fixtures" / "dq").glob("*.json"))


def load(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["schema"] == 1 and data["name"] == path.stem
    return data


@pytest.mark.parametrize("path", FIXTURES, ids=[p.stem for p in FIXTURES])
def test_recorded_case(path: Path):
    case = load(path)
    result = diagnose(case["input"])
    for key, expected in case["expected"].items():
        assert result[key] == expected, f"{path.stem}: {key} = {result[key]!r}, expected {expected!r}"
    assert result["label"] in LABELS
    assert result["evidence"], "every diagnosis names its evidence"


def test_every_label_is_covered_by_a_fixture():
    seen = {load(p)["expected"]["label"] for p in FIXTURES}
    assert seen == set(LABELS), f"labels without a fixture: {set(LABELS) - seen}"


def test_every_rule_fires_in_some_fixture():
    """Each of the RULES returns its own 'rule' value; plus the fallback 'no_rule_fired'."""
    fired = {load(p)["expected"]["rule"] for p in FIXTURES}
    assert "no_rule_fired" in fired
    assert len(fired) == len(RULES) + 1, f"{len(fired)} distinct rules fire in the fixtures, {len(RULES)} rules exist"


def test_deterministic_and_pure():
    case = load(ROOT / "fixtures" / "dq" / "schema_drift_rename_validation.json")
    before = json.dumps(case["input"], sort_keys=True)
    a = diagnose(case["input"])
    b = diagnose(json.loads(before))
    assert a == b
    assert json.dumps(case["input"], sort_keys=True) == before, "the input is never mutated"


def test_schema_wins_over_completeness_when_both_block():
    evidence = {
        "batch": {"batch_id": "x", "status": "quarantined", "row_count": 10},
        "checks": [
            {"check_name": "completeness", "column_name": "a", "severity": "block", "failing_rows": 10},
            {"check_name": "schema", "column_name": "a", "severity": "block", "failing_rows": 10},
        ],
    }
    assert diagnose(evidence)["label"] == "schema_drift"


def test_deployed_table_names_can_be_injected():
    evidence = {"batch": {"batch_id": "x", "status": "published", "row_count": 5, "rows_inserted": 0, "rows_existing": 5}}
    result = diagnose(evidence, tables={"stg": "rl_pr_12.stg_events"})
    assert result["table"] == "rl_pr_12.stg_events"


def test_tie_break_on_the_dominant_field_is_alphabetical():
    evidence = {"batch": {"batch_id": "x", "status": "quarantined"},
                "validation": {"ok": False, "failures": [
                    {"rule": "event_schema", "field": "zeta", "count": 3},
                    {"rule": "event_schema", "field": "alpha", "count": 3}]}}
    assert diagnose(evidence)["column"] == "alpha"
