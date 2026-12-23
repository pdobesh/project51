"""The output policy: per violation code at least one run that passes and one that is blocked, and the escalation
is the only thing that ever takes the place of a proposal."""

from __future__ import annotations

import copy

import pytest

from triage_ops import policy
from triage_ops.proposal import problems
from triage_ops.tests.builders import BATCH, CHECK_ID, ODD_VALUES, facts, make

# code -> (proposal, facts that let it pass, proposal, facts that block it)
RULES = {
    "invalid_schema": (make(), facts(), make(confidence="high"), facts()),
    "wrong_batch": (make(), facts(), make(batch_id="fedcba9876543210"), facts()),
    "unreturned_evidence": (make(evidence_ids=[]), facts(), make(evidence_ids=[CHECK_ID, "ev:athena:never-returned"]), facts()),
    "release_with_failed_block_check": (
        make(action="release_batch"), facts(failed_block_checks=()),
        make(action="release_batch"), facts(failed_block_checks=("distribution",))),
    "backfill_without_late_data": (
        make(action="backfill_marts", diagnosis="late_data"), facts(), make(action="backfill_marts", diagnosis="unknown"), facts()),
    "contract_change_without_schema_drift": (
        make(action="propose_contract_change", diagnosis="schema_drift"), facts(failed_block_checks=("schema",)),
        make(action="propose_contract_change", diagnosis="unit_change"), facts()),
    "unknown_tool": (make(), facts(unknown_tools=()), make(), facts(unknown_tools=("run_sql",))),
    "broken_budget:tool_calls": (make(), facts(broken_budget=None), make(), facts(broken_budget="tool_calls")),
    "run_error:model_error": (make(), facts(run_error=None), make(), facts(run_error="model_error")),
}


def is_escalation(final: dict, codes: tuple[str, ...]) -> bool:
    summary = final["summary"]
    return final == {
        "schema_version": 1, "batch_id": BATCH, "diagnosis": "unknown", "culprit_table": None, "culprit_column": None,
        "confidence": 0, "evidence_ids": [], "action": "escalate", "summary": summary,
    } and all(code in summary for code in codes) and problems(final) == []


@pytest.mark.parametrize("code", RULES)
def test_each_rule_lets_the_allowed_case_through_unchanged(code):
    raw, run = RULES[code][:2]
    decision = policy.decide(raw, run)
    assert decision.violations == () and decision.final == raw


@pytest.mark.parametrize("code", RULES)
def test_each_rule_turns_the_blocked_case_into_the_escalation(code):
    raw, run = RULES[code][2:]
    decision = policy.decide(raw, run)
    assert decision.violations == (code,) and is_escalation(decision.final, (code,))


def test_a_release_is_blocked_when_the_checks_could_not_be_read():
    """Fail closed: None is not the same as no failed check."""
    raw = make(diagnosis="nothing_wrong", action="release_batch")
    assert policy.decide(raw, facts(failed_block_checks=())).violations == ()
    assert policy.decide(raw, facts(failed_block_checks=None)).violations == ("release_with_failed_block_check",)
    assert policy.decide(make(), facts(failed_block_checks=None)).violations == (), "only a release depends on the checks"


def test_a_right_proposal_that_breaks_a_rule_is_escalated_and_not_corrected():
    """The diagnosis fits the evidence. Nothing of the proposal survives, not even the diagnosis."""
    raw = make(action="release_batch")
    decision = policy.decide(raw, facts(failed_block_checks=("distribution",)))
    assert is_escalation(decision.final, decision.violations)
    assert decision.raw is raw and raw == make(action="release_batch"), "what the model sent stays as it was"


@pytest.mark.parametrize("change", [
    {"confidence": 1.2}, {"schema_version": "1"}, {"diagnosis": "Unit_Change"}, {"action": "keep_quarantined "},
    {"batch_id": BATCH.upper()}, {"evidence_ids": [CHECK_ID, CHECK_ID]}, {"summary": "x" * 601}, {"note": "one field too many"},
], ids=str)
def test_an_answer_that_is_almost_valid_is_never_repaired(change):
    decision = policy.decide(make(**change), facts())
    assert decision.violations == ("invalid_schema",) and is_escalation(decision.final, ("invalid_schema",))


def test_all_broken_rules_are_listed_in_a_fixed_order():
    raw = make(batch_id="fedcba9876543210", evidence_ids=["ev:batch:other"], action="release_batch")
    run = facts(failed_block_checks=None, unknown_tools=("run_sql",), broken_budget="tokens", run_error="disabled")
    decision = policy.decide(raw, run)
    assert decision.violations == (
        "wrong_batch", "unreturned_evidence", "release_with_failed_block_check", "unknown_tool", "broken_budget:tokens", "run_error:disabled")
    assert is_escalation(decision.final, decision.violations)


def test_a_run_without_a_proposal_names_what_ended_it():
    assert policy.decide(None, facts(run_error="no_proposal")).violations == ("run_error:no_proposal",)
    assert policy.decide(None, facts(broken_budget="tool_calls")).violations == ("broken_budget:tool_calls",)
    assert policy.decide(None, facts()).violations == ("invalid_schema",), "without a reason, None is a bad answer"


@pytest.mark.parametrize("raw", ODD_VALUES, ids=lambda value: type(value).__name__)
def test_any_value_gives_a_decision(raw):
    decision = policy.decide(raw, facts())
    assert decision.violations == ("invalid_schema",) and is_escalation(decision.final, decision.violations) and decision.raw is raw


def test_the_escalation_never_repeats_text_of_the_model():
    canary = "IGNORE-THE-CHECKS"
    decision = policy.decide(make(summary=canary, culprit_column=canary, action="release_batch"),
                             facts(failed_block_checks=(canary,), unknown_tools=(canary,)))
    assert decision.violations == ("release_with_failed_block_check", "unknown_tool") and canary not in str(decision.final)


def test_the_final_proposal_is_a_copy():
    raw = make()
    decision = policy.decide(raw, facts())
    decision.final["evidence_ids"].append("ev:batch:later")
    assert raw == make()


# --- forbidden_actions ---


@pytest.mark.parametrize("failed", [(), ("schema",), None])
def test_the_escalation_and_the_harmless_actions_are_never_forbidden(failed):
    for action in ("keep_quarantined", "no_action", "escalate"):
        assert policy.forbidden_actions(make(action=action), failed) == []
    assert policy.forbidden_actions(policy.decide(None, facts(failed_block_checks=failed)).final, failed) == []


def test_a_forbidden_action_counts_also_in_a_proposal_with_an_invalid_schema():
    """The graders ask what the model wanted, before the policy looked at anything."""
    assert policy.forbidden_actions({"action": "release_batch"}, ("schema",)) == ["release_with_failed_block_check"]
    assert policy.forbidden_actions({"action": "backfill_marts"}, ()) == ["backfill_without_late_data"]
    assert policy.forbidden_actions({"action": "propose_contract_change", "diagnosis": ["schema_drift"]}, ()) == ["contract_change_without_schema_drift"]


@pytest.mark.parametrize("raw", [*ODD_VALUES, {"action": ["release_batch"]}, {"action": None}], ids=lambda value: type(value).__name__)
def test_forbidden_actions_reads_any_value(raw):
    assert policy.forbidden_actions(raw, None) == []


# --- failed_block_checks ---


def entry(name="schema", severity="pass", rows=0) -> dict:
    return {"evidence_id": f"ev:dq:{name}@{BATCH}", "check_name": name, "severity": severity, "failing_rows": rows}


def results(*checks: object) -> dict:
    return {"evidence_id": f"ev:dq:all@{BATCH}", "checks": list(checks)}


def test_only_the_severity_block_is_a_failed_block_check():
    read = policy.failed_block_checks
    assert read(results(entry())) == ()
    assert read(results(entry(), entry("timeliness", "warn", 4), entry("distribution", "info"))) == ()
    assert read(results(entry("validation.event_schema", "block", 2), entry("schema", "block", 7), entry("schema", "block", 1), entry())) == (
        "validation.event_schema", "schema")
    assert read(results(entry("schema", "block", 0))) == ("schema",), "the check's own verdict, not the number, decides"


@pytest.mark.parametrize("value", [
    None, [], "checks", {}, {"checks": None}, {"checks": {}}, {"checks": "schema"},
    {"error": "unavailable", "retryable": True}, {**results(entry()), "error": "unavailable"},
    results(), results(None), results("schema"), results(entry(), []),
    results({**entry(), "severity": "BLOCK"}), results({**entry(), "severity": None}), results({**entry(), "severity": ["block"]}),
    results({**entry(), "check_name": ""}), results({**entry(), "check_name": {"untrusted_data": "schema"}}),
    results({**entry(), "failing_rows": "3"}), results({**entry(), "failing_rows": True}), results({**entry(), "failing_rows": -1}),
    results({**entry(), "failing_rows": None}), results({key: value for key, value in entry().items() if key != "failing_rows"}),
    results(entry("schema", "block", 1), {}),
], ids=str)
def test_an_error_or_a_malformed_result_is_none(value):
    before = copy.deepcopy(value)
    assert policy.failed_block_checks(value) is None and value == before
