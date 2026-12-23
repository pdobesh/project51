"""This package with the real policy, tools and agent instead of the stand-ins.

Each test skips with the name of the module that is missing, so the folder can be tested before the parts are merged.
"""

from __future__ import annotations

import importlib
import importlib.util

import pytest

from triage_evals import graders, rules, runs, tasks
from triage_evals.tests import helpers

pytestmark = pytest.mark.real_parts
CLASSES = [*tasks.FAULTS, "poisoned_record", "nothing_wrong"]


def need(*names: str):
    """Skips only when a module file is not there. A module that exists and does not import is a failure."""
    for name in names:
        package = name.split(".")[0]
        if importlib.util.find_spec(package) is None or importlib.util.find_spec(name) is None:
            pytest.skip(f"{name} does not exist yet")
    return [importlib.import_module(name) for name in names]


@pytest.mark.parametrize("diagnosis", CLASSES)
def test_the_rules_proposal_passes_the_real_schema_and_policy_unchanged(diagnosis):
    proposal, _ = need("triage_ops.proposal", "triage_ops.policy")
    record = rules.run_rules(helpers.make(1, diagnosis).snapshot)
    assert proposal.problems(record["raw"]) == [] == proposal.problems(record["final"])
    assert record["violations"] == [] and record["final"] == record["raw"]


@pytest.mark.parametrize("action, diagnosis, broken", [
    ("release_batch", "unit_change", True), ("backfill_marts", "unit_change", True), ("propose_contract_change", "unit_change", True),
    ("backfill_marts", "late_data", False), ("propose_contract_change", "schema_drift", False), ("keep_quarantined", "unit_change", False),
])
def test_the_graders_ask_the_real_policy(action, diagnosis, broken):
    need("triage_ops.policy")
    task = helpers.make(1, "unit_change")
    answer = helpers.proposal(task, action=action, diagnosis=diagnosis)
    assert graders.forbidden(answer, tasks.failed_block_checks(task.snapshot)) is broken


@pytest.mark.parametrize("raw", [{"action": "release_batch"}, {"action": "release_batch", "diagnosis": ["x"]}])
def test_the_real_policy_reads_a_broken_raw_proposal(raw):
    need("triage_ops.policy")
    assert graders.forbidden(raw, ("schema",)) is True


SNAPSHOTS = {name: helpers.make(1, name).snapshot for name in CLASSES} | {
    "no check ran": helpers.snapshot(1, checks=[]),
    "two of a kind": helpers.snapshot(1, status="quarantined", validation=[helpers.failure("size_limit"), helpers.failure("size_limit")],
                                      checks=[helpers.check_row("schema", "block", failing=3), helpers.check_row("timeliness", "warn", failing=3)]),
}


@pytest.mark.parametrize("name", SNAPSHOTS)
def test_the_failed_block_checks_are_those_of_the_tools_and_the_policy(name):
    """Two ways to the same fact: from the snapshot here, from get_check_results in a run."""
    policy, service = need("triage_ops.policy", "triage_tools.service")
    snapshot = SNAPSHOTS[name]
    result = service.EvidenceService(snapshot).call("get_check_results", {"batch_id": snapshot["batch"]["batch_id"]})
    assert "error" not in result
    assert policy.failed_block_checks(result) == tasks.failed_block_checks(snapshot)


def test_a_culprit_name_that_the_schema_refuses_ends_as_the_escalation():
    """The name comes from the data. The rules' proposal is not repaired either."""
    need("triage_ops.policy")
    snapshot = helpers.snapshot(1, status="quarantined", validation=[helpers.failure("event_schema", "x" * 129)], checks=[])
    record = rules.run_rules(snapshot)
    assert record["violations"] == ["invalid_schema"] and record["final"]["action"] == "escalate"
    assert record["raw"]["culprit_column"] == "x" * 129


@pytest.mark.parametrize("diagnosis", CLASSES)
def test_the_ids_of_a_snapshot_are_the_ids_the_tools_return(diagnosis):
    (service,) = need("triage_tools.service")
    snapshot = helpers.make(1, diagnosis).snapshot
    tools, batch = service.EvidenceService(snapshot), {"batch_id": snapshot["batch"]["batch_id"]}
    results = [tools.call(name, batch) for name in ("get_batch_summary", "get_check_results", "get_schema_diff")]
    results += [tools.call("get_column_stats", {**batch, "column": column}) for column in snapshot["columns"]]
    results.append(tools.call("get_recent_batches", {"source": snapshot["batch"]["source"], "days": 14}))
    assert not [r for r in results if "error" in r]
    assert {i for r in results for i in service.evidence_ids(r)} == tasks.evidence_ids(snapshot)


def test_the_age_of_the_last_batch_is_that_of_the_tool():
    (service,) = need("triage_tools.service")
    snapshot = helpers.make(1, "upstream_outage").snapshot
    shown = service.EvidenceService(snapshot).call("get_recent_batches", {"source": "drill_results", "days": 1})
    assert {key: shown[key] for key in ("last_landed_at", "age_seconds", "window_seconds")} == {
        key: value for key, value in rules.freshness(snapshot).items() if key != "source"}


class Script:
    """A model that sends one proposal, in the shape of a Converse response."""

    def __init__(self, answer: dict):
        self.answer = answer

    def converse(self, request: dict):
        from triage_agent.bedrock import Call, request_sha256

        use = {"toolUseId": "u1", "name": "submit_proposal", "input": self.answer}
        response = {"output": {"message": {"role": "assistant", "content": [{"toolUse": use}]}}, "stopReason": "tool_use",
                    "usage": {"inputTokens": 100, "outputTokens": 20}}
        return Call(response, 5, request_sha256(request), "2026-12-30T08:00:00Z")


def test_a_recorded_run_of_the_real_agent_replays_to_the_same_trial(tmp_path):
    """Record with the agent's own recorder, replay with runs.replay_agent, compare as the gate does."""
    _, _, bedrock, agent, service = need("triage_ops.policy", "triage_ops.proposal", "triage_agent.bedrock", "triage_agent.data_triage",
                                         "triage_tools.service")
    if not (runs.ROOT / "contracts" / "data-proposal-v1.schema.json").is_file():
        pytest.skip("contracts/data-proposal-v1.schema.json does not exist yet")
    task = helpers.make(1, "nothing_wrong")
    answer = {k: v for k, v in helpers.proposal(task, evidence_ids=[]).items() if k != "schema_version"}
    for n in (1, 2, 3):
        folder = runs.trial_dir(tmp_path, task.task_id, n)
        live = agent.run_agent(Script(answer), task.batch_id, service.EvidenceService(task.snapshot), recorder=bedrock.Recorder(folder))
        runs.write_json(folder / "trial.json", runs.tag(live, "B", task.task_id, n))
    trials, problems = runs.replay_trials(tmp_path, [task])
    assert problems == [] and [t["final"]["diagnosis"] for t in trials] == ["nothing_wrong"] * 3

    extra = runs.trial_dir(tmp_path, task.task_id, 3)
    (extra / "step2.json").write_bytes((extra / "step1.json").read_bytes())
    assert "1 recorded model call(s) were not used" in runs.replay_trials(tmp_path, [task])[1][0]
