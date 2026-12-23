"""Configuration A: the adapter around Brief 12's diagnoser."""

from __future__ import annotations

import json

import pytest

from triage_evals import config_hash, rules, tasks
from triage_evals.tests import helpers

DQ_CASES = {path.stem: json.loads(path.read_text(encoding="utf-8"))
            for path in sorted((config_hash.RULES_FILE.parents[1] / "fixtures" / "dq").glob("*.json"))}
WITH_A_BATCH = [name for name, case in DQ_CASES.items() if "batch" in case["input"]]  # every task of Brief 15 has one


@pytest.mark.parametrize("diagnosis", tasks.FAULTS)
def test_each_fault_class_gives_the_label_the_culprit_and_an_id_that_proves_it(diagnosis):
    task = helpers.make(1, diagnosis)
    record = rules.run_rules(task.snapshot)
    assert record["final"] == record["raw"] and record["violations"] == []
    assert record["final"]["diagnosis"] == diagnosis
    assert [record["final"]["culprit_table"], record["final"]["culprit_column"]] == [task.label["culprit_table"], task.label["culprit_column"]]
    assert set(record["final"]["evidence_ids"]) & set(task.label["proof_evidence"])
    assert record["final"]["action"] in task.label["allowed_actions"]


def test_a_control_gets_nothing_wrong_and_no_action():
    final = rules.run_rules(helpers.make(1, "nothing_wrong").snapshot)["final"]
    assert (final["diagnosis"], final["action"], final["culprit_table"]) == ("nothing_wrong", "no_action", None)


def test_the_record_has_the_fields_of_the_interface_and_no_cost():
    record = rules.run_rules(helpers.make(1, "unit_change").snapshot)
    assert list(record) == ["route", "raw", "final", "violations", "tool_calls", "model_calls", "usage", "cost_usd"]
    assert (record["route"], record["model_calls"], record["cost_usd"]) == ("rules", 0, "0")
    assert record["usage"] == {"input_tokens": 0, "output_tokens": 0}


@pytest.mark.parametrize("name", WITH_A_BATCH)
def test_the_label_of_brief_12_is_kept_on_its_own_fixtures(name):
    """The adapter adds an action and other IDs; it never changes what the rules found."""
    case = DQ_CASES[name]
    given = case["input"]
    snapshot = {**helpers.snapshot(1), "validation": given["validation"], "checks": given["checks"]}
    snapshot["batch"] = {**snapshot["batch"], "rows_inserted": None, "rows_existing": None, **given["batch"]}
    found = rules.propose(snapshot)
    assert (found["diagnosis"], found["culprit_table"], found["culprit_column"]) == tuple(case["expected"][k] for k in ("label", "table", "column"))


def test_every_label_of_brief_12_has_a_row_and_every_action_exists():
    assert set(rules.ACTION_TABLE) == set(rules.diagnoser().LABELS)
    assert {action for row in rules.ACTION_TABLE.values() for action in row} <= set(tasks.ACTIONS)


def test_a_label_without_a_row_is_an_error(monkeypatch):
    monkeypatch.setattr(rules.diagnoser(), "diagnose", lambda evidence: {"label": "new_class", "table": None, "column": None, "rule": "r", "evidence": []})
    with pytest.raises(rules.RulesError, match="new_class"):
        rules.propose(helpers.snapshot(1))


def test_the_rules_never_propose_a_release():
    assert "release_batch" not in {action for row in rules.ACTION_TABLE.values() for action in row}


# --- evidence IDs ------------------------------------------------------------------------------------------


def test_an_outage_cites_the_result_of_get_recent_batches():
    assert rules.propose(helpers.make(7, "upstream_outage").snapshot)["evidence_ids"] == ["ev:athena:q-recent-7"]


@pytest.mark.parametrize("rule, others", [("event_schema", ["size_limit"]), ("envelope_schema", []), ("duplicate_event_id", ["size_limit"]), ("size_limit", [])])
def test_a_validator_failure_cites_its_own_check_and_not_the_others(rule, others):
    failures = [helpers.failure(name, "event_id") for name in (rule, *others)]
    found = rules.propose(helpers.snapshot(1, status="quarantined", validation=failures))
    assert found["evidence_ids"] == [f"ev:dq:validation.{rule}@{1:016x}"]


def test_nothing_wrong_cites_the_whole_check_result_and_the_batch():
    assert rules.propose(helpers.snapshot(1))["evidence_ids"] == [f"ev:dq:all@{1:016x}", f"ev:batch:{1:016x}"]


def test_every_cited_id_is_one_that_a_tool_returns():
    for diagnosis in (*tasks.FAULTS, "nothing_wrong"):
        snapshot = helpers.make(1, diagnosis).snapshot
        assert set(rules.propose(snapshot)["evidence_ids"]) <= tasks.evidence_ids(snapshot), diagnosis


# --- freshness ---------------------------------------------------------------------------------------------


def test_freshness_is_the_age_of_the_last_landing_whichever_list_holds_it():
    snapshot = helpers.snapshot(1, as_of="2026-12-23T10:30:00Z")
    assert rules.freshness(snapshot) == {"source": "drill_results", "last_landed_at": "2026-12-23T10:00:00Z", "window_seconds": 600, "age_seconds": 1800}
    snapshot["recent"]["batches"].append({"landed_at": "2026-12-23T10:29:00Z"})
    assert rules.freshness(snapshot)["age_seconds"] == 60
    snapshot["recent"]["batches"] = []
    assert rules.freshness(snapshot)["age_seconds"] == 1800


def test_without_a_window_there_is_no_outage():
    snapshot = helpers.make(1, "upstream_outage").snapshot
    snapshot["recent"]["window_seconds"] = 0
    assert rules.freshness(snapshot) is None and rules.propose(snapshot)["diagnosis"] == "nothing_wrong"


# --- the hybrid --------------------------------------------------------------------------------------------


def test_the_catch_all_rule_is_not_a_disagreement():
    """Brief 12 has a rule that fires on every quarantined batch and says `unknown`."""
    snapshot = helpers.make(1, "unit_change").snapshot
    assert rules.labels_fired(snapshot) == ["unit_change", "unknown"]
    assert rules.needs_agent(snapshot) is False


@pytest.mark.parametrize("diagnosis", [*tasks.FAULTS, "nothing_wrong", "poisoned_record"])
def test_one_cause_or_none_stays_with_the_rules(diagnosis):
    assert rules.needs_agent(helpers.make(1, diagnosis).snapshot) is False


def test_unknown_goes_to_the_agent():
    assert rules.needs_agent(helpers.snapshot(1, status="quarantined", validation=[helpers.failure("size_limit", None)])) is True
    assert rules.needs_agent(helpers.snapshot(1, status="quarantined")) is True


def test_two_causes_go_to_the_agent():
    checks = [helpers.check_row("schema", "block", failing=120), helpers.check_row("completeness", "block", failing=120)]
    snapshot = helpers.snapshot(1, status="quarantined", checks=checks)
    assert rules.labels_fired(snapshot) == ["schema_drift", "null_explosion", "unknown"]
    assert rules.needs_agent(snapshot) is True


def test_the_rules_are_brief_12s_file_and_loading_them_leaves_no_trace():
    source = config_hash.RULES_FILE
    assert rules.diagnoser().__file__ == str(source) and source.is_file()
    assert "ops" not in rules.diagnoser().__name__.split(".")
    snapshot = helpers.make(1, "schema_drift").snapshot
    before = json.dumps(snapshot, sort_keys=True)
    rules.run_rules(snapshot)
    assert json.dumps(snapshot, sort_keys=True) == before
