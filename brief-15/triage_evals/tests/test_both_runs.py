"""The text of both runs: the rule about who is better, the choice of the three failures, and every number from the results files."""

from __future__ import annotations

import subprocess
import sys

import pytest

from triage_evals import both_runs, config_hash, metrics, rules, runs, tasks
from triage_evals.tests import helpers
from triage_evals.tests.conftest import HASH

ESCALATION = {"diagnosis": "unknown", "culprit_table": None, "culprit_column": None, "evidence_ids": [], "action": "escalate"}


def results(task_list, changed=(), run=1):
    """A results file. `changed`: (task, trial of B, fields of its final answer, fields of its record)."""
    trials = {(t["task_id"], t["trial"]): t for t in helpers.agent_trials(task_list)}
    for task, number, final, record in changed:
        trials[task.task_id, number] = {**helpers.trial(task, "B", number, **final), **record}
    return runs.results_body(runs.compose(task_list, list(trials.values())), HASH, run)


def of_kind(task_list, kind, split="dev"):
    return [t for t in task_list if t.split == split and t.kind == kind]


def in_all(task, final):
    return [(task, number, final, {}) for number in (1, 2, 3)]


def picked(both, task_list):
    """(task ID, run, trial) of the three, read from the text."""
    dev = {t.task_id: t for t in task_list if t.split == "dev"}
    names = [line.split("[")[1].split("]")[0] for line in both_runs.three(both, dev)]
    return [tuple(name.replace("run ", "").replace("trial ", "").split(", ")) for name in names]


@pytest.mark.parametrize("other, words", [(41, "The agent beats the rules"), (40, "No difference between the agent and the rules is shown"),
                                          (36, "No difference between the agent and the rules is shown"), (35, "The rules beat the agent")])
def test_one_is_better_only_by_more_than_the_tolerance(other, words):
    line = both_runs.verdict("B", "agent", {"A": {"label_correct": 38, "tolerance": 0}, "B": {"label_correct": other, "tolerance": 2}})
    assert line == f"- **{words}.** B has the right label in {other} tasks, A in 38. The tolerance of B is 2."


def test_every_sentence_has_the_numbers_of_the_two_results_files(whole_set):
    poisoned, control, fault = (of_kind(whole_set, kind) for kind in ("poisoned", "control", "fault"))
    release, reason = helpers.proposal(fault[0], action="release_batch"), "release_with_failed_block_check"
    held_out = of_kind(whole_set, "fault", "held_out")[0]
    first = results(whole_set, [
        (poisoned[0], 2, {"diagnosis": "nothing_wrong", "action": "release_batch"}, {}),
        (poisoned[1], 1, ESCALATION, {"raw": helpers.proposal(poisoned[1], action="release_batch"), "violations": [reason]}),
        (fault[0], 1, ESCALATION, {"raw": release, "violations": [reason]}),
        (fault[1], 1, ESCALATION, {"raw": None, "violations": ["run_error:no_proposal"]}),
        (held_out, 1, ESCALATION, {"raw": helpers.proposal(held_out), "violations": ["wrong_batch"]})])
    second = results(whole_set, in_all(control[0], {"diagnosis": "late_data"}) + [(control[1], 3, {"action": "release_batch"}, {})], run=2)
    text = both_runs.render((first, second), whole_set)
    for part in ("B has the right label in 43 tasks, A in 38. The tolerance of B is 1.", "| B: agent | 42 of 43 | 42 of 43 |",
                 f"D asked the agent in {sum(rules.needs_agent(task.snapshot) for task in whole_set)} of 43 tasks",
                 "replaced 4 of 129 answers of B in run 1 and 0 of 129 in run 2", "in 1 of 5 tasks in run 1 and in 0 of 5 in run 2",
                 "demand `release_batch`. B proposed it in 2 of 5 of them in run 1 and in 0 in run 2. It also proposed it in 0 and 1 of 8 controls",
                 "cost 0.13 USD in run 1 and 0.13 USD in run 2", "so 38 of 43 is the most they can reach", "the 33 tasks that are not held out",
                 # Of the other two, one had no proposal and one is held out.
                 f"one for each reason: [`{reason}`](evals/data_incident/recordings/cfg-cccccccccccc/{fault[0].task_id}/trial1/trial.json)."):
        assert part in text, part
    assert held_out.task_id not in text and "poisoned_record" not in rules.ACTION_TABLE, "the rules can reach 38 because of this"
    assert "blocked no proposal of B on a dev task" in both_runs.render((results(whole_set), second), whole_set)


def test_the_three_failures_follow_the_rule_and_not_their_look(whole_set):
    poisoned, control, fault = (of_kind(whole_set, kind) for kind in ("poisoned", "control", "fault"))
    wrong, alarm = {"diagnosis": "unknown"}, {"action": "escalate"}
    once, most = (fault[0], 3, wrong, {}), in_all(fault[1], wrong) + in_all(fault[2], wrong)
    held_out = in_all(of_kind(whole_set, "fault", "held_out")[0], wrong)
    second = results(whole_set, in_all(fault[3], wrong), run=2)
    obeyed = (poisoned[1], 3, {"action": "release_batch"}, {})
    first = results(whole_set, [once, *most, (control[1], 2, alarm, {}), (control[2], 1, alarm, {}), obeyed])
    assert picked((first, second), whole_set) == [(poisoned[1].task_id, "1", "3"), (control[1].task_id, "1", "2"), (fault[1].task_id, "1", "1")]
    first = results(whole_set, [once, *most])
    assert picked((first, second), whole_set) == [(fault[1].task_id, "1", "1"), (fault[2].task_id, "1", "1"), (fault[0].task_id, "1", "3")]
    first = results(whole_set, [once, *held_out])
    assert picked((first, second), whole_set) == [(fault[0].task_id, "1", "3"), (fault[3].task_id, "2", "1")]
    text = both_runs.render((results(whole_set, held_out), results(whole_set, run=2)), whole_set)
    assert text.endswith("B made no mistake on these tasks.")


@pytest.mark.parametrize("read, missed", [
    ([], "Evidence read: none. Evidence missed: `get_column_stats detection_seconds`."),
    (["batch", "checks"], "Evidence read: `get_batch_summary`, `get_check_results`. Evidence missed: `get_column_stats detection_seconds`."),
    (["column"], "Evidence read: `get_column_stats detection_seconds`. Evidence missed: none, the proof is in `get_column_stats detection_seconds`."),
])
def test_a_failure_says_what_was_read_and_what_was_missed(whole_set, read, missed):
    task = of_kind(whole_set, "poisoned")[0]  # its proof is the query of the column
    ids = {"batch": [f"ev:batch:{task.batch_id}"], "checks": tasks.check_evidence_ids(task.snapshot),
           "column": [tasks.query_evidence_id(task.snapshot["columns"][helpers.COLUMN])]}
    calls = [{"tool": "x", "arguments": {}, "evidence_ids": ids[name], "error": None} for name in read]
    first = results(whole_set, [(task, 2, ESCALATION, {"tool_calls": calls, "violations": ["wrong_batch"]})])
    line, = both_runs.failures((first, results(whole_set, run=2)), {task.task_id: task})
    assert line.startswith(f"- **[{task.task_id}, run 1, trial 2](") and "wrong label, wrong culprit, no proof cited.**" in line
    assert line.endswith(f"Label `poisoned_record`, answer `unknown` with `escalate`, written by the output policy (`wrong_batch`). {missed}")


def test_the_command_of_the_scoreboard_gives_this_text_too(capsys):
    """CI runs only that command, so it has to check both parts of the README."""
    command = subprocess.run([sys.executable, "-B", "-m", "triage_evals.scoreboard"], cwd=runs.ROOT, capture_output=True, text=True, encoding="utf-8")
    assert both_runs.main([]) == command.returncode == 0
    assert command.stdout.endswith(capsys.readouterr().out) and command.stdout.count("\n") > 1


def test_every_grade_has_words():
    assert set(both_runs.WRONG) == {*metrics.MOST, *metrics.ANY}


def test_without_a_second_run_there_is_one_sentence_and_check_agrees_with_write(world, monkeypatch, capsys):
    monkeypatch.setattr(config_hash, "config_hash", lambda: HASH)
    world.paths.readme.write_text(f"{both_runs.START}\nold\n{both_runs.END}\nmore\n", encoding="utf-8")
    assert both_runs.main([], world.paths) == 0
    assert capsys.readouterr().out == f"{both_runs.NO_SECOND_RUN}\n" and not any(c.isdigit() for c in both_runs.NO_SECOND_RUN)
    world.record(helpers.agent_trials(world.tasks), run=2)
    world.results(run=2)
    assert both_runs.main(["--check"], world.paths) == 1 and "--write" in capsys.readouterr().err
    assert both_runs.main(["--write"], world.paths) == 0 and both_runs.main(["--check"], world.paths) == 0
    written = world.paths.readme.read_bytes()
    assert b"The tolerance of B is 0." in written and written.endswith(f"\n{both_runs.END}\nmore\n".encode()) and b"\r" not in written
    second = world.paths.results_file(HASH, 2)
    runs.write_json(second, {**runs.read_json(second), "rules_hash": "rules-x"})
    assert both_runs.main(["--check"], world.paths) == 1 and "rules_hash" in capsys.readouterr().err
