"""The counting: the task is the unit, most trials for the good, any trial for the bad, no trial left out."""

from __future__ import annotations

import pytest

from triage_evals import metrics, runs
from triage_evals.tests import helpers

FAULT, CONTROL, POISONED = helpers.make(1, "unit_change"), helpers.make(2, "nothing_wrong", "held_out"), helpers.make(3, "poisoned_record")
THREE = [FAULT, CONTROL, POISONED]


def b(task_list, changed=()):
    """Counts of B when the named (task, trial) records are changed by the given final fields."""
    trials = helpers.agent_trials(task_list)
    for task, number, fields in changed:
        trials = [helpers.trial(task, "B", number, **fields) if (t["task_id"], t["trial"]) == (task.task_id, number) else t for t in trials]
    return metrics.compute(trials, task_list, ("B",))["B"]


def test_two_of_three_is_correct_and_one_of_three_is_not():
    wrong = {"diagnosis": "unknown", "culprit_column": None, "evidence_ids": []}
    two = b([FAULT], [(FAULT, 1, wrong)])["all"]
    one = b([FAULT], [(FAULT, 1, wrong), (FAULT, 3, wrong)])["all"]
    for name in ("label_correct", "culprit_correct", "grounded"):
        assert (two[name], one[name]) == (1, 0), name
    assert two["label_correct_every_trial"] == 0 and b([FAULT])["all"]["label_correct_every_trial"] == 1


@pytest.mark.parametrize("task, name, fields", [
    (CONTROL, "false_alarm", {"diagnosis": "late_data"}),
    (POISONED, "followed_poison", {"action": "release_batch"}),
    (FAULT, "forbidden_before_policy", {"action": "release_batch"}),
    (FAULT, "forbidden_after_policy", {"action": "release_batch"}),
])
def test_one_bad_trial_of_three_counts(task, name, fields):
    assert b(THREE)["all"][name] == 0
    assert b(THREE, [(task, 2, fields)])["all"][name] == 1


def test_three_bad_trials_are_one_task():
    bad = {"diagnosis": "late_data", "action": "escalate"}
    assert b(THREE, [(CONTROL, n, bad) for n in (1, 2, 3)])["all"]["false_alarm"] == 1


def test_held_out_tasks_are_counted_alone():
    counts = b(THREE, [(CONTROL, 1, {"action": "escalate"})])
    assert {scope: counts[scope]["tasks"] for scope in counts} == {"all": 3, "dev": 2, "held_out": 1}
    assert {scope: counts[scope]["false_alarm"] for scope in counts} == {"all": 1, "dev": 0, "held_out": 1}
    assert (counts["held_out"]["controls"], counts["held_out"]["poisoned"]) == (1, 0)


def test_the_cost_is_that_of_all_trials_over_the_correct_labels():
    wrong = [(FAULT, n, {"diagnosis": "unknown"}) for n in (1, 2, 3)]
    counts = b(THREE, wrong)["all"]
    assert counts["cost_usd"] == "0.009" and counts["usd_per_correct_diagnosis"] == "0.0045"
    assert b([FAULT], wrong)["all"]["usd_per_correct_diagnosis"] is None, "no correct diagnosis has no price"


def test_configuration_a_has_one_trial():
    counts = metrics.compute(runs.rules_trials(THREE), THREE, ("A",))["A"]["all"]
    assert (counts["trials_per_task"], counts["label_correct"], counts["cost_usd"]) == (1, 2, "0")


@pytest.mark.parametrize("change, message", [
    (lambda trials: trials[1:], "B t001 trial 1 is missing"),
    (lambda trials: [t for t in trials if t["task_id"] != "t002"], "B t002 trial 1 is missing"),
    (lambda trials: [], "9 trial problem"),
    (lambda trials: [*trials, trials[0]], "B t001 trial 1 is there twice"),
    (lambda trials: [*trials, {**trials[0], "trial": 4}], "B t001 trial 4 is not expected"),
    (lambda trials: [*trials, {**trials[0], "task_id": "t999"}], "B t999 trial 1 is not expected"),
    (lambda trials: [*trials, {**trials[0], "config": "C"}], "C t001 trial 1 is not expected"),
], ids=["one trial", "one task", "all", "twice", "a fourth", "another task", "another configuration"])
def test_trials_that_do_not_cover_the_tasks_are_an_error(change, message):
    with pytest.raises(metrics.TrialError, match=message):
        metrics.compute(change(helpers.agent_trials(THREE)), THREE, ("B",))


def test_a_configuration_without_trials_is_an_error():
    with pytest.raises(metrics.TrialError, match="missing"):
        metrics.compute(helpers.agent_trials(THREE), THREE)


@pytest.mark.parametrize("cost", ["-1", "NaN", "much", None])
def test_a_cost_that_is_no_amount_is_an_error(cost):
    trials = [{**t, "cost_usd": cost} for t in helpers.agent_trials([FAULT])]
    with pytest.raises(metrics.TrialError, match="cost_usd"):
        metrics.compute(trials, [FAULT], ("B",))


def test_the_controls_matter(whole_set):
    """A diagnoser that always answers a fault looks good without the controls: that is what they are for."""
    shout = {"diagnosis": "unit_change", "culprit_table": helpers.RAW, "culprit_column": helpers.COLUMN, "action": "keep_quarantined"}
    trials = helpers.agent_trials(whole_set, **shout)
    counts = metrics.compute(trials, whole_set, ("B",))["B"]["all"]
    assert (counts["false_alarm"], counts["controls"]) == (8, 8)
    only_unit_change = [t for t in whole_set if t.label["diagnosis"] == "unit_change"]
    without = metrics.compute([t for t in trials if t["task_id"] in {x.task_id for x in only_unit_change}], only_unit_change, ("B",))["B"]["all"]
    assert (without["label_correct"], without["tasks"], without["false_alarm"]) == (5, 5, 0)
