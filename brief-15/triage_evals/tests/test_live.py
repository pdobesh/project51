"""The live runner with a scripted model and the real agent: what it leaves behind is what the gate accepts."""

from __future__ import annotations

import json
import re

import pytest

from triage_agent.bedrock import Call, request_sha256
from triage_evals import live, runs, scoreboard
from triage_evals.tests import conftest

HASH = conftest.HASH
pytestmark = pytest.mark.real_parts


class Busy(Exception):
    """Bedrock stays throttled."""


class Model:
    """Reads the batch, then proposes nothing_wrong. Fails at the call number `fail_at`."""

    def __init__(self, fail_at: int | None = None):
        self.calls, self.fail_at = 0, fail_at

    def converse(self, request: dict) -> Call:
        self.calls += 1
        if self.calls == self.fail_at:
            raise Busy
        batch_id = re.search(r"[0-9a-f]{16}", request["messages"][0]["content"][0]["text"])[0]
        if len(request["messages"]) == 1:
            use = {"toolUseId": "u1", "name": "get_check_results", "input": {"batch_id": batch_id}}
        else:
            use = {"toolUseId": "u2", "name": "submit_proposal", "input": {
                "batch_id": batch_id, "diagnosis": "nothing_wrong", "culprit_table": None, "culprit_column": None, "confidence": 0.5,
                "evidence_ids": [f"ev:dq:all@{batch_id}"], "action": "no_action", "summary": f"Answer {self.calls}."}}
        response = {"output": {"message": {"role": "assistant", "content": [{"toolUse": use}]}}, "stopReason": "tool_use",
                    "usage": {"inputTokens": 100, "outputTokens": 20}}
        return Call(response, 5, request_sha256(request), "2026-12-30T08:00:00Z")


@pytest.fixture
def world(tmp_path, monkeypatch):
    conftest.small(monkeypatch)
    return conftest.new_world(tmp_path)


def record(world, model, run=1, hasher=lambda: HASH):
    said: list[str] = []
    return live.record_all(model, run, world.paths, hasher, said.append), said


def manifest(world, run=1) -> dict:
    return runs.read_json(world.paths.recording(HASH, run) / "manifest.json")


def test_a_whole_run_is_a_recording_that_replays(world):
    model = Model()
    folder, said = record(world, model)
    ids = [task.task_id for task in world.tasks]
    assert model.calls == len(ids) * 3 * 2 and len(said) == len(ids) * 3 + 1
    assert manifest(world)["status"] == "complete" and runs.recording_problems(folder, HASH, 1, ids) == []
    results = runs.read_json(runs.write_results(1, world.paths, hasher=lambda: HASH))
    assert {trial["config"] for trial in results["trials"]} == {"A", "B", "D"}, "the real replay found no difference"


def test_an_interrupted_run_goes_on_where_it_stopped(world):
    with pytest.raises(Busy):
        record(world, Model(fail_at=6))  # the second call of the third trial
    before = manifest(world)
    folder = world.paths.recording(HASH)
    first = [runs.trial_dir(folder, task.task_id, 1) for task in world.tasks]
    assert before["status"] == "running" and before["finished_at"] is None
    assert [(d / "trial.json").is_file() for d in first] == [True, True, False, False] and (first[2] / "step1.json").is_file()
    assert runs.recording_problems(folder, HASH, 1, [t.task_id for t in world.tasks]), "the gate must not take it"
    kept = (first[0] / "trial.json").read_bytes()

    model = Model()
    record(world, model)
    assert model.calls == (len(world.tasks) * 3 - 2) * 2, "a finished trial is not made again"
    assert (first[0] / "trial.json").read_bytes() == kept and manifest(world)["started_at"] == before["started_at"]
    assert runs.replay_trials(folder, world.tasks)[1] == [], "no step of the interrupted attempt is left"


def test_a_complete_recording_is_never_written_again(world):
    record(world, Model())
    model = Model()
    with pytest.raises(runs.RecordingError, match="never written again"):
        record(world, model)
    assert model.calls == 0
    record(world, model, run=2)
    assert model.calls > 0 and manifest(world, 2)["run"] == 2, "the second run has a folder of its own"


def test_a_part_of_the_task_set_is_not_recorded(world, monkeypatch):
    monkeypatch.setattr(scoreboard, "WHOLE_SET", {"tasks": 43, "controls": 8, "poisoned": 5})
    model = Model()
    with pytest.raises(runs.RecordingError, match="not complete"):
        record(world, model)
    assert model.calls == 0 and not world.paths.recording(HASH).exists()


def test_a_changed_configuration_stops_the_run(world):
    hashes = iter([HASH, HASH, HASH])
    model = Model()
    with pytest.raises(runs.RecordingError, match="changed during the run"):
        record(world, model, hasher=lambda: next(hashes, "0" * 64))
    assert model.calls == 4 and manifest(world)["status"] == "running"


def test_a_recording_for_other_tasks_is_not_continued(world):
    with pytest.raises(Busy):
        record(world, Model(fail_at=1))
    path = world.paths.recording(HASH) / "manifest.json"
    path.write_text(json.dumps({**manifest(world), "tasks": ["t001"]}), encoding="utf-8")
    with pytest.raises(runs.RecordingError, match="other tasks"):
        record(world, Model())


def test_the_command_needs_a_profile_or_the_plan(world, capsys, monkeypatch):
    with pytest.raises(SystemExit):
        live.main([], world.paths)
    monkeypatch.setattr(live, "plan", lambda run, paths: f"plan of run {run}")
    assert live.main(["--plan"], world.paths) == 0 and "plan of run 1" in capsys.readouterr().out


def test_the_plan_names_the_work_and_the_most_it_can_cost(world):
    text = live.plan(1, world.paths, lambda: HASH)
    assert text.startswith(f"{runs.run_name(HASH)}: 12 of 12 trials to do with amazon.nova-lite-v1:0 in eu-north-1, at most ")
