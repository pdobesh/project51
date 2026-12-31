"""Recordings, replay and results files."""

from __future__ import annotations

import pytest

from triage_evals import metrics, rules, runs
from triage_evals.tests import helpers
from triage_evals.tests.conftest import HASH

ROUTED = helpers.make(1, "unit_change")
ROUTED.snapshot["checks"].append(helpers.check_row("completeness", "block", failing=9))  # two causes: the agent decides
SETTLED = helpers.make(2, "unit_change")
IDS = ["t001", "t002"]


def test_d_takes_the_rules_where_they_answer_and_b_with_the_same_number_elsewhere():
    assert rules.needs_agent(ROUTED.snapshot) and not rules.needs_agent(SETTLED.snapshot)
    b = [helpers.trial(task, "B", n, cost=f"0.00{n}") for task in (ROUTED, SETTLED) for n in (1, 2, 3)]
    trials = runs.compose([ROUTED, SETTLED], b)
    d = {(t["task_id"], t["trial"]): t for t in trials if t["config"] == "D"}
    a = {t["task_id"]: t for t in trials if t["config"] == "A"}
    assert [d["t001", n] for n in (1, 2, 3)] == [{**t, "config": "D"} for t in b[:3]]
    assert [d["t002", n] for n in (1, 2, 3)] == [{**a["t002"], "config": "D", "trial": n} for n in (1, 2, 3)]
    assert [t["config"] for t in trials] == ["A"] * 2 + ["B"] * 6 + ["D"] * 6
    counts = metrics.compute(trials, [ROUTED, SETTLED])
    assert (counts["B"]["all"]["cost_usd"], counts["D"]["all"]["cost_usd"]) == ("0.012", "0.006"), "D pays only for what it asked"


def test_a_complete_manifest_has_no_problem():
    assert runs.manifest_problems(runs.new_manifest(HASH, 1, IDS[::-1], "complete", "x", "y"), HASH, 1, IDS) == []


@pytest.mark.parametrize("change, message", [
    ({"status": "running"}, "not 'complete'"),
    ({"config_hash": "d" * 64}, "another configuration hash"),
    ({"run": 2}, "run number"),
    ({"trials_per_task": 1}, "3 trials"),
    ({"tasks": ["t001"]}, "not the tasks of the task set"),
    ({"extra": 1}, "other keys"),
])
def test_what_makes_a_manifest_incomplete(change, message):
    manifest = {**runs.new_manifest(HASH, 1, IDS, "complete", "x", "y"), **change}
    assert any(message in p for p in runs.manifest_problems(manifest, HASH, 1, IDS))


def recorded(tmp_path, task, n=3):
    for t in helpers.agent_trials([task])[:n]:
        runs.write_json(runs.trial_dir(tmp_path, task.task_id, t["trial"]) / "trial.json", t)


def again(directory, task):
    keys = ("task_id", "config", "trial")
    return {k: v for k, v in helpers.trial(task).items() if k not in keys}


def test_an_equal_replay_has_no_problem(tmp_path):
    recorded(tmp_path, SETTLED)
    trials, problems = runs.replay_trials(tmp_path, [SETTLED], again)
    assert problems == [] and trials == helpers.agent_trials([SETTLED])


def test_a_difference_is_named_by_its_fields(tmp_path):
    recorded(tmp_path, SETTLED)
    _, problems = runs.replay_trials(tmp_path, [SETTLED], lambda d, t: {**again(d, t), "model_calls": 9, "violations": ["x"]})
    assert problems[0] == "t002 trial 1: the replay gives another model_calls, violations" and len(problems) == 3


def test_a_replay_that_stops_is_a_problem_and_not_a_trial(tmp_path):
    recorded(tmp_path, SETTLED, n=2)

    def stops(directory, task):
        if directory.name == "trial2":
            raise RuntimeError("the request changed")
        return again(directory, task)

    trials, problems = runs.replay_trials(tmp_path, [SETTLED], stops)
    assert [t["trial"] for t in trials] == [1]
    assert problems[0] == "t002 trial 2: RuntimeError: the request changed" and "trial.json is missing" in problems[1]


def test_results_are_written_only_from_a_complete_recording(empty_world):
    with pytest.raises(runs.RecordingError, match="manifest.json is missing"):
        empty_world.results()
    empty_world.record(helpers.agent_trials(empty_world.tasks), status="running")
    with pytest.raises(runs.RecordingError, match="complete"):
        empty_world.results()
    assert not empty_world.paths.results.exists()


def test_the_baseline_needs_only_the_tasks(empty_world, tmp_path):
    body = runs.read_json(runs.write_baseline(empty_world.paths))
    assert {t["config"] for t in body["trials"]} == {"A"} and len(body["trials"]) == len(empty_world.tasks)
    assert body["config_hash"] is None and body["rules_hash"].startswith("rules-")
    with pytest.raises(runs.RecordingError, match="has no task"):
        runs.write_baseline(runs.Paths(tmp_path / "other"))


def test_the_baseline_has_no_second_run(empty_world, capsys):
    with pytest.raises(SystemExit) as stopped:
        runs.main(["--baseline", "--run", "2"], empty_world.paths)
    assert stopped.value.code == 2 and "--run 2 belongs to --results" in capsys.readouterr().err
    assert not empty_world.paths.baseline.exists()
