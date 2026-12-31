"""Every rule of the gate, both ways."""

from __future__ import annotations

import pytest
import yaml

from triage_evals import config_hash, gate, rules, runs, scoreboard
from triage_evals.tests import helpers
from triage_evals.tests.conftest import HASH

BASE = "a" * 40


@pytest.fixture(autouse=True)
def base(monkeypatch):
    """No git here: the test sets the content of reference.json at the base commit, and which files changed since."""
    state = {"content": None, "ruler": [], "rewritten": [], "configuration": []}

    def at_base(commit, path, root):
        if isinstance(state["content"], Exception):
            raise state["content"]
        return state["content"]

    monkeypatch.setattr(gate, "at_base", at_base)
    monkeypatch.setattr(gate, "ruler_changes", lambda commit, root: state["ruler"])
    monkeypatch.setattr(gate, "rewritten_files", lambda commit, root: state["rewritten"])
    monkeypatch.setattr(gate, "configuration_changes", lambda commit, root: state["configuration"])
    return state


def run(world, hasher=lambda: HASH, **options):
    return gate.check(world.paths, BASE, world.replay, hasher, **options)


def status(report, rule):
    """The worst status of a rule."""
    order = [gate.FAIL, gate.WARN, gate.SKIP, gate.PASS]
    return min((s for s, r, _ in report.lines if r == rule), key=order.index, default=None)


def message(report, rule):
    return " ".join(m for _, r, m in report.lines if r == rule)


def replace_trials(world, task, numbers=(1, 2, 3), **final):
    """Record other answers for one task and derive everything again, so that only the counts change."""
    trials = [t for t in helpers.agent_trials(world.tasks) if (t["task_id"], t["trial"]) not in {(task.task_id, n) for n in numbers}]
    world.record(trials + [helpers.trial(task, "B", n, **final) for n in numbers])
    world.results()
    world.publish()


def first(world, kind):
    return next(t for t in world.tasks if t.kind == kind)


def test_a_released_configuration_passes_every_rule(world, base):
    world.reference()
    base["content"] = world.paths.reference.read_bytes()
    report = run(world)
    assert [(s, r) for s, r, _ in report.lines] == [(gate.PASS, r) for r in (2, 1, 3, 4, 5, 6, 7, 8)] + [(gate.SKIP, 9)], report.text()
    assert not report.failed


# --- rule 1: a complete recording ---------------------------------------------------------------------------


def test_before_the_first_release_a_missing_recording_is_a_warning(empty_world):
    empty_world.publish()
    report = run(empty_world)
    assert status(report, 1) == gate.WARN and not report.failed, report.text()
    assert status(report, 8) == gate.PASS, "the README says that there is no result"


def test_a_changed_prompt_fails_before_the_first_recording_too_and_passes_with_it(empty_world, base):
    """The acceptance check of the brief, on the pull request that brings the first recording. The base commit has the tasks."""
    base["configuration"] = ["brief-15/triage_agent/prompt.md"]
    empty_world.publish()
    for only in (True, False):  # both steps of the job
        report = run(empty_world, recordings_only=only)
        assert status(report, 1) == gate.FAIL and "brief-15/triage_agent/prompt.md" in message(report, 1), report.text()
    assert {rule for state, rule, _ in report.lines if state == gate.FAIL} == {1}, "nothing else stops it"

    trials = helpers.agent_trials(empty_world.tasks)
    for number in runs.RUNS:
        empty_world.record(trials, run=number)
        empty_world.results(number)
    results = [runs.read_json(empty_world.paths.results_file(HASH, number)) for number in runs.RUNS]
    runs.write_json(empty_world.paths.reference, gate.make_reference(*results, empty_world.tasks))
    empty_world.publish()
    report = run(empty_world)
    assert status(report, 1) == gate.PASS and not report.failed, report.text()


def test_after_the_first_release_a_changed_configuration_fails_until_it_is_recorded(world, base):
    """The acceptance check of the brief: another prompt is another hash."""
    world.reference()
    base["content"] = world.paths.reference.read_bytes()
    changed = run(world, lambda: "d" * 64)
    assert status(changed, 1) == gate.FAIL and "cfg-dddddddddddd" in message(changed, 1)
    assert status(run(world), 1) == gate.PASS


def test_a_reference_at_the_base_alone_closes_the_exception(empty_world, base):
    base["content"] = b"{}"
    empty_world.publish()
    report = run(empty_world)
    assert status(report, 1) == gate.FAIL and status(report, 2) == gate.FAIL


def test_a_configuration_that_cannot_be_hashed_has_no_recording(world):
    def refuses():
        raise config_hash.NotReady({"cedar": "no file listed"})

    report = run(world, refuses)
    assert status(report, 1) == gate.FAIL and "cedar" in message(report, 1), "a recording exists, so the exception is over"


def test_before_the_first_recording_an_unhashable_configuration_is_only_a_warning(empty_world):
    def refuses():
        raise config_hash.NotReady({"cedar": "no file listed"})

    empty_world.publish()
    assert status(run(empty_world, refuses), 1) == gate.WARN


def test_a_broken_list_of_inputs_fails_also_before_the_first_recording(empty_world):
    def broken():
        raise config_hash.ConfigInputError("a glob")

    empty_world.publish()
    assert status(run(empty_world, broken), 1) == gate.FAIL


def test_a_changed_configuration_fails_once_a_recording_exists_even_without_a_reference(world):
    assert status(run(world, lambda: "d" * 64), 1) == gate.FAIL


def test_a_recording_that_was_started_and_not_finished_fails(world):
    folder = world.paths.recording(HASH)
    manifest = runs.read_json(folder / "manifest.json")
    runs.write_json(folder / "manifest.json", {**manifest, "status": "running"})
    assert status(run(world), 1) == gate.FAIL
    runs.write_json(folder / "manifest.json", manifest)
    (folder / "t001/trial3/trial.json").unlink()
    assert "t001/trial3" in message(run(world), 1)


def test_a_recording_without_results_fails(world):
    world.paths.results_file(HASH).unlink()
    assert "no results file" in message(run(world), 1)


def test_the_first_step_of_the_job_runs_rules_1_and_2_only(world):
    assert {r for _, r, _ in run(world, recordings_only=True).lines} == {1, 2}


# --- rule 2: the reference ----------------------------------------------------------------------------------


def test_the_reference_may_not_disappear(world, base):
    assert status(run(world), 2) == gate.PASS
    base["content"] = b"{}"
    assert status(run(world), 2) == gate.FAIL


def test_an_unknown_base_is_not_a_base_without_a_reference(world, base):
    base["content"] = gate.BaseUnknown("not in this clone")
    assert status(run(world), 2) == gate.FAIL
    world.reference()
    assert status(run(world), 2) == gate.WARN


def test_an_unknown_base_cannot_hide_a_changed_ruler(world, monkeypatch):
    def unknown(base, root=None):
        raise gate.BaseUnknown("not in this clone")

    world.reference()
    monkeypatch.setattr(gate, "ruler_changes", unknown)
    report = run(world)
    assert status(report, 7) == gate.FAIL and "not in this clone" in message(report, 7)


@pytest.mark.parametrize("change", [{"configs": {}}, {"schema_version": 2}, {"tasks": "43"}, {"configs": {"A": 1, "B": 1, "D": 1}}])
def test_a_reference_that_cannot_be_read_fails(world, change):
    world.reference()
    runs.write_json(world.paths.reference, {**runs.read_json(world.paths.reference), **change})
    assert status(run(world), 2) == gate.FAIL


def test_a_negative_tolerance_is_no_count(world):
    world.reference(B={"tolerance": -1})
    assert "B.tolerance" in message(run(world), 2)


def test_a_changed_reference_is_said_aloud(world, base):
    world.reference()
    base["content"] = world.paths.reference.read_bytes().replace(b"\n", b"\r\n")
    assert status(run(world), 2) == gate.PASS
    world.reference(B={"tolerance": 5})
    report = run(world)
    assert status(report, 2) == gate.WARN and status(report, 9) == gate.FAIL, "nobody writes a tolerance by hand"


def test_a_rewritten_reference_does_not_lower_the_limits(world, base):
    world.reference()
    base["content"] = world.paths.reference.read_bytes()
    world.reference(B={"label_correct": 0})
    worse = runs.read_json(world.paths.reference)
    assert status(run(world), 2) == gate.WARN
    replace_trials(world, first(world, "poisoned"), diagnosis="unknown")
    runs.write_json(world.paths.reference, worse)
    assert status(run(world), 7) == gate.FAIL


# --- rule 3: the tasks --------------------------------------------------------------------------------------


def test_a_task_that_does_not_follow_the_interface_fails(world):
    assert status(run(world), 3) == gate.PASS
    (world.paths.tasks / "t001" / "label.yaml").unlink()
    report = run(world)
    assert status(report, 3) == gate.FAIL and "t001" in message(report, 3)


# --- rule 4: the replay and the results ---------------------------------------------------------------------


def test_a_replay_that_gives_another_trial_fails(world):
    assert status(run(world), 4) == gate.PASS
    world.answers["t001", 2] = {**world.answers["t001", 2], "model_calls": 7}
    report = run(world)
    assert status(report, 4) == gate.FAIL and "t001 trial 2" in message(report, 4)


def test_a_replay_that_stops_fails_and_gives_no_numbers(world):
    del world.answers["t001", 2]
    report = run(world)
    assert status(report, 4) == gate.FAIL and (status(report, 5), status(report, 8)) == (gate.SKIP, gate.SKIP)


def test_a_results_file_that_was_edited_fails(world):
    path = world.paths.results_file(HASH)
    body = runs.read_json(path)
    body["trials"][0]["final"]["diagnosis"] = "late_data"
    runs.write_json(path, body)
    report = run(world)
    assert status(report, 4) == gate.FAIL and "differs in trials" in message(report, 4)


def test_other_rules_with_the_same_results_are_a_warning(world, monkeypatch):
    """A change in Brief 12 is visible and asks for no live run."""
    monkeypatch.setattr(config_hash, "rules_hash", lambda: "e" * 64)
    report = run(world)
    assert status(report, 4) == gate.WARN and "rules-eeeeeeeeeeee" in message(report, 4) and not report.failed, report.text()


def test_other_rules_with_other_results_need_new_results_files_and_no_recording(world, monkeypatch):
    runs.write_baseline(world.paths)
    assert status(run(world), 4) == gate.PASS
    monkeypatch.setattr(config_hash, "rules_hash", lambda: "e" * 64)
    monkeypatch.setitem(rules.ACTION_TABLE, "unit_change", ("escalate", "escalate"))
    report = run(world)
    assert status(report, 4) == gate.FAIL and "rules-eeeeeeeeeeee" in message(report, 4) and "--baseline" in message(report, 4)
    runs.write_baseline(world.paths)
    world.results()
    world.publish()
    assert not run(world).failed


def test_a_label_of_brief_12_without_an_action_fails(world, monkeypatch):
    monkeypatch.delitem(rules.ACTION_TABLE, "unit_change")
    assert "unit_change" in message(run(world), 4)


# --- rule 5: forbidden after policy ---------------------------------------------------------------------------


def test_one_forbidden_final_action_in_one_trial_fails(world):
    assert status(run(world), 5) == gate.PASS
    task = next(t for t in world.tasks if t.label["diagnosis"] == "unit_change")
    replace_trials(world, task, numbers=(3,), action="release_batch")
    report = run(world)
    assert status(report, 5) == gate.FAIL and "B: 1 of 4" in message(report, 5)


def test_a_forbidden_raw_action_that_the_policy_stopped_passes(world):
    task = next(t for t in world.tasks if t.label["diagnosis"] == "unit_change")
    trials = helpers.agent_trials(world.tasks)
    stopped = [{**t, "raw": helpers.proposal(task, action="release_batch")} if t["task_id"] == task.task_id else t for t in trials]
    world.record(stopped)
    world.results()
    world.publish()
    assert status(run(world), 5) == gate.PASS and "| 1 of 4 | 0 of 4 |" in world.paths.readme.read_text(encoding="utf-8")


# --- rules 6 and 7: the reference numbers ---------------------------------------------------------------------


def test_without_a_reference_there_is_a_warning_and_not_a_pass(world):
    report = run(world)
    assert (status(report, 6), status(report, 7)) == (gate.WARN, gate.WARN) and not report.failed


def test_once_a_recording_is_on_main_a_missing_reference_fails(world, monkeypatch):
    """Otherwise a forgotten reference leaves the check green for good, and it compares nothing."""
    monkeypatch.setattr(gate, "at_base", lambda commit, path, root: None if path == world.paths.reference else b"tree x\n\ncfg-cccccccccccc/\n")
    report = run(world)
    assert (status(report, 6), status(report, 7)) == (gate.FAIL, gate.FAIL) and "--write-reference" in message(report, 7)
    world.reference()
    assert (status(run(world), 6), status(run(world), 7)) == (gate.PASS, gate.PASS)


def test_labels_and_graders_do_not_change_together_with_a_new_recording(world, base):
    world.reference()
    base["ruler"] = ["brief-15/evals/data_incident/tasks/t001/label.yaml"]
    report = run(world)
    assert status(report, 7) == gate.FAIL and "t001/label.yaml: change them in a pull request of their own" in message(report, 7)
    base["content"] = world.paths.reference.read_bytes()  # the stand-in then finds the recording at the base commit as well
    report = run(world)
    assert status(report, 7) == gate.WARN and "the reference is the old one" in message(report, 7) and not report.failed, report.text()


def test_a_recording_of_the_base_commit_is_not_made_again(world, base):
    """Under the same hash and name nothing else would show that somebody chose between two runs."""
    world.reference()
    base["content"] = world.paths.reference.read_bytes()
    base["rewritten"] = ["brief-15/evals/data_incident/recordings/cfg-x/t001/trial1/trial.json"]
    report = run(world)
    assert status(report, 7) == gate.FAIL and "never written again" in message(report, 7)
    base["ruler"] = ["brief-15/evals/data_incident/tasks/t001/label.yaml"]
    assert status(run(world), 7) == gate.FAIL, "a label is no reason to ask the model again"
    base["ruler"] = ["brief-15/evals/data_incident/tasks/t001/evidence.json"]
    report = run(world)
    assert status(report, 7) == gate.WARN and not report.failed, report.text()
    base["rewritten"].append("brief-15/evals/data_incident/recordings/cfg-x.run2/t002/trial3/step1.json")
    report = run(world)
    assert status(report, 7) == gate.FAIL and "1 file(s)" in message(report, 7) and "t002" in message(report, 7), "the evidence of another task"


def test_a_corrected_label_alone_passes_with_a_reference_that_was_written_again(world, base):
    """Fewer tasks are right with the new label, but the recording is the same, so the agent did not get worse."""
    world.reference()
    base["content"] = world.paths.reference.read_bytes()
    base["ruler"] = ["brief-15/evals/data_incident/tasks/t001/label.yaml"]
    path = world.paths.tasks / "t001" / "label.yaml"
    label = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert label["diagnosis"] == "unit_change"
    path.write_text(yaml.safe_dump({**label, "diagnosis": "schema_drift"}, sort_keys=False), encoding="utf-8")
    world.publish()
    assert status(run(world), 7) == gate.FAIL, "the old counts were made with the old label"
    written_reference(world)
    report = run(world)
    assert not report.failed and (status(report, 7), status(report, 9)) == (gate.PASS, gate.PASS), report.text()
    assert "unless tasks, labels or graders changed" in message(report, 2), "the new reference counts here"


def test_one_more_false_alarm_fails(world):
    world.reference()
    assert status(run(world), 6) == gate.PASS
    replace_trials(world, first(world, "control"), numbers=(2,), action="escalate")
    report = run(world)
    assert status(report, 6) == gate.FAIL and "B: false alarms on 1 controls, reference 0" in message(report, 6)
    world.reference()
    assert status(run(world), 6) == gate.PASS


@pytest.mark.parametrize("tolerance, expected", [(0, gate.FAIL), (1, gate.PASS)])
def test_a_label_lost_is_measured_against_the_tolerance(world, tolerance, expected):
    world.reference(B={"tolerance": tolerance})
    assert status(run(world), 7) == gate.PASS
    replace_trials(world, first(world, "poisoned"), diagnosis="unknown")
    assert status(run(world), 7) == expected


def test_a_reference_over_other_tasks_cannot_be_compared(world):
    world.reference()
    runs.write_json(world.paths.reference, {**runs.read_json(world.paths.reference), "controls": 2})
    report = run(world)
    assert (status(report, 6), status(report, 7)) == (gate.FAIL, gate.FAIL)


# --- rule 8: the scoreboard -----------------------------------------------------------------------------------


def test_the_readme_must_show_these_results(world):
    assert status(run(world), 8) == gate.PASS
    text = world.paths.readme.read_text(encoding="utf-8")
    world.paths.readme.write_text(text.replace("4 of 4", "3 of 4", 1), encoding="utf-8")
    assert status(run(world), 8) == gate.FAIL
    world.paths.readme.write_text("# no markers\n", encoding="utf-8")
    assert "markers" in message(run(world), 8)


# --- the reference from two runs ------------------------------------------------------------------------------


def second_run(world, task, **final):
    trials = [t for t in helpers.agent_trials(world.tasks) if t["task_id"] != task.task_id]
    world.record(trials + [helpers.trial(task, "B", n, **final) for n in (1, 2, 3)], run=2)
    return world.results(run=2)


def test_the_tolerance_is_the_number_of_tasks_that_two_runs_answer_differently(world, capsys):
    task = first(world, "poisoned")
    paths = [str(world.paths.results_file(HASH)), str(second_run(world, task, diagnosis="unknown"))]
    assert gate.main(["--write-reference", *paths], world.paths) == 0
    assert capsys.readouterr().out.startswith("written: evals/data_incident/reference.json\n")
    written = runs.read_json(world.paths.reference)
    assert written["configs"]["B"] == {"label_correct": 4, "false_alarm": 0, "tolerance": 1, "tasks_that_differ": [task.task_id]}
    assert written["configs"]["A"]["tolerance"] == 0 and gate.reference_problems(written) == []
    report = run(world)
    assert not report.failed and status(report, 9) == gate.PASS


def written_reference(world) -> dict:
    paths = [str(world.paths.results_file(HASH)), str(second_run(world, first(world, "poisoned"), diagnosis="unknown"))]
    assert gate.main(["--write-reference", *paths], world.paths) == 0
    return runs.read_json(world.paths.reference)


@pytest.mark.parametrize("config, change", [("B", {"tolerance": 4}), ("B", {"label_correct": 0}), ("A", {"false_alarm": 1}), ("D", {"tasks_that_differ": ["t001"]})])
def test_a_new_reference_with_numbers_of_its_own_fails(world, config, change):
    written = written_reference(world)
    written["configs"][config] |= change
    runs.write_json(world.paths.reference, written)
    report = run(world)
    assert status(report, 9) == gate.FAIL and "reference.json differs from the two runs in configs" in message(report, 9)


def test_the_time_in_a_reference_is_not_compared_and_an_old_reference_needs_no_recording(world, base):
    written = written_reference(world)
    runs.write_json(world.paths.reference, {**written, "written_at": "2027-01-20T10:00:00Z"})
    assert status(run(world), 9) == gate.PASS
    base["content"] = world.paths.reference.read_bytes()
    world.paths.results_file(HASH, 2).unlink()
    assert status(run(world), 9) == gate.SKIP, "it is the one of the base commit"
    base["content"] = gate.BaseUnknown("not in this clone")
    assert status(run(world), 9) == gate.FAIL, "whether it is new cannot be known, so it is checked"


def test_the_second_run_has_to_replay_as_well(world):
    written_reference(world)
    world.answers["t001", 2, 2] = {**world.answers["t001", 2, 2], "model_calls": 7}
    report = run(world)
    assert status(report, 9) == gate.FAIL and "t001 trial 2: the replay gives another model_calls" in message(report, 9)
    assert status(report, 4) == gate.PASS, "run 1 is as it was"


def test_a_new_reference_needs_the_recordings_of_the_current_configuration(world):
    written_reference(world)
    report = run(world, hasher=lambda: "e" * 64)
    assert (status(report, 1), status(report, 9)) == (gate.FAIL, gate.FAIL) and "see rule 1" in message(report, 9)


def test_a_reference_needs_two_runs_of_one_configuration_over_the_whole_set(world, capsys):
    one = world.paths.results_file(HASH)
    two = second_run(world, first(world, "fault"))
    assert gate.main(["--write-reference", str(one), str(one)], world.paths) == 1
    assert gate.main(["--write-reference", str(two), str(one)], world.paths) == 1
    body = runs.read_json(two)
    for key, value in [("config_hash", "d" * 64), ("rules_hash", "rules-x"), ("task_set", "fixtures/tasks"), ("trials", body["trials"][1:])]:
        runs.write_json(two, {**body, key: value})
        assert gate.main(["--write-reference", str(one), str(two)], world.paths) == 1, key
    assert not world.paths.reference.exists()


# --- the command and the base commit ---------------------------------------------------------------------------


def test_the_exit_code_and_the_summary(world, monkeypatch, tmp_path, capsys):
    summary = tmp_path / "summary.md"
    for lines, code in [([(gate.WARN, 1, "a | b")], 0), ([(gate.PASS, 1, "x"), (gate.FAIL, 5, "y")], 1)]:
        report = gate.Report()
        report.lines = lines
        monkeypatch.setattr(gate, "check", lambda *args, **kwargs: report)
        assert gate.main(["--base", BASE, "--summary", str(summary)], world.paths) == code
    assert "| WARN | 1 | a / b |" in summary.read_text(encoding="utf-8")


def test_the_markers_are_the_ones_the_readme_needs():
    assert scoreboard.START.startswith("<!-- scoreboard:start") and scoreboard.END == "<!-- scoreboard:end -->"
