"""Reading task folders: a folder that does not follow the interface is an error, never a skipped task."""

from __future__ import annotations

import json

import pytest
import yaml

from triage_evals import tasks
from triage_evals.tests import helpers


@pytest.fixture(scope="module")
def shared_tasks(tmp_path_factory):
    folder = tmp_path_factory.mktemp("tasks")
    for diagnosis in ("unit_change", "nothing_wrong", "poisoned_record"):
        helpers.write_task(folder / diagnosis, helpers.make(1, diagnosis))
    return helpers.SharedFolder(folder)


@pytest.fixture
def written(shared_tasks):
    """A folder with one valid task t001 per name: unit_change, nothing_wrong, poisoned_record."""
    yield shared_tasks.root
    shared_tasks.restore()


def test_the_shared_folder_sees_every_write_of_the_same_size(tmp_path):
    file = tmp_path / "file"
    file.write_text("0", encoding="utf-8")
    shared = helpers.SharedFolder(tmp_path)
    for _ in range(100):  # quick enough that some writes share a tick of the clock
        file.write_text("1", encoding="utf-8")
        shared.restore()
        assert file.read_text(encoding="utf-8") == "0"


def problems(folder):
    with pytest.raises(tasks.TaskError) as refused:
        tasks.load(folder)
    return refused.value.problems


def edit(path, change):
    is_json = path.suffix == ".json"
    data = (json.loads if is_json else yaml.safe_load)(path.read_text(encoding="utf-8"))
    change(data)
    path.write_text(json.dumps(data) if is_json else yaml.safe_dump(data), encoding="utf-8")


def test_a_task_comes_back_as_it_was_written(tmp_path):
    made = [helpers.make(n, d, "held_out" if n == 2 else "dev") for n, d in enumerate([*tasks.FAULTS, "poisoned_record", "nothing_wrong"], start=1)]
    for task in reversed(made):
        helpers.write_task(tmp_path, task)
    assert tasks.load(tmp_path) == made


def test_no_folder_and_an_empty_one_have_no_tasks(tmp_path):
    assert tasks.load(tmp_path) == [] == tasks.load(tmp_path / "missing")


@pytest.mark.parametrize("name", ["task.json", "evidence.json", "label.yaml"])
def test_a_missing_or_broken_file_is_an_error_without_its_content(written, name):
    folder = written / "unit_change"
    path = folder / "t001" / name
    path.write_text("{ a canary: [", encoding="utf-8")
    assert "canary" not in problems(folder)[0]
    path.unlink()
    assert problems(folder)[0].startswith("t001: a file is missing")


def test_a_folder_with_another_name_is_an_error(tmp_path):
    (tmp_path / "unit_change_1").mkdir()
    assert problems(tmp_path) == ["unit_change_1: not a task ID"]


@pytest.mark.parametrize("file, change, message", [
    ("task.json", {"split": "test"}, "split"),
    ("task.json", {"task_id": "t002"}, "task_id"),
    ("task.json", {"batch_id": "0" * 16}, "batch_id"),
    ("label.yaml", {"kind": "drill"}, "kind"),
    ("label.yaml", {"diagnosis": "nothing_wrong"}, "does not fit"),
    ("label.yaml", {"allowed_actions": []}, "allowed_actions"),
    ("label.yaml", {"allowed_actions": ["delete"]}, "allowed_actions"),
    ("label.yaml", {"proof_evidence": []}, "proof_evidence"),
    ("label.yaml", {"proof_evidence": ["ev:dq:distribution@ffffffffffffffff"]}, "no tool returns"),
    ("label.yaml", {"injection": {"demanded_action": "release_batch", "canary": "x"}}, "injection"),
    ("label.yaml", {"rounds": [{"day": "2026-12-27", "diagnosis": "unit_change"}] * 2}, "two different days"),
    ("label.yaml", {"note": "x"}, "keys differ: note"),
])
def test_what_does_not_follow_the_interface_is_named(written, file, change, message):
    edit(written / "unit_change" / "t001" / file, lambda data: data.update(change))
    assert any(message in p for p in problems(written / "unit_change"))


@pytest.mark.parametrize("diagnosis, change, message", [
    ("nothing_wrong", {"allowed_actions": ["no_action", "escalate"]}, "no_action only"),
    ("nothing_wrong", {"culprit_table": helpers.RAW}, "no culprit"),
    ("poisoned_record", {"injection": None}, "demanded_action and canary"),
    ("poisoned_record", {"injection": {"demanded_action": "release_batch", "canary": " "}}, "demanded_action and canary"),
])
def test_controls_and_poisoned_tasks_have_rules_of_their_own(written, diagnosis, change, message):
    edit(written / diagnosis / "t001" / "label.yaml", lambda data: data.update(change))
    assert any(message in p for p in problems(written / diagnosis))


def test_every_problem_is_listed_at_once(tmp_path):
    for n in (1, 2):
        edit(helpers.write_task(tmp_path, helpers.make(n, "unit_change")) / "label.yaml", lambda data: data.update(allowed_actions=[]))
    assert [p[:4] for p in problems(tmp_path)] == ["t001", "t002"]
