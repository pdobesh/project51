"""The live run of configuration B: the only program of the evaluation that calls a model. The owner starts it.

    python -m triage_evals.live --plan [--run 2]              what would run, the most it can cost, and why a start would be refused; no call
    python -m triage_evals.live --profile NAME [--run 2]      record three trials of every task

It calls Amazon Bedrock and nothing else: the evidence comes from the recorded snapshots, so no gateway, no Athena
and no switch is involved. It needs boto3, which is not in requirements-ci.txt, and a profile that may invoke the
model of triage_agent/model.yaml.

A run takes hours (10 requests per minute), so it can be interrupted at any moment and started again with the same
command. A trial counts from the moment its trial.json exists; that file is written last. The step files of a trial
without one are deleted and the trial is made again. A finished trial is never made again, whatever its answer
was: choosing between two answers would be cherry-picking.

What would waste the money is found before more of it is spent:
- a call without an answer of the model (network, proxy, throttling) is made again up to six times; then the run stops
  and the trial has no record, so it is made again later and never counts as an answer (triage_agent/bedrock.py);
- every trial is replayed as soon as it is finished, and the finished ones again when a run goes on. The gate refuses a
  recording that does not replay, so the run stops at the first one;
- it refuses to start when the task set is not the whole one, when the configuration has a complete recording, when
  another process writes the same recording, as run 2 when run 1 of the same configuration is not complete, and when a
  recording of another configuration is not finished: the command would begin a new one and pay for all trials again;
- it stops when a file of the configuration changes while it runs.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import sys
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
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


def _open(recording: Path, full: str, run: int, ids: list[str], write: bool = True) -> str:
    """The start time of the recording: a new one, or the one that is continued. Without `write` it only checks."""
    path = recording / "manifest.json"
    if not path.is_file():
        left = f"{path.name}.part"  # of a start that was cut off before the first call; writing the manifest replaces it
        if recording.exists() and any(file.name != left for file in recording.iterdir()):
            raise RecordingError(f"{recording.name} has files and no manifest; look at it before you delete it")
        started = _now()
        if write:
            runs.write_json(path, runs.new_manifest(full, run, ids, "running", started))
        return started
    manifest = runs.read_json(path)
    if manifest.get("status") == "complete":
        raise RecordingError(f"{recording.name} is complete; a recording is never written again")
    expected = runs.new_manifest(full, run, ids, "running", str(manifest.get("started_at")))
    if manifest != expected:
        raise RecordingError(f"{recording.name} was started for other tasks or another configuration")
    return expected["started_at"]


def unfinished(paths: Paths, full: str) -> list[str]:
    """Recordings of other configurations that were started and not finished. A changed file of the configuration gives
    another folder name, so the command that should go on with a recording would begin a new one."""
    own = {paths.recording(full, run) for run in runs.RUNS}
    manifests = sorted(paths.recording(full).parent.glob("*/manifest.json"))
    return [path.parent.name for path in manifests if path.parent not in own and runs.read_json(path).get("status") != "complete"]


@contextmanager
def alone(recording: Path) -> Iterator[None]:
    """One process at a time writes a recording: a second one would delete the steps of the trial that the first is making,
    and pay for the same trials. The system frees the lock when the process ends, however it ends. The file lies outside
    of the repository."""
    name = hashlib.sha256(str(recording.resolve()).encode("utf-8")).hexdigest()[:16]
    with (Path(tempfile.gettempdir()) / f"triage-live-{name}.lock").open("a+b") as file:
        try:
            if os.name == "nt":
                import msvcrt

                file.seek(0)
                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise RecordingError(f"another process is writing {recording.name}; look for the terminal where it runs") from None
        try:
            yield
        finally:
            if os.name == "nt":  # closing the file frees it too, but not at once
                file.seek(0)
                msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)


def check_finished(recording: Path, task_list: list[Task]) -> None:
    """RecordingError when a finished trial does not replay. Called before the first call of a run that goes on."""
    done = [(task, n) for task in task_list for n in range(1, TRIALS + 1) if _done(recording, task, n)]
    problems = [problem for task, n in done if (problem := runs.replay_trial(recording, task, n)[1])]
    if problems:
        raise RecordingError(f"{recording.name}: {len(problems)} of {len(done)} finished trials do not replay, first: {problems[0]}. "
                             "No call was made. The code or the evidence changed, or the files of the trial are damaged")


def record_trial(client, recording: Path, task: Task, trial: int) -> dict:
    """One trial with its step files, and trial.json last. RecordingError when it does not replay."""
    from triage_agent.bedrock import Recorder
    from triage_agent.data_triage import run_agent
    from triage_tools.service import EvidenceService

    folder = runs.trial_dir(recording, task.task_id, trial)
    for step in folder.glob("step*.json"):  # of an interrupted attempt
        step.unlink()
    record = runs.tag(run_agent(client, task.batch_id, EvidenceService(task.snapshot), recorder=Recorder(folder)), RECORDED, task.task_id, trial)
    runs.write_json(folder / "trial.json", record)
    problem = runs.replay_trial(recording, task, trial)[1]
    if problem:
        raise RecordingError(f"{problem}. The gate would refuse the recording, so the run stops here")
    return record


@contextmanager
def may_start(paths: Paths, full: str, run: int, task_list: list[Task]) -> Iterator[None]:
    """RecordingError when the run may not start or go on; otherwise the recording is ours alone during the block. The start and --plan
    both ask here, so the plan knows every reason of the start. Nothing of the recording is written."""
    ids = [task.task_id for task in task_list]
    recording = paths.recording(full, run)
    others = unfinished(paths, full)
    if others:
        raise RecordingError(f"{others[0]} is not finished, and the configuration is {config_hash.short(full)} now. No call was made. To go on "
                             "with it, put the changed file of triage_evals/config_inputs.yaml back. To pay for a whole new recording, move "
                             "that folder out of recordings/ first")
    if run != runs.RUNS[0]:  # the tolerance needs the same configuration twice
        first = runs.recording_problems(paths.recording(full), full, runs.RUNS[0], ids)
        if first:
            raise RecordingError(f"run {run} needs a complete run 1 of the same configuration, {config_hash.short(full)}: {first[0]}")
    with alone(recording):
        _open(recording, full, run, ids, write=False)
        check_finished(recording, task_list)
        yield


def record_all(client, run: int = 1, paths: Paths = Paths(), hasher: Callable[[], str] = config_hash.config_hash,
               say: Callable[[str], None] = print) -> Path:
    """Every trial that is missing, then the manifest with `complete`."""
    full, task_list = hasher(), whole_set(paths)
    with may_start(paths, full, run, task_list):
        return _record_missing(client, paths.recording(full, run), full, run, task_list, hasher, say)


def _record_missing(client, recording: Path, full: str, run: int, task_list: list[Task], hasher: Callable[[], str],
                    say: Callable[[str], None]) -> Path:
    ids = [task.task_id for task in task_list]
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
    """What a run would do. The most it can cost: every trial stops one model call after the token limit, and no trial makes
    more calls than triage_agent/limits.yaml allows (data_triage.run_agent)."""
    from triage_agent import data_triage

    full, task_list = hasher(), whole_set(paths)
    recording = paths.recording(full, run)
    todo = sum(not _done(recording, task, n) for task in task_list for n in range(1, TRIALS + 1))
    limits = data_triage.limits()
    most_tokens = 2 * limits["max_tokens"]  # the last call can be as large as all before it
    output = limits["max_model_calls"] * data_triage.model()["inference"]["maxTokens"]
    most = Decimal(data_triage.cost_usd(most_tokens, output)) * todo
    return (f"{recording.name}: {todo} of {len(task_list) * TRIALS} trials to do with {data_triage.model()['model_id']} in "
            f"{data_triage.model()['region']}, at most {todo * limits['max_model_calls']} model calls and {most.quantize(Decimal('0.01'))} USD\n"
            "not in these numbers: calls whose answer the network lost, and a trial that an interruption cut off; both are made again")


def refusal(run: int, paths: Paths = Paths(), hasher: Callable[[], str] = config_hash.config_hash) -> str | None:
    """Why a start would be refused now, in the words of the start, or None."""
    try:
        with may_start(paths, hasher(), run, whole_set(paths)):
            return None
    except RecordingError as error:
        return str(error)


def stopped_by(error: Exception) -> str:
    """The class of an error, with the code of AWS. The text only when it is ours: one of AWS can hold an ARN."""
    from triage_agent.bedrock import Throttled, Unreachable

    code = (getattr(error, "response", None) or {}).get("Error", {}).get("Code")
    more = str(error) if isinstance(error, (Throttled, Unreachable)) else code
    return f"{type(error).__name__} ({more})" if more else type(error).__name__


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
            refused = refusal(args.run, paths)
            if refused:
                print(f"a start would be refused now: {refused}")
            return 1 if refused else 0
        from triage_agent import bedrock, data_triage

        recording = record_all(bedrock.LiveClient(args.profile, data_triage.model()["region"]), args.run, paths)
    except (RecordingError, tasks.TaskError, config_hash.ConfigInputError) as error:
        print(error, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("interrupted; the same command continues", file=sys.stderr)
        return 1
    except Exception as error:  # noqa: BLE001 - AWS refused or stayed busy, or the network is gone
        print(f"stopped by {stopped_by(error)}. No finished trial is lost. When the reason is gone (sign in again, the right profile name, the "
              "network, a Python with boto3), the command goes on where it stopped", file=sys.stderr)
        return 1
    print(f"complete: {recording.name}. Next: " + ("the same command with --run 2; the reference of the gate needs both runs" if args.run == 1
                                                   else "python -m triage_evals.runs --results, then again with --run 2"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
