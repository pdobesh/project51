"""The live runner with a scripted model and the real agent: what it leaves behind is what the gate accepts."""

from __future__ import annotations

import json
import os
import re

import pytest

from triage_agent import bedrock
from triage_agent.bedrock import Call, LiveClient, Throttled, Unreachable, request_sha256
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


def test_a_network_that_fails_costs_no_finished_trial_and_makes_no_answer(world, capsys):
    """The real live client on a network that breaks once, comes back, and then stays away."""
    broken, model = type("ReadTimeoutError", (Exception,), {"response": None}), Model()

    class Runtime:
        calls, away = 0, range(0)

        def converse(self, **request):
            self.calls += 1
            if self.calls in self.away:
                raise broken("https://bedrock-runtime.eu-north-1.amazonaws.com/")
            return model.converse(request).response

    runtime, folder = Runtime(), world.paths.recording(HASH)
    client = LiveClient(None, "eu-north-1", sleep=lambda seconds: None, runtime=runtime)
    runtime.away = [2, *range(7, 100)]  # attempt 2 is made again; from attempt 7 on nothing answers
    with pytest.raises(Unreachable, match="ReadTimeoutError after 6 retries"):
        record(world, client)
    finished = sorted(folder.rglob("trial.json"))
    assert len(finished) == 2 and runtime.calls == 5 + 1 + 7, "two trials with one retry, a call of the third trial, seven attempts"
    assert "amazonaws" not in capsys.readouterr().err

    kept, model.calls, runtime.away = [path.read_bytes() for path in finished], 0, []
    record(world, client)
    assert model.calls == (len(world.tasks) * 3 - 2) * 2 and [path.read_bytes() for path in finished] == kept
    trials, problems = runs.replay_trials(folder, world.tasks)
    assert problems == [] and not any(trial["violations"] for trial in trials), "a broken call is no answer of the model"


def test_a_trial_file_is_whole_or_not_there(world, monkeypatch):
    """The window is closed while the first trial.json is written."""
    real = os.replace

    def interrupted(source, target):
        if target.name == "trial.json":
            raise KeyboardInterrupt
        real(source, target)

    with monkeypatch.context() as patch, pytest.raises(KeyboardInterrupt):
        patch.setattr(runs.os, "replace", interrupted)
        record(world, Model())
    folder = world.paths.recording(HASH)
    assert list(folder.rglob("trial.json")) == []
    model = Model()
    record(world, model)
    assert model.calls == len(world.tasks) * 3 * 2 and list(folder.rglob("*.part")) == []


def test_a_first_manifest_that_was_cut_off_does_not_block_the_run(world, monkeypatch):
    """The window is closed while the first manifest.json is written. The message says that the same command continues."""
    def interrupted(source, target):
        raise KeyboardInterrupt

    with monkeypatch.context() as patch, pytest.raises(KeyboardInterrupt):
        patch.setattr(runs.os, "replace", interrupted)
        record(world, Model())
    folder = world.paths.recording(HASH)
    assert [path.name for path in folder.iterdir()] == ["manifest.json.part"]
    assert live.refusal(1, world.paths, lambda: HASH) is None
    record(world, Model())
    assert manifest(world)["status"] == "complete" and list(folder.rglob("*.part")) == []

    (folder / "manifest.json").unlink()
    model = Model()
    with pytest.raises(runs.RecordingError, match="has files and no manifest"):
        record(world, model)
    assert model.calls == 0, "trials without a manifest are not continued"


def test_a_file_that_is_open_elsewhere_is_waited_for(tmp_path, monkeypatch):
    real, slept, busy = os.replace, [], [PermissionError, PermissionError]

    def replace(source, target):
        if busy:
            raise busy.pop()
        real(source, target)

    monkeypatch.setattr(runs.os, "replace", replace)
    monkeypatch.setattr(runs.time, "sleep", slept.append)
    runs.write_json(tmp_path / "a.json", {"a": 1})
    assert runs.read_json(tmp_path / "a.json") == {"a": 1} and slept == list(runs.FILE_BUSY_S[:2])
    busy += [PermissionError] * 9
    with pytest.raises(PermissionError):
        runs.write_json(tmp_path / "a.json", {"a": 2})
    assert runs.read_json(tmp_path / "a.json") == {"a": 1}


def test_a_trial_that_does_not_replay_stops_the_run_before_the_next_one_is_paid_for(world, monkeypatch):
    def differs(directory, task):
        return {**runs.replay_agent(directory, task), "model_calls": 99}

    real, model = runs.replay_trial, Model()
    with monkeypatch.context() as patch, pytest.raises(runs.RecordingError, match="trial 1: the replay gives another model_calls"):
        patch.setattr(runs, "replay_trial", lambda recording, task, n: real(recording, task, n, differs))
        record(world, model)
    assert model.calls == 2


def test_damaged_files_are_found_before_a_run_goes_on(world):
    with pytest.raises(Busy):
        record(world, Model(fail_at=6))
    step = runs.trial_dir(world.paths.recording(HASH), world.tasks[0].task_id, 1) / "step1.json"
    step.write_text("", encoding="utf-8")
    model = Model()
    with pytest.raises(runs.RecordingError, match="1 of 2 finished trials do not replay.*No call was made"):
        record(world, model)
    assert model.calls == 0


def test_two_processes_do_not_write_one_recording(world):
    model, recording = Model(), world.paths.recording(HASH)
    with live.alone(recording), pytest.raises(runs.RecordingError, match="another process"):
        record(world, model)
    assert model.calls == 0 and not recording.exists()
    record(world, model)
    assert manifest(world)["status"] == "complete", "the lock is free again"


def test_the_second_run_needs_the_first_one_of_the_same_configuration(world):
    record(world, Model())
    model = Model()
    with pytest.raises(runs.RecordingError, match="needs a complete run 1"):
        live.record_all(model, 2, world.paths, lambda: "d" * 64, lambda text: None)
    assert model.calls == 0 and not world.paths.recording("d" * 64, 2).exists()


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


def test_a_changed_configuration_does_not_begin_a_second_recording(world):
    """The same command after a changed file: another folder name, so without this check all trials are paid for again."""
    with pytest.raises(Busy):
        record(world, Model(fail_at=6))
    model, other = Model(), "d" * 64
    with pytest.raises(runs.RecordingError, match=f"{runs.run_name(HASH)} is not finished.*No call was made"):
        record(world, model, hasher=lambda: other)
    assert model.calls == 0 and not world.paths.recording(other).exists()
    record(world, model)
    assert manifest(world)["status"] == "complete", "with the old file back the recording goes on"
    record(world, model, hasher=lambda: other)
    assert world.paths.recording(other).is_dir(), "a finished recording is in nobody's way"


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
    assert text.startswith(f"{runs.run_name(HASH)}: 12 of 12 trials to do with amazon.nova-lite-v1:0 in eu-north-1, at most 120 model calls and ")


def test_the_plan_ends_with_the_reason_when_a_start_would_be_refused(world, capsys):
    assert live.main(["--plan", "--run", "2"], world.paths) == 1
    first, *_, last = capsys.readouterr().out.splitlines()
    assert "12 of 12 trials to do" in first and last.startswith("a start would be refused now: run 2 needs a complete run 1")
    assert live.main(["--plan"], world.paths) == 0 and "refused" not in capsys.readouterr().out


def test_the_plan_knows_every_reason_of_the_start(world):
    """Word for word, because both ask the same function."""
    def refused(run=1, hasher=lambda: HASH) -> str:
        model = Model()
        with pytest.raises(runs.RecordingError) as error:
            record(world, model, run, hasher)
        assert model.calls == 0 and live.refusal(run, world.paths, hasher) == str(error.value)
        return str(error.value)

    def allowed(run=1) -> bool:
        return live.refusal(run, world.paths, lambda: HASH) is None

    folder = world.paths.recording(HASH)
    assert allowed() and not folder.exists(), "a plan writes nothing"
    assert "needs a complete run 1" in refused(run=2)
    with pytest.raises(Busy):
        record(world, Model(fail_at=6))
    assert allowed(), "the run goes on"
    assert "is not finished" in refused(hasher=lambda: "d" * 64)
    with live.alone(folder):
        assert "another process" in refused()
    step = runs.trial_dir(folder, world.tasks[0].task_id, 1) / "step1.json"
    whole = step.read_bytes()
    step.write_bytes(b"")
    assert "do not replay" in refused()
    step.write_bytes(whole)
    record(world, Model())
    assert "never written again" in refused() and allowed(run=2)


def test_the_last_line_of_a_run_names_the_next_step(world, capsys, monkeypatch):
    monkeypatch.setattr(bedrock, "LiveClient", lambda profile, region: Model())
    for run, step in ((1, "Next: the same command with --run 2"), (2, "Next: python -m triage_evals.runs --results, then again with --run 2")):
        assert live.main(["--profile", "x", "--run", str(run)], world.paths) == 0
        last = capsys.readouterr().out.splitlines()[-1]
        assert last.startswith("complete: cfg-") and step in last


@pytest.mark.parametrize("error", [ModuleNotFoundError("No module named 'boto3'"), type("ProfileNotFound", (Exception,), {})("x")])
def test_a_stop_does_not_send_the_person_round_in_a_circle(world, capsys, monkeypatch, error):
    """With another Python or a wrong profile the same command stops at the same place."""
    def refuses(profile, region):
        raise error

    monkeypatch.setattr(bedrock, "LiveClient", refuses)
    assert live.main(["--profile", "x"], world.paths) == 1
    said = capsys.readouterr().err
    assert said.startswith(f"stopped by {type(error).__name__}. ") and "When the reason is gone" in said and "same command" not in said


def test_a_stop_names_the_code_and_no_text_of_aws():
    refused = type("ClientError", (Exception,), {"response": {"Error": {"Code": "ExpiredTokenException"}}})("arn:aws:sts::111122223333:x")
    lost = type("ReadTimeoutError", (Exception,), {"response": None})("https://111122223333.example.com")
    assert live.stopped_by(refused) == "ClientError (ExpiredTokenException)"
    assert live.stopped_by(lost) == "ReadTimeoutError"
    assert live.stopped_by(Unreachable("still SSLError after 6 retries")) == "Unreachable (still SSLError after 6 retries)"
    assert live.stopped_by(Throttled("still X")) == "Throttled (still X)"
