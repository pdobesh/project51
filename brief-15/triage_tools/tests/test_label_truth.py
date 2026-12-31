"""The final labels against what the drills put into the batches."""

from __future__ import annotations

import json

import pytest

from triage_tools import label_truth, record_drills
from triage_tools.tests import helpers
from triage_tools.tests.test_blind_labels import answer, run
from triage_tools.tests.test_label import DAY_1, DAY_2, add, truth
from triage_tools.tests.test_record_drills import Drills

MODELS = ("t902", "t904", "t905")


@pytest.fixture
def root(tmp_path):
    (tmp_path / "tasks").mkdir()
    return tmp_path / "tasks"


def drills_say(monkeypatch, **changed) -> None:
    right = {helpers.evidence(model)["batch"]["batch_id"]: changed.get(model, truth(model)["diagnosis"]) for model in MODELS}
    monkeypatch.setattr(label_truth, "put_in", lambda brief, left_out: right)


def test_the_count_and_every_difference_and_no_changed_label(root, monkeypatch, capsys):
    folders = [add(root, model) for model in MODELS]
    records = root.parent / "labelling"
    command = ["--tasks", str(root), "--records", str(records)]
    drills_say(monkeypatch, t904="late_data")
    for step, day, short in (("1", DAY_1, False), ("2", DAY_2, True)):
        assert label_truth.main(command) == 1 and "a label is not final yet" in capsys.readouterr().out
        assert not (records / "drills.json").exists()
        assert run(root, step, day, {model: answer(model, short=short) for model in MODELS}, capsys)[0] == 0
    before = [(folder / "label.yaml").read_bytes() for folder in folders]
    assert label_truth.main(command) == 0
    assert capsys.readouterr().out == "2 of 3 labels name what the drill put into the batch\n  t904: label unit_change, drill late_data\n"
    assert json.loads((records / "drills.json").read_text(encoding="utf-8")) == {
        "schema_version": 1, "tasks": 3, "same": 2, "different": {"t904": {"label": "unit_change", "drill": "late_data"}}}
    assert [(folder / "label.yaml").read_bytes() for folder in folders] == before
    monkeypatch.setattr(label_truth, "put_in", lambda brief, left_out: {})
    assert label_truth.main(command) == 1 and "a task has no drill" in capsys.readouterr().out


def test_what_is_right_comes_from_the_runs_that_have_a_place(tmp_path):
    drills = Drills(tmp_path / "brief-12")
    made = drills.all()
    found = label_truth.put_in(drills.root, tmp_path / "left-out.yaml")
    assert len(found) == 43
    for cls, batches in made.items():
        right = "nothing_wrong" if cls == record_drills.CONTROL else cls
        assert {found[batch] for batch in batches if batch in found} == {right}
