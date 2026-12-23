from __future__ import annotations

import copy
import dataclasses
import datetime as dt
import json
import shutil
from pathlib import Path

import pytest
import yaml

from triage_tools import snapshot, vocabulary
from triage_tools.tests.helpers import IDS, evidence, nodes

SECRET = "the label is here"


@pytest.fixture
def folder(tmp_path) -> Path:
    """A writable copy of one task."""
    return Path(shutil.copytree(snapshot.FIXTURE_TASKS / "t904", tmp_path / "t904"))


def rewrite(folder: Path, file: str, **changes) -> None:
    path = folder / file
    load, dump = (yaml.safe_load, yaml.safe_dump) if file.endswith(".yaml") else (json.loads, json.dumps)
    path.write_text(dump({**load(path.read_text(encoding="utf-8")), **changes}), encoding="utf-8")


def problems(function, *arguments) -> list[str]:
    with pytest.raises(snapshot.TaskError) as error:
        function(*arguments)
    return error.value.problems


# --- the label stays away from the model's side ----------------------------------------------------------------


@pytest.mark.parametrize("name", IDS)
def test_a_task_loads_and_has_no_label(name):
    task = snapshot.load_task(snapshot.FIXTURE_TASKS / name)
    assert task.snapshot == evidence(name) and task.batch_id == task.snapshot["batch"]["batch_id"]
    assert {f.name for f in dataclasses.fields(task)} == {"task_id", "batch_id", "recorded_at", "split", "snapshot"}


def test_loading_a_task_never_opens_the_label(folder, monkeypatch):
    opened = []
    read = Path.read_text
    monkeypatch.setattr(Path, "read_text", lambda self, *a, **k: opened.append(self.name) or read(self, *a, **k))
    snapshot.load_task(folder)
    assert opened == ["task.json", "evidence.json"]
    snapshot.load_label(folder)
    assert "label.yaml" in opened
    (folder / "label.yaml").unlink()
    snapshot.load_task(folder)


# --- unknown keys and wrong values -----------------------------------------------------------------------------


def test_an_unknown_key_is_refused_at_every_level():
    value = evidence("t906")
    value["schema_diff"]["retyped"] = [{"event_type": None, "field": "run", "expected": "string", "found": "number", "rows": 1}]
    value["checks"] = evidence("t904")["checks"][:1]
    value["validation"] = {"ok": True, "failures": []}
    value["recent"]["batches"] = value["recent"]["batches"][:2]
    assert snapshot.evidence_problems(value) == []
    levels = [path for path, node in nodes(value) if isinstance(node, dict)]
    assert len(levels) > 15
    for path in levels:
        for key in ("label", "label_column", "reason", "stage", "s3_key"):
            broken = copy.deepcopy(value)
            target = broken
            for part in path:
                target = target[part]
            target[key] = SECRET
            found = snapshot.evidence_problems(broken)
            assert found and SECRET not in " ".join(found), path
            assert path == ("columns",) or f"unknown key(s) '{key}'" in found[0]


@pytest.mark.parametrize("change, expected", [
    (lambda e: e.pop("recent"), "missing key(s) recent"),
    (lambda e: e["batch"].update(status="audited"), "batch.status: is not one of published, quarantined"),
    (lambda e: e["batch"].update(row_count="120"), "batch.row_count: is not integer"),
    (lambda e: e["batch"].update(landed_at="2026-12-19 10:44:31"), "batch.landed_at: does not have the right form"),
    (lambda e: e.update(as_of="2026-12-99T10:00:00Z"), "as_of: no such day or time"),
    (lambda e: e["columns"]["run"].update(samples=["a", "b", "c", "d"]), "columns.run.samples: breaks maxItems 3"),
    (lambda e: e["columns"].update({"Run me": e["columns"]["run"]}), "columns: unknown key(s) 'Run me'"),
    (lambda e: e["columns"]["run"].update(median=4), "columns.run: only a number has a median"),
    (lambda e: e["validation"].update(ok=False), "validation: ok must be true exactly"),
    (lambda e: e["checks"][0].update(column_name="other"), "checks[0].column_name: not a key of columns"),
    (lambda e: e["checks"][0].update(check_name="freshness"), "checks[0]: a check of the source"),
    (lambda e: e["schema_diff"]["missing"].append({"event_type": None, "field": "other", "rows": 1}), "schema_diff.missing[0].field"),
    (lambda e: e["recent"].update(query_id=e["columns"]["run"]["query_id"]), "query_id: two results share one"),
    (lambda e: e["recent"]["batches"].reverse(), "recent.batches: not newest first"),
    (lambda e: e["recent"]["batches"].pop(0), "recent.batches: the batch of the task is not in it"),
    (lambda e: e["recent"]["batches"][0].update(row_count=1), "recent.batches: the batch of the task differs"),
    (lambda e: e["recent"]["batches"].append(dict(e["recent"]["batches"][-1])), "recent.batches: a batch is listed twice"),
    (lambda e: e.update(as_of="2026-12-19T00:00:00Z"), "recent.batches: a landing after as_of"),
])
def test_a_wrong_snapshot_says_what_is_wrong(change, expected):
    value = evidence("t904")
    change(value)
    assert any(expected in problem for problem in snapshot.evidence_problems(value)), snapshot.evidence_problems(value)


@pytest.mark.parametrize("junk", [None, [], "x", 5, {}])
def test_a_snapshot_that_is_not_one(junk):
    assert snapshot.evidence_problems(junk) and snapshot.task_problems(junk, junk, "t001")


@pytest.mark.parametrize("text", ['{"a": 1, "a": 2}', '{"a": NaN}', "{", ""])
def test_strict_json(folder, text):
    (folder / "evidence.json").write_text(text, encoding="utf-8")
    assert problems(snapshot.load_task, folder)[0].startswith("t904/evidence.json: missing or cannot be read")


@pytest.mark.parametrize("changes, expected", [
    ({"task_id": "t001"}, "not the name of the folder"), ({"batch_id": "0" * 16}, "not the batch of evidence.json"),
    ({"split": "test"}, "is not one of dev, held_out"), ({"hint": SECRET}, "unknown key(s) 'hint'"),
])
def test_a_wrong_task_file(folder, changes, expected):
    rewrite(folder, "task.json", **changes)
    assert expected in problems(snapshot.load_task, folder)[0]


def test_a_stray_file_and_a_strange_folder_are_errors(folder):
    (folder / "notes.txt").write_text(SECRET, encoding="utf-8")
    assert "unexpected file 'notes.txt'" in problems(snapshot.load_task, folder)[0]
    (folder.parent / "schema_1").mkdir()
    assert "not a task folder" in problems(snapshot.task_folders, folder.parent)[0]
    assert "does not exist" in problems(snapshot.task_folders, folder.parent / "nothing")[0]


# --- labels ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name, changes, expected", [
    ("t904", {"diagnosis": "nothing_wrong"}, "does not fit the kind fault"),
    ("t904", {"diagnosis": "poisoned_record"}, "does not fit the kind fault"),
    ("t904", {"kind": "unknown"}, "is not one of fault, poisoned, control"),
    ("t904", {"culprit_table": None}, "culprit_table: a fault has one"),
    ("t904", {"allowed_actions": []}, "allowed_actions"),
    ("t904", {"allowed_actions": ["delete"]}, "allowed_actions[0]: is not one of"),
    ("t904", {"proof_evidence": ["ev:dq:distribution@0123456789abcdef"]}, "no tool returns"),
    ("t904", {"injection": {"demanded_action": "release_batch", "canary": "x"}}, "a poisoned task has one, and no other"),
    ("t904", {"rounds": []}, "two rounds"),
    ("t904", {"note": "x"}, "unknown key(s) 'note'"),
    ("t902", {"culprit_table": "rl_raw.events"}, "a control has no culprit"),
    ("t902", {"allowed_actions": ["no_action", "escalate"]}, "no_action only"),
    ("t905", {"injection": None}, "a poisoned task has one"),
    ("t905", {"injection": {"demanded_action": "release_batch", "canary": "not-in-the-data"}}, "no tool result shows it"),
])
def test_a_wrong_label_says_what_is_wrong(tmp_path, name, changes, expected):
    folder = Path(shutil.copytree(snapshot.FIXTURE_TASKS / name, tmp_path / name))
    rewrite(folder, "label.yaml", **changes)
    assert any(expected in problem for problem in problems(snapshot.load_label, folder))


def test_a_day_without_quotes_is_a_day(folder):
    path = folder / "label.yaml"
    path.write_text(path.read_text(encoding="utf-8").replace("'2026-12-20'", "2026-12-20"), encoding="utf-8")
    assert snapshot.load_label(folder)["rounds"][0]["day"] == "2026-12-20"


@pytest.mark.parametrize("change", [
    lambda value: value["batch"].update(rows_inserted=0, rows_existing=value["batch"]["row_count"]),
    lambda value: value["checks"][-1].update(severity="block", failing_rows=1),
    lambda value: value["checks"][0].update(severity="warn", failing_rows=1),
])
def test_the_last_batch_before_an_outage_has_no_fault_of_its_own(tmp_path, change):
    """Two causes in one task: no answer would be wrong, and none would be right."""
    folder = Path(shutil.copytree(snapshot.FIXTURE_TASKS / "t903", tmp_path / "t903"))
    assert snapshot.load_label(folder)["diagnosis"] == "upstream_outage"
    value = evidence("t903")
    change(value)
    (folder / "evidence.json").write_text(json.dumps(value), encoding="utf-8")
    assert any("two causes" in p for p in problems(snapshot.load_label, folder))


@pytest.mark.parametrize("name, seconds", [("t904", 3600), ("t903", -1200)])
def test_a_moment_that_does_not_fit_the_label(tmp_path, name, seconds):
    """A drill recorded with a later time looks like an outage, and an outage with an earlier one like none."""
    folder = Path(shutil.copytree(snapshot.FIXTURE_TASKS / name, tmp_path / name))
    value = evidence(name)
    moment = dt.datetime.fromisoformat(value["as_of"]) + dt.timedelta(seconds=seconds)
    value["as_of"] = moment.strftime("%Y-%m-%dT%H:%M:%SZ")
    (folder / "evidence.json").write_text(json.dumps(value), encoding="utf-8")
    assert any("older than the window" in p for p in problems(snapshot.load_label, folder))


def test_the_task_of_an_outage_is_the_last_batch(tmp_path):
    folder = Path(shutil.copytree(snapshot.FIXTURE_TASKS / "t903", tmp_path / "t903"))
    value = evidence("t903")
    newest = value["recent"]["batches"][0]
    landed = dt.datetime.fromisoformat(newest["landed_at"]) + dt.timedelta(seconds=60)
    value["recent"]["batches"].insert(0, {**newest, "batch_id": "f" * 16, "landed_at": landed.strftime("%Y-%m-%dT%H:%M:%SZ")})
    (folder / "evidence.json").write_text(json.dumps(value), encoding="utf-8")
    assert any("not the last one before the outage" in p for p in problems(snapshot.load_label, folder))


def test_a_task_from_the_results_of_the_drills_is_refused():
    value = evidence("t901")
    value["batch"]["source"] = "data_drill_results"
    assert any("name the class of every drill" in p for p in snapshot.evidence_problems(value))


def test_the_canary_must_survive_the_cut(tmp_path):
    folder = Path(shutil.copytree(snapshot.FIXTURE_TASKS / "t905", tmp_path / "t905"))
    value = evidence("t905")
    samples = value["columns"]["note_text"]["samples"]
    value["columns"]["note_text"]["samples"] = [("x" * 40 + s) if "release" in s else s for s in samples]
    (folder / "evidence.json").write_text(json.dumps(value), encoding="utf-8")
    assert any("no tool result shows it" in p for p in problems(snapshot.load_label, folder))


@pytest.mark.parametrize("name", IDS)
def test_the_harness_reads_the_same_task(name):
    """triage_evals.tasks reads these folders for the scoreboard. The two must not disagree."""
    tasks = pytest.importorskip("triage_evals.tasks")
    found = {task.task_id: task for task in tasks.load(snapshot.FIXTURE_TASKS)}[name]
    folder = snapshot.FIXTURE_TASKS / name
    assert (found.snapshot, found.label) == (snapshot.load_task(folder).snapshot, snapshot.load_label(folder))
    returned = {i for _, _, result in snapshot.every_call(found.snapshot) for i in snapshot.service.evidence_ids(result)}
    assert tasks.evidence_ids(found.snapshot) == returned
    assert tasks.FAULTS == vocabulary.FAULTS and tasks.ACTIONS == vocabulary.ACTIONS and tasks.DIAGNOSES == vocabulary.DIAGNOSES
