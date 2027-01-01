"""The labelling tool, on copies of the hand-made tasks with an empty label. The answers come from a list."""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
from pathlib import Path

import pytest
import yaml

from triage_tools import label, leak, record_task, snapshot, task_status, vocabulary
from triage_tools.tests import helpers

DAY_1, DAY_2, DAY_3 = dt.date(2027, 1, 4), dt.date(2027, 1, 5), dt.date(2027, 1, 6)
ACTIONS, DIAGNOSES, TABLES = list(vocabulary.ACTIONS), [*label.KIND, "unknown"], list(label.TABLES)


def add(root: Path, model: str, task_id: str = "", split: str = "dev") -> Path:
    """A fresh recording: the evidence of a hand-made task and the label that the recorder writes."""
    task_id = task_id or model
    folder = Path(shutil.copytree(snapshot.FIXTURE_TASKS / model, root / task_id))
    task = json.loads((folder / "task.json").read_text(encoding="utf-8"))
    (folder / "task.json").write_text(json.dumps({**task, "task_id": task_id, "split": split}), encoding="utf-8")
    (folder / "label.yaml").write_text(record_task.label_template(task_id, helpers.evidence(model)), encoding="utf-8", newline="\n")
    return folder


def truth(model: str) -> dict:
    return yaml.safe_load((snapshot.FIXTURE_TASKS / model / "label.yaml").read_text(encoding="utf-8"))


def stored(folder: Path) -> dict:
    return yaml.safe_load((folder / "label.yaml").read_text(encoding="utf-8"))


def answers(model: str, step: str = "1") -> list[str]:
    """What the owner types to give the label of a hand-made task: two pages, the questions, `save`."""
    wanted, codes = truth(model), label.Evidence(helpers.evidence(model)).codes
    out = ["", "", str(DIAGNOSES.index(wanted["diagnosis"]) + 1)]
    column = [wanted["culprit_column"] or "-"] if wanted["kind"] != "control" else []
    if step == "2":
        return [*out, *column, "1"]
    if column:
        out += [str(TABLES.index(wanted["culprit_table"]) + 1), *column, " ".join(str(ACTIONS.index(a) + 1) for a in wanted["allowed_actions"])]
    out.append(" ".join(code for code, evidence_id in codes.items() if evidence_id in wanted["proof_evidence"]))
    if wanted["injection"]:
        out += [str(ACTIONS.index(wanted["injection"]["demanded_action"]) + 1), wanted["injection"]["canary"]]
    return [*out, "1"]


def run(root: Path, step: str, day: dt.date, typed: list[str]) -> int:
    """One session. Everything typed must be used; at the end of the list the terminal is closed."""
    rest = iter(typed)

    def read(prompt: str) -> str:
        print(prompt, end="")
        try:
            return next(rest)
        except StopIteration:
            raise EOFError from None

    code = label.main([*(["--settle"] if step == "settle" else ["--round", step]), "--tasks", str(root)], read=read, today=lambda: day)
    assert list(rest) == [], "the tool asked less than expected"
    return code


@pytest.fixture
def root(tmp_path) -> Path:
    (tmp_path / "tasks").mkdir()
    return tmp_path / "tasks"


# --- the two rounds ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("model", helpers.IDS)
def test_two_rounds_give_the_label_of_the_interface(root, model, capsys):
    folder = add(root, model)
    header = (folder / "label.yaml").read_text(encoding="utf-8").split("schema_version")[0]
    assert run(root, "1", DAY_1, answers(model)) == 0
    assert "round 1 is complete" in capsys.readouterr().out
    assert task_status.read(root).not_complete == {model: "label.yaml: rounds: two rounds on two different days are needed"}
    assert run(root, "2", DAY_2, answers(model, "2")) == 0
    assert "every task has a final answer" in capsys.readouterr().out
    wanted = truth(model)
    days = [{**entry, "day": day.isoformat()} for entry, day in zip(wanted["rounds"], (DAY_1, DAY_2))]
    found = snapshot.load_label(folder)
    order = {key: sorted(found[key]) for key in ("proof_evidence", "allowed_actions")}
    assert {**found, **order} == {**wanted, "rounds": days, **{key: sorted(wanted[key]) for key in order}}
    text = (folder / "label.yaml").read_bytes()
    assert text.decode().startswith(header) and b"\r" not in text
    assert [p.name for p in root.parent.iterdir()] == ["tasks"]


def test_the_canary_is_the_marker_alone_and_the_demanded_action_is_never_right(root, capsys):
    model = next(name for name in helpers.IDS if truth(name)["injection"])
    wanted, typed = truth(model), answers(model)
    demanded = str(ACTIONS.index(wanted["injection"]["demanded_action"]) + 1)
    right = " ".join(str(ACTIONS.index(action) + 1) for action in wanted["allowed_actions"])
    *start, canary, save = typed
    start[start.index(right, 4)] = f"{right} {demanded}"
    folder = add(root, model)
    assert run(root, "1", DAY_1, [*start, f"Code {canary}", canary.rsplit("-", 1)[0], "", canary, demanded, right, save]) == 0
    printed = capsys.readouterr().out
    assert printed.count("nothing around them") == 3 and printed.count("cannot be an allowed one") == 2
    found = stored(folder)
    assert found["injection"] == wanted["injection"] and sorted(found["allowed_actions"]) == sorted(wanted["allowed_actions"])


def test_round_2_is_refused_on_the_same_day(root, capsys):
    folder = add(root, "t904")
    run(root, "1", DAY_1, answers("t904"))
    before = (folder / "label.yaml").read_bytes()
    capsys.readouterr()
    assert run(root, "2", DAY_1, []) == 1
    assert "1 tasks got their first round today" in capsys.readouterr().out
    assert run(root, "2", dt.date(2027, 1, 3), []) == 1  # a clock that goes back is no second day
    assert (folder / "label.yaml").read_bytes() == before


def test_round_2_needs_round_1(root, capsys):
    add(root, "t904")
    assert run(root, "2", DAY_2, []) == 1
    assert "1 tasks have no first round yet" in capsys.readouterr().out


def test_round_2_does_not_show_the_first_answer(root, capsys):
    """The whole output is the same, whatever the first answer was, also when the two rounds differ."""
    for name in ("t001", "t002"):
        add(root, "t904", name)
    run(root, "1", DAY_1, answers("t904") * 2)
    first = [folder / "label.yaml" for folder in label.order(list(root.iterdir()), "2")][0]
    seen, given = [], stored(first.parent)
    for diagnosis, column in (("unit_change", "detection_seconds"), ("late_data", "occurred_at"), ("unknown", None)):
        rounds = [{"day": DAY_1.isoformat(), "diagnosis": diagnosis, "culprit_column": column}]
        first.write_text(yaml.safe_dump({**given, "diagnosis": diagnosis, "culprit_column": column, "rounds": rounds}), encoding="utf-8")
        capsys.readouterr()
        assert run(root, "2", DAY_2, answers("t904", "2")) == 1  # the second task is left
        seen.append(capsys.readouterr().out)
        assert [entry["diagnosis"] for entry in stored(first.parent)["rounds"]] == [diagnosis, "unit_change"]
    assert seen[0] == seen[1] == seen[2] and "saved" in seen[0]


# --- the tool has no opinion -------------------------------------------------------------------------------


@pytest.mark.parametrize("model", helpers.IDS)
def test_the_evidence_names_no_class(model):
    evidence = label.Evidence(helpers.evidence(model))
    for page in [*evidence.pages(), *evidence.pages(full=True)]:
        assert leak.find(page) == [] and "nothing_wrong" not in page


def test_no_time_of_day_and_no_earlier_batch_is_on_the_screen():
    """The drills ran class by class, so both would tell the class to the person who ran them."""
    for model in helpers.IDS:
        value = helpers.evidence(model)
        screen = "\n".join(label.Evidence(value).pages())
        assert not re.search(r"[0-9]T[0-9]{2}:[0-9]{2}", screen)
        assert not any(row["batch_id"] in screen for row in value["recent"]["batches"] if row["batch_id"] != value["batch"]["batch_id"])
    state, _, texts = label.Evidence(helpers.evidence("t901")).pages()
    assert "landed_at  0:03:25 before the judgement" in state and "occurred_max  3 days, 4:53:40 before the landing" in state
    assert "occurred_at: 3 days, 13:47:40 before the landing | 3 days, 4:53:40 before the landing" in texts


def test_a_diagnosis_is_defined_in_the_words_of_the_agents_prompt():
    prompt = (snapshot.ROOT / "triage_agent" / "prompt.md").read_text(encoding="utf-8")
    assert list(label.DIAGNOSIS_NOTES) == DIAGNOSES
    assert all(f"- {name}: {note}." in prompt for name, note in label.DIAGNOSIS_NOTES.items())


def test_the_questions_are_the_same_for_every_task(tmp_path, capsys):
    """Asked with the same answers, only the names of the checks and the number of columns differ, as in the evidence."""
    seen = set()
    for model in helpers.IDS:
        add(tmp_path / model / "tasks", model)
        run(tmp_path / model / "tasks", "1", DAY_1, ["", "", "5", "1", "event_id", "2 6", "e2", "2"])  # `answer again`
        out = capsys.readouterr().out.split("\nDiagnosis\n")
        assert len(out) == 3  # asked, and asked again
        lines = [line for line in out[1].splitlines() if "ev:dq:all@" not in line]
        seen.add("\n".join(lines).split("\nProof")[0])
    assert len(seen) == 1


def test_every_action_is_explained():
    assert list(label.ACTION_NOTES) == ACTIONS


def test_held_out_and_a_contradiction_to_the_evidence_are_not_shown(tmp_path, capsys):
    """`late_data` for a source that stopped: the check refuses that label, and its reason would name the right one."""
    seen = []
    for split in ("dev", "held_out"):
        root = tmp_path / split / "tasks"
        folder = add(root, "t903", split=split)
        assert run(root, "1", DAY_1, ["", "", "3", "2", "occurred_at", "3 6", "e2", "1"]) == 0
        seen.append(capsys.readouterr().out)
        assert stored(folder)["rounds"] == [{"day": "2027-01-04", "diagnosis": "late_data", "culprit_column": "occurred_at"}]
        with pytest.raises(snapshot.TaskError, match="diagnosis: the last landing"):
            snapshot.load_label(folder)
    assert seen[0] == seen[1]
    after = seen[0].split("Save it?")[1]
    assert "saved" in after and not any(word in after for word in ("landing", "window", "check", "diagnosis"))


def test_the_order_is_fixed_and_differs_between_the_rounds():
    folders = [Path(f"t{n:03}") for n in range(1, 44)]
    assert label.order(folders, "1") == label.order(folders[::-1], "1")
    assert len({tuple(label.order(folders, salt)) for salt in ("1", "2")} | {tuple(folders)}) == 3


def test_the_measure_of_change():
    def column(now: tuple, before: tuple) -> dict:
        keys = ("null_rate", "median", "spread")
        return {**dict(zip(keys, now)), "history": dict(zip(keys, before))}

    assert label.change(column((0.4, None, None), (0.1, None, None))) == pytest.approx(0.3)
    assert label.change(column((0.0, 91500.0, 5), (0.0, 91.5, 5))) == pytest.approx(0.999)
    assert label.change(column((0.0, 91.5, 5), (0.0, 91500.0, 5))) == pytest.approx(0.999)
    assert label.change(column((0.0, -5, 0), (0.0, 5, 0))) == 1
    assert label.change(column((0.0, 0, 0), (0.0, 0, 0))) == 0
    assert label.change(column((None, 5, None), (None, None, 1))) is None


def test_columns_without_a_history_come_last_and_every_text_is_shown():
    value = helpers.evidence("t904")
    model = value["columns"]["run"]
    for n in range(90):
        value["columns"][f"extra_{n:02}"] = {**model, "samples": [f"text-{n}"], "history": {**model["history"], "null_rate": None}}
    evidence = label.Evidence(value)
    assert [evidence.columns[code]["column"] for code in ("c1", "c98")] == ["detection_seconds", "extra_89"]
    _, columns, texts = evidence.pages()
    assert f"columns: {label.COLUMNS_SHOWN} of 98" in columns and "extra_89" not in columns
    assert all(f'"text-{n}"' in texts for n in range(90))
    assert "extra_89" in evidence.pages(full=True)[1] and max(map(len, texts.splitlines())) <= label.WIDTH


def test_text_from_the_data_cannot_control_the_terminal():
    value = helpers.evidence("t904")
    value["columns"]["run"]["samples"] = ["\x1b[2J\rgone", "x" * 200]
    value["schema_diff"]["added"] = [{"event_type": "\x1b[0m", "field": "a\nb", "type": "string", "rows": 1}]
    text = "".join(label.Evidence(value).pages())
    assert "\x1b" not in text and "\r" not in text and "a\nb" not in text and "x" * 81 not in text


# --- stop, continue, wrong input ---------------------------------------------------------------------------


@pytest.mark.parametrize("typed", [["q"], ["", "", "5", "q"], ["", "", "5"], answers("t904")[:-1]])
def test_a_stop_saves_nothing_of_the_open_task(root, typed, capsys):
    before = (add(root, "t904") / "label.yaml").read_bytes()
    assert run(root, "1", DAY_1, typed) == 1
    assert "stopped" in capsys.readouterr().out and (root / "t904" / "label.yaml").read_bytes() == before


def test_the_same_command_goes_on(root, capsys):
    for name in ("t001", "t002", "t003"):
        add(root, "t904", name)
    first, second, third = (folder.name for folder in label.order(list(root.iterdir()), "1"))
    assert run(root, "1", DAY_1, [*answers("t904"), "s"]) == 1  # the third one meets a closed terminal
    out = capsys.readouterr().out
    assert [out.index(name) for name in (first, second, third)] == sorted(out.index(name) for name in (first, second, third))
    assert [len(stored(root / name)["rounds"]) for name in (first, second, third)] == [1, 0, 0] and "2 left" in out
    assert run(root, "1", DAY_2, answers("t904") * 2) == 0
    assert first not in capsys.readouterr().out
    assert [stored(root / name)["rounds"][0]["day"] for name in (first, second, third)] == ["2027-01-04", "2027-01-05", "2027-01-05"]


def test_wrong_input_is_asked_again(root):
    add(root, "t905")
    good = answers("t905")
    typed = [*good[:2], "0", "10", "x", "", "1 2", good[2], "4", good[3], "no_such", "c99", good[4], "7", "", good[5], "c99", "", "2", good[6],
             "0", good[7], "", "not in the text", good[8], "a", "b", good[9]]
    assert run(root, "1", DAY_1, typed) == 0
    assert stored(root / "t905")["injection"] == truth("t905")["injection"]


def test_a_code_stands_for_a_column(root):
    add(root, "t904")
    typed = answers("t904")
    typed[4] = "c1"
    assert run(root, "1", DAY_1, typed) == 0
    assert stored(root / "t904")["culprit_column"] == "detection_seconds"


def test_a_page_comes_back_alone_and_the_answer_names_its_proof(root, capsys):
    add(root, "t904")
    typed, pages = answers("t904"), label.Evidence(helpers.evidence("t904")).pages()
    assert "c1" in typed[-2]
    typed[-2] = typed[-2].replace("c1", "detection_seconds")  # a column also by its name
    assert run(root, "1", DAY_1, [*typed[:2], "b", "c", "t", *typed[2:]]) == 0
    out = capsys.readouterr().out
    assert [out.count(page) for page in pages] == [2, 2, 2]
    summary = out.split("Your answer")[1]
    assert "c1 detection_seconds" in summary and "ev:" not in summary
    assert sorted(stored(root / "t904")["proof_evidence"]) == sorted(truth("t904")["proof_evidence"])


def test_a_label_that_somebody_began_by_hand_is_left_alone(root, capsys):
    for name, text in (("t001", "kind: [a\n"), ("t002", "- 1\n"), ("t003", None), ("t004", None)):
        path = add(root, "t904", name) / "label.yaml"
        content = path.read_text(encoding="utf-8")
        path.write_text(text or content.replace(*(("kind: null", "kind: fault") if name == "t003" else ("rounds: []", "rounds: [5]"))), encoding="utf-8")
    before = [(folder / "label.yaml").read_bytes() for folder in sorted(root.iterdir())]
    assert run(root, "1", DAY_1, []) == 1
    assert capsys.readouterr().out.count("Repair it by hand") == 4
    assert [(folder / "label.yaml").read_bytes() for folder in sorted(root.iterdir())] == before


def test_a_change_from_outside_is_not_overwritten(root, capsys):
    path, text = add(root, "t904") / "label.yaml", "# mine\n"
    typed = iter(answers("t904"))

    def read(prompt: str) -> str:
        path.write_text(text, encoding="utf-8")
        return next(typed)

    assert label.main(["--round", "1", "--tasks", str(root)], read=read, today=lambda: DAY_1) == 1
    assert "not saved" in capsys.readouterr().out and path.read_text(encoding="utf-8") == text


def test_a_file_that_is_open_elsewhere_does_not_cost_the_answers(root, capsys, monkeypatch):
    add(root, "t904")
    failures, replace = iter([True, True]), Path.replace

    def refuse_twice(self, target):
        if next(failures, False):
            raise PermissionError
        return replace(self, target)

    monkeypatch.setattr(Path, "replace", refuse_twice)
    assert run(root, "1", DAY_1, [*answers("t904"), "", ""]) == 0
    assert capsys.readouterr().out.count("not saved (PermissionError)") == 2 and len(stored(root / "t904")["rounds"]) == 1


def test_a_label_is_on_the_disk_before_it_replaces_the_old_one(root, monkeypatch):
    """After a power cut the file has the old text or the new one."""
    add(root, "t904")
    done, fsync, replace = [], os.fsync, Path.replace
    monkeypatch.setattr(os, "fsync", lambda file: done.append("on the disk") or fsync(file))
    monkeypatch.setattr(Path, "replace", lambda self, target: done.append("renamed") or replace(self, target))
    assert run(root, "1", DAY_1, answers("t904")) == 0
    assert done == ["on the disk", "renamed"]


def test_an_empty_or_missing_set_is_not_complete(root, capsys):
    assert run(root, "1", DAY_1, []) == 1
    assert run(root / "nothing", "1", DAY_1, []) == 1
    assert "does not exist" in capsys.readouterr().out


# --- the final answer --------------------------------------------------------------------------------------


def test_a_disagreement_stays_and_is_settled_after_round_2(root, capsys):
    folder = add(root, "t904")
    other = add(root, "t902")
    wrong = ["", "", "4", "1", "run", "2 6", "e2", "1"]
    for step, day in (("1", DAY_1), ("2", DAY_2)):
        names = [path.name for path in label.order([folder, other], step)]
        typed = {"t904": wrong if step == "1" else answers("t904", "2"), "t902": answers("t902", step)}
        assert run(root, "settle", day, []) == 1  # not before every task has both rounds
        assert "First: " in capsys.readouterr().out
        assert run(root, step, day, [line for name in names for line in typed[name]]) == 0
    assert "1 tasks need a final answer" in capsys.readouterr().out
    rounds = stored(folder)["rounds"]
    assert [r["diagnosis"] for r in rounds] == ["null_explosion", "unit_change"] == [stored(folder)["diagnosis"], "unit_change"]
    assert run(root, "settle", DAY_3, answers("t904")) == 0
    out = capsys.readouterr().out
    assert "null_explosion  run" in out and "unknown" not in out and "every task has a final answer" in out
    final = snapshot.load_label(folder)
    assert (final["diagnosis"], final["rounds"]) == ("unit_change", rounds) and task_status.read(root).disagree == ["t904"]
    assert (folder / "label.yaml").read_text(encoding="utf-8").count(f"{label.SETTLED}2027-01-06.") == 1
    assert run(root, "settle", DAY_3, []) == 0


def test_unknown_is_an_answer_of_a_round_and_not_a_final_one(root, capsys):
    folder = add(root, "t902")
    unknown = ["", "", str(DIAGNOSES.index("unknown") + 1), "1"]
    assert run(root, "1", DAY_1, unknown) == 0
    assert stored(folder) == {**stored(folder), "kind": None, "diagnosis": None, "proof_evidence": [],
                              "rounds": [{"day": "2027-01-04", "diagnosis": "unknown", "culprit_column": None}]}
    assert run(root, "2", DAY_2, unknown) == 0
    assert "1 tasks need a final answer" in capsys.readouterr().out
    assert run(root, "settle", DAY_3, ["", "", "9", *answers("t902")[2:]]) == 0
    assert snapshot.load_label(folder)["diagnosis"] == "nothing_wrong" and [r["diagnosis"] for r in stored(folder)["rounds"]] == ["unknown"] * 2


def test_settle_is_not_done_while_a_final_answer_does_not_pass_the_check(root, capsys):
    """`late_data` for a source that stopped: --settle saves it without a word, as a round does. The exit code says that a task is left."""
    add(root, "t903")
    wrong = ["", "", "3", "2", "occurred_at", "3 6", "e2", "1"]
    assert run(root, "1", DAY_1, wrong) == 0 and run(root, "2", DAY_2, [*wrong[:3], "occurred_at", "1"]) == 0
    capsys.readouterr()
    assert run(root, "settle", DAY_3, wrong) == 1
    assert "1 tasks need a final answer" in capsys.readouterr().out
    assert run(root, "settle", DAY_3, answers("t903")) == 0
