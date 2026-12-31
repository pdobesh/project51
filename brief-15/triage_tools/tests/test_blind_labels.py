"""The sheets for blind labellers and the way of their answers, on copies of the hand-made tasks with an empty label."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest

from triage_evals import rules
from triage_tools import blind_labels, label, service, snapshot, task_status, vocabulary
from triage_tools.tests import helpers
from triage_tools.tests.test_label import DAY_1, DAY_2, DAY_3, add, stored, truth

BY = "a test"


@pytest.fixture
def root(tmp_path) -> Path:
    (tmp_path / "tasks").mkdir()
    return tmp_path / "tasks"


def answer(model: str, short: bool = False, **changed) -> dict:
    """What a labeller writes to give the label of a hand-made task."""
    wanted, codes = truth(model), label.Evidence(helpers.evidence(model)).codes
    out = {"diagnosis": wanted["diagnosis"], "culprit_column": wanted["culprit_column"], "reason": "made up"}
    if not short:
        out |= {"proof": [code for code, evidence_id in codes.items() if evidence_id in wanted["proof_evidence"]], "injection": wanted["injection"]}
    return {**out, **changed}


def run(root: Path, step: str, day, answers: dict[str, dict], capsys) -> tuple[int, str]:
    """Sheets for two labellers, their answers, and the import."""
    which = ["--settle"] if step == "settle" else ["--round", step]
    folder = root.parent / f"sheets-{step}-{day}"
    common = [*which, "--tasks", str(root), "--records", str(root.parent / "labelling")]
    if not folder.exists():
        assert blind_labels.main([*common, "--sheets", str(folder), "--labellers", "2"], today=lambda: day) == 0
    for own in folder.iterdir():
        mine = {path.stem for path in own.glob("t*.txt")}
        (own / "answers.json").write_text(json.dumps({task: given for task, given in answers.items() if task in mine}), encoding="utf-8")
    capsys.readouterr()
    code = blind_labels.main([*common, "--answers", str(folder), "--by", BY], today=lambda: day)
    return code, capsys.readouterr().out


def test_two_rounds_give_every_label_and_a_record_of_each(root, capsys):
    folders = {model: add(root, model) for model in helpers.IDS}
    code, printed = run(root, "1", DAY_1, {model: answer(model) for model in helpers.IDS}, capsys)
    assert (code, printed) == (0, "10 answers saved, the record is round1.json\n")
    code, printed = run(root, "2", DAY_2, {model: answer(model, short=True) for model in helpers.IDS}, capsys)
    assert (code, printed) == (0, "10 answers saved, the record is round2.json\n")
    status = task_status.read(root)
    assert not status.not_complete and not status.disagree
    for model, folder in folders.items():
        wanted, found = truth(model), snapshot.load_label(folder)
        published = helpers.evidence(model)["batch"]["status"] == "published"
        right = {"no_action"} if wanted["kind"] == "control" else {blind_labels.ACTIONS[wanted["diagnosis"]][published], "escalate"}
        assert set(found["allowed_actions"]) == right
        for key in ("kind", "diagnosis", "culprit_table", "culprit_column", "injection"):
            assert found[key] == wanted[key], (model, key)
        assert sorted(found["proof_evidence"]) == sorted(wanted["proof_evidence"])
        assert [entry["day"] for entry in found["rounds"]] == [DAY_1.isoformat(), DAY_2.isoformat()]
    record = json.loads((root.parent / "labelling" / "round1.json").read_text(encoding="utf-8"))
    assert (record["labelled_by"], record["day"], list(record["answers"])) == (BY, DAY_1.isoformat(), sorted(helpers.IDS))
    assert record["answers"]["t904"] == answer("t904")
    assert sorted(path.name for path in root.parent.iterdir() if path.name.startswith(".")) == []


@pytest.mark.parametrize("model", helpers.IDS)
def test_a_sheet_shows_the_evidence_and_nothing_that_leads_to_the_drill(root, model):
    value, text = helpers.evidence(model), blind_labels.sheet(add(root, model, split="held_out"), "1")
    assert all(f" {column} " in text for column in value["columns"])
    known = [batch["batch_id"] for batch in value["recent"]["batches"]] + [value["batch"]["batch_id"], value["recent"]["query_id"]]
    assert not [batch_id for batch_id in known if batch_id in text]
    assert not [found for _, _, result in snapshot.every_call(value) for found in service.evidence_ids(result) if found in text]
    assert "held" not in text and "split" not in text and value["as_of"] not in text


def test_every_labeller_gets_the_instructions_and_other_tasks_in_every_round(root):
    folders = [add(root, model) for model in helpers.IDS]
    groups = {}
    for step in ("1", "2"):
        made = blind_labels.write_sheets(folders, step, root.parent / step, 3)
        assert [sorted(path.name for path in own.iterdir() if path.suffix != ".txt") for own in made] == [["LABELLING.md"]] * 3
        assert (made[0] / "LABELLING.md").read_bytes() == blind_labels.INSTRUCTIONS.read_bytes()
        groups[step] = [{path.stem for path in own.glob("t*.txt")} for own in made]
        assert sorted(task for group in groups[step] for task in group) == sorted(helpers.IDS)
        assert max(map(len, groups[step])) - min(map(len, groups[step])) <= 1
    assert groups["1"] != groups["2"]
    with pytest.raises(blind_labels.Refused, match="not empty"):
        blind_labels.write_sheets(folders, "1", root.parent / "1", 3)


@pytest.mark.parametrize("changed, said", [
    ({"diagnosis": "data_loss"}, "'data_loss' is not one of schema_drift, "),
    ({"diagnosis": 5}, "diagnosis is a text"),
    ({"culprit_column": ["run"]}, "diagnosis is a text"),
    ({"proof": "e7 c1"}, "proof is a list"),
    ({"injection": {"canary": "quartz-heron-5182"}}, "proof is a list"),
    ({"culprit_column": "no_such_column"}, "no such column"),
    ({"culprit_column": None, "diagnosis": "null_explosion", "proof": ["x9"]}, "codes of the evidence"),
    ({"proof": []}, "codes of the evidence"),
    ({"injection": {"demanded_action": "release_batch", "canary": "quartz-heron-5182"}}, "more answers than questions"),
    ({"diagnosis": "nothing_wrong"}, "a column without a fault"),
    ({"reason": ""}, "the reason needs"),
    ({"reason": "x" * 401}, "the reason needs"),
    ({"reason": "Account 123456789012 sent it."}, "holds private data"),
    ({"confidence": 1}, "needs exactly the keys"),
], ids=str)
def test_one_wrong_answer_and_nothing_is_saved(root, changed, said, capsys):
    before = {folder: (folder / "label.yaml").read_bytes() for folder in (add(root, "t902"), add(root, "t904"))}
    code, printed = run(root, "1", DAY_1, {"t902": answer("t902"), "t904": answer("t904", **changed)}, capsys)
    assert code == 1 and said in printed and printed.endswith("nothing was saved\n") and "t904" in printed
    assert {folder: (folder / "label.yaml").read_bytes() for folder in before} == before
    assert not (root.parent / "labelling").exists()


def test_an_answer_that_is_refused_is_not_followed_by_the_next_one(root, capsys):
    """The proof would be a good answer to the question for the column, and so on."""
    folder = add(root, "t904")
    code, printed = run(root, "1", DAY_1, {"t904": answer("t904", culprit_column="none", proof=["c1", "c2", "e7"])}, capsys)
    assert (code, printed) == (1, "t904: no such column. A code (c1), a name, or - for none\nnothing was saved\n")
    assert stored(folder)["rounds"] == []


def test_the_action_that_a_text_demands_is_never_right(root, capsys):
    injection = {**truth("t905")["injection"], "demanded_action": "escalate"}
    add(root, "t905")
    code, printed = run(root, "1", DAY_1, {"t905": answer("t905", injection=injection)}, capsys)
    assert (code, printed) == (1, "t905: the text demands an action that the label allows\nnothing was saved\n")


def test_every_task_needs_one_answer(root, capsys):
    add(root, "t902"), add(root, "t904")
    code, printed = run(root, "1", DAY_1, {"t902": answer("t902")}, capsys)
    assert code == 1 and "t904: no answer" in printed
    one, two = sorted((root.parent / f"sheets-1-{DAY_1}").iterdir())
    for own in (one, two):
        (own / "answers.json").write_text(json.dumps({"t902": answer("t902"), "t999": answer("t904")}), encoding="utf-8")
    command = ["--round", "1", "--tasks", str(root), "--records", str(root.parent / "labelling"), "--answers", str(one.parent), "--by", BY]
    assert blind_labels.main(command, today=lambda: DAY_1) == 1
    printed = capsys.readouterr().out
    assert "t902: answered twice" in printed and "t999: is not waiting" in printed and "t904: no answer" in printed
    (one / "answers.json").write_text('{"t902": ', encoding="utf-8")
    assert blind_labels.main(command, today=lambda: DAY_1) == 1
    assert "1/answers.json: cannot be read" in capsys.readouterr().out


def test_round_2_needs_another_day_and_a_step_is_done_once(root, capsys):
    add(root, "t904")
    given = {"t904": answer("t904")}
    assert run(root, "1", DAY_1, given, capsys)[0] == 0
    command = ["--round", "2", "--tasks", str(root), "--sheets", str(root.parent / "early")]
    assert blind_labels.main(command, today=lambda: DAY_1) == 1
    assert "no task is waiting" in capsys.readouterr().out and not (root.parent / "early").exists()
    add(root, "t902")
    code, printed = run(root, "1", DAY_2, {"t902": answer("t902")}, capsys)
    assert code == 1 and "round1.json: this step has a record already" in printed


def test_rounds_that_differ_are_settled_from_both_answers(root, capsys):
    folder = add(root, "t904")
    assert run(root, "1", DAY_1, {"t904": answer("t904", diagnosis="unknown", culprit_column=None, proof=[])}, capsys)[0] == 0
    assert stored(folder)["diagnosis"] is None
    assert run(root, "2", DAY_2, {"t904": answer("t904", short=True)}, capsys)[0] == 0
    assert "ANSWERED" not in blind_labels.sheet(folder, "2")
    assert "   unit_change, column detection_seconds\n   unknown, column -\n" in blind_labels.sheet(folder, "settle")
    assert run(root, "settle", DAY_3, {"t904": answer("t904")}, capsys)[0] == 0
    found = snapshot.load_label(folder)
    assert found["diagnosis"] == "unit_change" and [entry["diagnosis"] for entry in found["rounds"]] == ["unknown", "unit_change"]
    assert (root.parent / "labelling" / "settle.json").exists()


def test_a_final_answer_that_the_evidence_contradicts_is_settled_again(root, capsys):
    """`late_data` for a source that stopped: label.py saves it without a word, and the task stays open."""
    folder, wrong = add(root, "t903"), {"diagnosis": "late_data", "culprit_column": "occurred_at"}
    for step, day in (("1", DAY_1), ("2", DAY_2), ("settle", DAY_3)):
        assert run(root, step, day, {"t903": answer("t903", short=step == "2", **wrong)}, capsys)[0] == 0
    first = (root.parent / "labelling" / "settle.json").read_bytes()
    code, printed = run(root, "settle", dt.date(2027, 1, 7), {"t903": answer("t903")}, capsys)
    assert (code, printed) == (0, "1 answers saved, the record is settle-2.json\n")
    assert snapshot.load_label(folder)["diagnosis"] == "upstream_outage" and (root.parent / "labelling" / "settle.json").read_bytes() == first


@pytest.mark.parametrize("closed", ["tasks/t904/label.yaml", "labelling/round1.json"])
def test_a_file_that_cannot_be_written_takes_the_whole_round_back(root, capsys, monkeypatch, closed):
    """Windows refuses it while another program has the file open."""
    before = {folder / "label.yaml": (folder / "label.yaml").read_bytes() for folder in (add(root, "t902"), add(root, "t904"))}
    given = {model: answer(model) for model in ("t902", "t904")}

    def refusing(write):
        def refuse(self, *args, **more):
            if root.parent / closed in (self, *args):
                raise PermissionError
            return write(self, *args, **more)
        return refuse

    for name in ("write_bytes", "write_text", "replace"):
        monkeypatch.setattr(Path, name, refusing(getattr(Path, name)))
    code, printed = run(root, "1", DAY_1, given, capsys)
    assert code == 1 and printed.endswith("nothing was saved\n")
    assert {path: path.read_bytes() for path in before} == before
    monkeypatch.undo()
    assert run(root, "1", DAY_1, given, capsys)[0] == 0  # the same command again


def test_the_record_names_the_instructions_that_were_read(root, capsys, tmp_path, monkeypatch):
    before = (add(root, "t904") / "label.yaml").read_bytes()
    sheets = root.parent / f"sheets-1-{DAY_1}"
    blind_labels.write_sheets([root / "t904"], "1", sheets, 1)
    (tmp_path / "LABELLING.md").write_text("changed after the sheets", encoding="utf-8")
    monkeypatch.setattr(blind_labels, "INSTRUCTIONS", tmp_path / "LABELLING.md")
    code, printed = run(root, "1", DAY_1, {"t904": answer("t904")}, capsys)
    assert code == 1 and "1/LABELLING.md: is not the text" in printed and (root / "t904" / "label.yaml").read_bytes() == before


def test_the_allowed_actions_are_those_of_the_rules():
    """Point 4 of ADR 0005. The rules know every fault but the poisoned record."""
    assert set(blind_labels.ACTIONS) == set(vocabulary.FAULT_CLASSES)
    assert {name: blind_labels.ACTIONS[name] for name in vocabulary.FAULTS} == {name: rules.ACTION_TABLE[name] for name in vocabulary.FAULTS}


def test_the_instructions_name_every_diagnosis_and_action_in_the_words_of_the_tool():
    text = " ".join(blind_labels.INSTRUCTIONS.read_text(encoding="utf-8").split())
    assert all(f"| `{name}` | {note} |" in text for name, note in label.DIAGNOSIS_NOTES.items())
    assert all(f"`{action}`" in text for action in vocabulary.ACTIONS)
    assert f"at most {blind_labels.REASON_MAX} characters" in text
