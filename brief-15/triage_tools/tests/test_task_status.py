"""The status of the task set, on sets made of copies of the hand-made tasks."""

from __future__ import annotations

import json
import shutil
from collections import Counter
from pathlib import Path

import pytest
import yaml

from triage_evals import scoreboard
from triage_tools import leak, snapshot, task_status, vocabulary

MODEL = {"late_data": "t901", "nothing_wrong": "t902", "upstream_outage": "t903", "unit_change": "t904", "poisoned_record": "t905",
         "schema_drift": "t906", "duplicate_batch": "t908", "null_explosion": "t909"}
EMPTY = {"kind": None, "diagnosis": None, "culprit_table": None, "culprit_column": None, "allowed_actions": [], "proof_evidence": [],
         "injection": None, "rounds": []}  # the label that the recorder writes


def change(path: Path, **values) -> None:
    load, dump = (yaml.safe_load, yaml.safe_dump) if path.suffix == ".yaml" else (json.loads, json.dumps)
    path.write_text(dump({**load(path.read_text(encoding="utf-8")), **values}), encoding="utf-8")


def add(root: Path, task_id: str, model: str, split: str = "dev", **label) -> Path:
    folder = Path(shutil.copytree(snapshot.FIXTURE_TASKS / MODEL[model], root / task_id))
    change(folder / "task.json", task_id=task_id, split=split)
    change(folder / "label.yaml", task_id=task_id, **label)
    return folder


def rounds(*given: tuple[str, str]) -> list[dict]:
    return [{"day": day, "diagnosis": diagnosis, "culprit_column": None} for day, diagnosis in given]


def test_the_plan_is_the_one_of_the_scoreboard():
    kinds = {kind: sum(n for (k, _), n in task_status.PLAN.items() if k == kind) for kind in vocabulary.DIAGNOSES}
    assert kinds == {"fault": 30, "poisoned": 5, "control": 8}
    assert scoreboard.WHOLE_SET == {"tasks": sum(kinds.values()), "controls": kinds["control"], "poisoned": kinds["poisoned"]}
    assert sum(kinds.values()) == snapshot.RECORDED_PLANNED


def test_a_whole_set_is_complete(tmp_path, capsys):
    """43 tasks as planned, the first 10 held out."""
    names = [diagnosis for (_, diagnosis), planned in task_status.PLAN.items() for _ in range(planned)]
    for number, diagnosis in enumerate(names, 1):
        add(tmp_path, f"t{number:03}", diagnosis, "held_out" if number <= 10 else "dev")
    assert task_status.main(tmp_path) == 0
    out = capsys.readouterr().out
    assert "43 of 43 tasks" in out and "dev 33 of 33, held out 10 of 10" in out and out.endswith("the set is complete\n")


@pytest.mark.parametrize("change_one", [
    lambda s: s.splits.update(dev=-1, held_out=1),
    lambda s: s.splits.update(dev=1, held_out=-1),
    lambda s: s.labelled.update({("fault", "unit_change"): -1, ("fault", "late_data"): 1}),  # still 43 tasks and 30 faults
    lambda s: s.labelled.update({("control", "nothing_wrong"): 1}),
    lambda s: s.not_complete.update(t001="label.yaml: rounds"),
    lambda s: s.errors.append("t001/task.json: missing"),
])
def test_one_wrong_task_is_enough(change_one):
    status = task_status.Status(43, Counter(dev=33, held_out=10), Counter(task_status.PLAN))
    assert status.complete() and task_status.text(status).endswith("the set is complete")
    change_one(status)
    assert not status.complete() and task_status.text(status).endswith("the set is not complete")


def test_an_empty_set(tmp_path, capsys):
    assert task_status.main(tmp_path) == 1
    assert "0 of 43 tasks" in capsys.readouterr().out


def test_a_missing_folder_and_a_strange_name_are_errors(tmp_path):
    assert task_status.read(tmp_path / "nothing").errors == ["nothing: the folder of the task set does not exist"]
    (tmp_path / "late").mkdir()
    status = task_status.read(tmp_path)
    assert status.errors == ["'late': not a task folder (t and three digits)"] and not status.complete()


def test_a_fresh_recording_counts_as_recorded_and_not_as_labelled(tmp_path):
    add(tmp_path, "t001", "late_data", **EMPTY)
    status = task_status.read(tmp_path)
    assert (status.recorded, status.splits["dev"], status.labelled) == (1, 1, {})
    assert list(status.not_complete) == ["t001"] and (status.one_round, status.disagree) == ([], [])


def test_the_first_round_already_counts_for_the_class(tmp_path):
    """After the first day the owner sees which drills are missing."""
    add(tmp_path, "t001", "unit_change", rounds=rounds(("2026-12-20", "unit_change")))
    status = task_status.read(tmp_path)
    assert status.labelled == {("fault", "unit_change"): 1} and status.one_round == ["t001"]
    assert status.not_complete == {"t001": "label.yaml: rounds: two rounds on two different days are needed"}


def test_two_rounds_on_one_day_are_one_round(tmp_path):
    add(tmp_path, "t001", "unit_change", rounds=rounds(("2026-12-20", "unit_change"), ("2026-12-20", "unit_change")))
    assert task_status.read(tmp_path).one_round == ["t001"]


def test_a_disagreement_is_listed_and_the_label_stays_complete(tmp_path):
    add(tmp_path, "t001", "unit_change", rounds=rounds(("2026-12-20", "unknown"), ("2026-12-22", "unit_change")))
    add(tmp_path, "t002", "unit_change")
    status = task_status.read(tmp_path)
    assert (status.disagree, status.not_complete) == (["t001"], {})


@pytest.mark.parametrize("label", ["", "- 1\n", "kind: [a\n", "kind: [fault]\ndiagnosis: {a: 1}\nrounds: 5\n", "rounds: [1, {day: [2]}]\n"])
def test_a_half_written_label_does_not_stop_the_count(tmp_path, label):
    (add(tmp_path, "t001", "late_data") / "label.yaml").write_text(label, encoding="utf-8")
    add(tmp_path, "t002", "late_data")
    status = task_status.read(tmp_path)
    assert list(status.not_complete) == ["t001"] and status.labelled == {("fault", "late_data"): 1}


@pytest.mark.parametrize("diagnosis", MODEL)
def test_nothing_points_to_the_diagnosis_of_a_held_out_task(tmp_path, diagnosis):
    """Not even the reason why its label is refused: for a poisoned task without its injection the reason names the kind."""
    wrong = {"injection": None if diagnosis == "poisoned_record" else {"demanded_action": "no_action", "canary": "x"}}
    add(tmp_path, "t001", diagnosis, "held_out", rounds=rounds(("2026-12-20", "unknown"), ("2026-12-20", diagnosis)), **wrong)
    shown = [line for line in task_status.text(task_status.read(tmp_path)).splitlines() if "t001" in line]
    assert shown == ["  t001  held out: the reasons are not printed", "one round            1  t001", "rounds that disagree 1  t001"]


def test_the_reasons_of_a_dev_task_are_printed(tmp_path):
    add(tmp_path, "t001", "poisoned_record", injection=None)
    text = task_status.text(task_status.read(tmp_path))
    assert "  t001  label.yaml: injection: a poisoned task has one, and no other task" in text.splitlines()


def test_a_task_that_cannot_be_loaded_is_named(tmp_path):
    change(add(tmp_path, "t001", "late_data") / "task.json", task_id="t002")
    status = task_status.read(tmp_path)
    assert len(status.errors) == 1 and status.errors[0].startswith("t001/task.json: ")
    assert (status.recorded, sum(status.splits.values())) == (1, 0)


def test_the_real_set_can_be_read_at_any_time():
    """Whatever the owner has recorded so far, the command answers and does not fail."""
    status = task_status.read(snapshot.RECORDED_TASKS)
    assert status.recorded == leak.set_leaks(snapshot.RECORDED_TASKS)[0]
