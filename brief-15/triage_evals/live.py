"""The live run of configuration B: the only program of the evaluation that calls a model. The owner starts it.

    python -m triage_evals.live --plan                        what would run, and the most it can cost; no call
    python -m triage_evals.live --profile NAME [--run 2]      record three trials of every task

It calls Amazon Bedrock and nothing else: the evidence comes from the recorded snapshots, so no gateway, no Athena
and no switch is involved. It needs boto3, which is not in requirements-ci.txt, and a profile that may invoke the
model of triage_agent/model.yaml.

A run takes hours (10 requests per minute), so it can be interrupted at any moment and started again with the same
command. A trial counts from the moment its trial.json exists; that file is written last. The step files of a trial
without one are deleted and the trial is made again. A finished trial is never made again, whatever its answer
was: choosing between two answers would be cherry-picking.

It refuses to start when the task set is not the whole one, when the configuration has a complete recording, and
it stops when a file of the configuration changes while it runs.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from triage_evals import config_hash, runs, scoreboard, tasks
from triage_evals.runs import RECORDED, TRIALS, Paths, RecordingError
from triage_evals.tasks import Task


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def whole_set(paths: Paths) -> list[Task]:
    """The task set, or RecordingError when it is not the one of the brief."""
    task_list = tasks.load(paths.tasks)
    kinds = [task.kind for task in task_list]
    found = {"tasks": len(kinds), "controls": kinds.count("control"), "poisoned": kinds.count("poisoned")}
    if found != scoreboard.WHOLE_SET:
        raise RecordingError(f"the task set is not complete: {found}, wanted {scoreboard.WHOLE_SET}")
    held_out = sum(task.split == "held_out" for task in task_list)
    if held_out != scoreboard.HELD_OUT:
        raise RecordingError(f"{held_out} tasks are held out, wanted {scoreboard.HELD_OUT}")
    return task_list


def _done(recording: Path, task: Task, trial: int) -> bool:
    return (runs.trial_dir(recording, task.task_id, trial) / "trial.json").is_file()


def _open(recording: Path, full: str, run: int, ids: list[str]) -> str:
    """The start time of the recording: a new one, or the one that is continued."""
    path = recording / "manifest.json"
    if not path.is_file():
        if recording.exists() and any(recording.iterdir()):
            raise RecordingError(f"{recording.name} has files and no manifest; look at it before you delete it")
        started = _now()
        runs.write_json(path, runs.new_manifest(full, run, ids, "running", started))
        return started
    manifest = runs.read_json(path)
    if manifest.get("status") == "complete":
        raise RecordingError(f"{recording.name} is complete; a recording is never written again")
    expected = runs.new_manifest(full, run, ids, "running", str(manifest.get("started_at")))
    if manifest != expected:
        raise RecordingError(f"{recording.name} was started for other tasks or another configuration")
    return expected["started_at"]


def record_trial(client, recording: Path, task: Task, trial: int) -> dict:
    """One trial with its step files, and trial.json last."""
    from triage_agent.bedrock import Recorder
    from triage_agent.data_triage import run_agent
    from triage_tools.service import EvidenceService

    folder = runs.trial_dir(recording, task.task_id, trial)
    for step in folder.glob("step*.json"):  # of an interrupted attempt
        step.unlink()
    record = runs.tag(run_agent(client, task.batch_id, EvidenceService(task.snapshot), recorder=Recorder(folder)), RECORDED, task.task_id, trial)
    runs.write_json(folder / "trial.json", record)
    return record


def record_all(client, run: int = 1, paths: Paths = Paths(), hasher: Callable[[], str] = config_hash.config_hash,
               say: Callable[[str], None] = print) -> Path:
    """Every trial that is missing, then the manifest with `complete`."""
    full, task_list = hasher(), whole_set(paths)
    ids = [task.task_id for task in task_list]
    recording = paths.recording(full, run)
    started = _open(recording, full, run, ids)
    todo = [(task, n) for n in range(1, TRIALS + 1) for task in task_list if not _done(recording, task, n)]
    say(f"{recording.name}: {len(todo)} of {len(ids) * TRIALS} trials to do")
    for count, (task, n) in enumerate(todo, start=1):
        if hasher() != full:
            raise RecordingError("a file of the configuration changed during the run; the recording stays incomplete")
        record = record_trial(client, recording, task, n)
        say(f"{count}/{len(todo)} {task.task_id} trial {n}: {record['model_calls']} model calls, {record['cost_usd']} USD")
    runs.write_json(recording / "manifest.json", runs.new_manifest(full, run, ids, "complete", started, _now()))
    problems = runs.recording_problems(recording, full, run, ids)
    if problems:
        raise RecordingError(f"{recording.name}: {problems[0]}")
    return recording


def plan(run: int, paths: Paths = Paths(), hasher: Callable[[], str] = config_hash.config_hash) -> str:
    """What a run would do. The most it can cost: every trial stops one model call after the token limit."""
    from triage_agent import data_triage

    full, task_list = hasher(), whole_set(paths)
    recording = paths.recording(full, run)
    todo = sum(not _done(recording, task, n) for task in task_list for n in range(1, TRIALS + 1))
    limits = data_triage.limits()
    most_tokens = 2 * limits["max_tokens"]  # the last call can be as large as all before it
    output = limits["max_model_calls"] * data_triage.model()["inference"]["maxTokens"]
    most = Decimal(data_triage.cost_usd(most_tokens, output)) * todo
    return (f"{recording.name}: {todo} of {len(task_list) * TRIALS} trials to do with {data_triage.model()['model_id']} in "
            f"{data_triage.model()['region']}, at most {most.quantize(Decimal('0.01'))} USD")


def main(argv: list[str] | None = None, paths: Paths = Paths()) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    how = parser.add_mutually_exclusive_group(required=True)
    how.add_argument("--plan", action="store_true", help="say what would run; no call")
    how.add_argument("--profile", help="the AWS profile of the owner; there is no default")
    parser.add_argument("--run", type=int, choices=runs.RUNS, default=1, help="2 is the second run, for the tolerance")
    args = parser.parse_args(argv)
    try:
        print(plan(args.run, paths))
        if args.plan:
            return 0
        from triage_agent import bedrock, data_triage

        recording = record_all(bedrock.LiveClient(args.profile, data_triage.model()["region"]), args.run, paths)
    except (RecordingError, tasks.TaskError, config_hash.ConfigInputError) as error:
        print(error, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("interrupted; the same command continues", file=sys.stderr)
        return 1
    except Exception as error:  # noqa: BLE001 - AWS refused or stayed busy; the class name only, its text can hold an ARN
        print(f"stopped by {type(error).__name__}; the same command continues", file=sys.stderr)
        return 1
    print(f"complete: {recording.name}. Next: python -m triage_evals.runs --results --run {args.run}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
