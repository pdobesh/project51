"""Recordings, results files and the trials of all three configurations. README.md describes the files.

    python -m triage_evals.runs --baseline      configuration A over the task set -> results/rules.json
    python -m triage_evals.runs --results [--run 2]
                                                replay the recordings of the current hash -> results/<cfg>.json

Only configuration B is recorded. A is the rules, computed again every time. D is code over A and B: the router
gives the agent no hint, so the agent of D would send the same requests as the agent of B, and D takes B's trial
with the same number (Brief 10, evals/configs.py). For this reason a change of the rules in Brief 12 needs new
results files but no new live run, also when it sends another task to the agent.

Two kinds of files, and the gate compares both with a fresh replay:
- a recording is what happened live: the model's answers and, in trial.json, the trial record of the live run;
- a results file is derived from the recordings and the rules, and can be written again at no cost.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from triage_evals import config_hash, metrics, rules, tasks
from triage_evals.tasks import Task

ROOT = Path(__file__).resolve().parents[1]
SCHEMA_VERSION = 1
RUNS = (1, 2)  # the second run of the same configuration only measures the tolerance
RECORDED, TRIALS = "B", metrics.TRIALS["B"]
MANIFEST_KEYS = {"schema_version", "config", "config_hash", "run", "status", "trials_per_task", "tasks", "started_at", "finished_at"}
Replay = Callable[[Path, Task], dict]
FILE_BUSY_S = (0.2, 1, 5)


class RecordingError(RuntimeError):
    """A recording is not complete, or it does not replay."""


@dataclass(frozen=True)
class Paths:
    """Where the evaluation reads and writes. Tests use another root."""

    root: Path = ROOT

    @property
    def tasks(self) -> Path:
        return self.root / tasks.TASK_SET

    @property
    def results(self) -> Path:
        return self.root / "evals/data_incident/results"

    @property
    def reference(self) -> Path:
        return self.root / "evals/data_incident/reference.json"

    @property
    def readme(self) -> Path:
        return self.root / "README.md"

    def recording(self, full_hash: str, run: int = 1) -> Path:
        return self.root / "evals/data_incident/recordings" / run_name(full_hash, run)

    def results_file(self, full_hash: str, run: int = 1) -> Path:
        return self.results / f"{run_name(full_hash, run)}.json"

    @property
    def baseline(self) -> Path:
        return self.results / "rules.json"


def run_name(full_hash: str, run: int = 1) -> str:
    return config_hash.short(full_hash) + ("" if run == 1 else f".run{run}")


def trial_dir(recording: Path, task_id: str, trial: int) -> Path:
    return Path(recording) / task_id / f"trial{trial}"


def canonical(value: object) -> str:
    """One text per value, so a replayed record compares with one that went through a file."""
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


def write_json(path: Path, value: object) -> None:
    """The whole file or none of it: half a trial.json, cut off by an interruption, would count as a finished trial."""
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(f"{path.name}.part")
    part.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    for wait in FILE_BUSY_S:
        try:
            os.replace(part, path)
            return
        except PermissionError:  # Windows: a virus scanner or an editor still has one of the two open
            time.sleep(wait)
    os.replace(part, path)


def read_json(path: Path) -> dict:
    """A JSON object, or RecordingError. The content is not quoted: recordings hold untrusted text."""
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise RecordingError(f"{Path(path).name} is missing or cannot be read ({type(error).__name__})") from None
    if not isinstance(value, dict):
        raise RecordingError(f"{Path(path).name} is not an object")
    return value


# --- the manifest of a recording --------------------------------------------------------------------------


def new_manifest(full_hash: str, run: int, task_ids: list[str], status: str, started_at: str, finished_at: str | None = None) -> dict:
    """The live runner writes it first with status `running` and last with `complete`, never the other way."""
    return {"schema_version": SCHEMA_VERSION, "config": config_hash.short(full_hash), "config_hash": full_hash, "run": run,
            "status": status, "trials_per_task": TRIALS, "tasks": sorted(task_ids), "started_at": started_at, "finished_at": finished_at}


def manifest_problems(manifest: dict, full_hash: str, run: int, task_ids: list[str]) -> list[str]:
    """Why this is not a complete recording of these tasks for this hash."""
    if set(manifest) != MANIFEST_KEYS:
        return ["the manifest has other keys than triage_evals/README.md describes"]
    out = []
    if manifest["config_hash"] != full_hash or manifest["config"] != config_hash.short(full_hash):
        out.append("the manifest names another configuration hash")
    if manifest["schema_version"] != SCHEMA_VERSION or manifest["run"] != run:
        out.append("the manifest has another schema version or run number")
    if manifest["status"] != "complete":
        out.append(f"the status is {str(manifest['status'])[:20]!r}, not 'complete'")
    if manifest["trials_per_task"] != TRIALS:
        out.append(f"the manifest does not say {TRIALS} trials per task")
    if manifest["tasks"] != sorted(task_ids):
        out.append("the recorded tasks are not the tasks of the task set")
    return out


def recording_problems(recording: Path, full_hash: str, run: int, task_ids: list[str]) -> list[str]:
    try:
        out = manifest_problems(read_json(recording / "manifest.json"), full_hash, run, task_ids)
    except RecordingError as error:
        return [str(error)]
    wanted = [trial_dir(recording, task_id, n) for task_id in task_ids for n in range(1, TRIALS + 1)]
    missing = [f"{d.parent.name}/{d.name}" for d in wanted if not (d / "trial.json").is_file()]
    if missing:
        out.append(f"{len(missing)} recorded trial(s) missing, first {missing[0]}")
    return out


# --- trials -----------------------------------------------------------------------------------------------


def tag(record: dict, config: str, task_id: str, trial: int) -> dict:
    return {**record, "task_id": task_id, "config": config, "trial": trial}


def rules_trials(task_list: list[Task]) -> list[dict]:
    return [tag(rules.run_rules(task.snapshot), "A", task.task_id, 1) for task in task_list]


def compose(task_list: list[Task], agent_trials: list[dict]) -> list[dict]:
    """The trials of A, B and D, from the rules and the recorded trials of B."""
    a = rules_trials(task_list)
    of_rules = {t["task_id"]: t for t in a}
    routed = {task.task_id for task in task_list if rules.needs_agent(task.snapshot)}
    d = [{**t, "config": "D"} for t in agent_trials if t["task_id"] in routed]
    d += [tag(of_rules[task.task_id], "D", task.task_id, n) for task in task_list if task.task_id not in routed for n in range(1, TRIALS + 1)]
    return sorted([*a, *agent_trials, *d], key=lambda t: (t["config"], t["task_id"], t["trial"]))


def replay_agent(directory: Path, task: Task) -> dict:
    """One recorded trial through the current agent code: no AWS, no network."""
    from triage_agent.bedrock import ReplayClient
    from triage_agent.data_triage import run_agent
    from triage_tools.service import EvidenceService

    client = ReplayClient(directory)
    record = run_agent(client, task.batch_id, EvidenceService(task.snapshot))
    if client.remaining:
        raise RecordingError(f"{client.remaining} recorded model call(s) were not used")
    return record


def replay_trial(recording: Path, task: Task, number: int, replay: Replay = replay_agent) -> tuple[dict | None, str | None]:
    """One trial of B again, and where it differs from the trial record of the live run. No trial when the replay stops."""
    directory, name = trial_dir(recording, task.task_id, number), f"{task.task_id} trial {number}"
    try:
        recorded = read_json(directory / "trial.json")
        trial = tag(replay(directory, task), RECORDED, task.task_id, number)
    except Exception as error:  # noqa: BLE001 - whatever stops a replay, the trial is not reproduced
        return None, f"{name}: {type(error).__name__}: {str(error)[:200]}"
    if canonical(trial) == canonical(recorded):
        return trial, None
    keys = sorted(k for k in {*trial, *recorded} if canonical(trial.get(k)) != canonical(recorded.get(k)))
    return trial, f"{name}: the replay gives another {', '.join(keys) or 'record'}"


def replay_trials(recording: Path, task_list: list[Task], replay: Replay = replay_agent) -> tuple[list[dict], list[str]]:
    """Every trial of B again, and every problem of replay_trial()."""
    pairs = [replay_trial(recording, task, n, replay) for task in task_list for n in range(1, TRIALS + 1)]
    return [trial for trial, _ in pairs if trial is not None], [problem for _, problem in pairs if problem is not None]


# --- results files ----------------------------------------------------------------------------------------


def results_body(trials: list[dict], full_hash: str | None, run: int = 1) -> dict:
    return {"schema_version": SCHEMA_VERSION, "task_set": tasks.TASK_SET, "config_hash": full_hash,
            "config": config_hash.short(full_hash) if full_hash else None, "run": run,
            "rules_hash": config_hash.short(config_hash.rules_hash(), config_hash.RULES_PREFIX), "trials": trials}


def report(results: dict, task_list: list[Task]) -> dict:
    """What the scoreboard shows of a results file: the counts and the hashes they belong to."""
    return {"task_set": results["task_set"], "config": results["config"], "rules_hash": results["rules_hash"],
            "metrics": metrics.compute(results["trials"], task_list)}


def current_report(paths: Paths = Paths(), hasher: Callable[[], str] = config_hash.config_hash) -> dict | None:
    """The report for the current configuration, or None when it has no results file yet."""
    try:
        path = paths.results_file(hasher())
    except config_hash.NotReady:
        return None
    return report(read_json(path), tasks.load(paths.tasks)) if path.is_file() else None


def write_results(run: int, paths: Paths = Paths(), replay: Replay = replay_agent, hasher: Callable[[], str] = config_hash.config_hash) -> Path:
    """Refuses unless the recording is complete and replays without a difference."""
    full, task_list = hasher(), tasks.load(paths.tasks)
    recording = paths.recording(full, run)
    problems = recording_problems(recording, full, run, [t.task_id for t in task_list])
    if not problems:
        agent_trials, problems = replay_trials(recording, task_list, replay)
    if problems:
        raise RecordingError(f"{recording.name}: {len(problems)} problem(s), first: {problems[0]}")
    write_json(paths.results_file(full, run), results_body(compose(task_list, agent_trials), full, run))
    return paths.results_file(full, run)


def write_baseline(paths: Paths = Paths()) -> Path:
    task_list = tasks.load(paths.tasks)
    if not task_list:
        raise RecordingError(f"{tasks.TASK_SET}/ has no task: the baseline runs on recorded tasks only")
    write_json(paths.baseline, results_body(rules_trials(task_list), None))
    return paths.baseline


def main(argv: list[str] | None = None, paths: Paths = Paths()) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    what = parser.add_mutually_exclusive_group(required=True)
    what.add_argument("--baseline", action="store_true", help="configuration A over the task set; prints its counts")
    what.add_argument("--results", action="store_true", help="replay the recordings and write the results file")
    parser.add_argument("--run", type=int, choices=RUNS, default=1)
    args = parser.parse_args(argv)
    if args.baseline and args.run != RUNS[0]:
        parser.error("--run 2 belongs to --results: the baseline has no second run")
    try:
        path = write_baseline(paths) if args.baseline else write_results(args.run, paths)
    except (RecordingError, tasks.TaskError, config_hash.ConfigInputError) as error:
        print(error, file=sys.stderr)
        return 1
    print(f"written: {path.relative_to(paths.root).as_posix()}")
    if args.baseline:
        counts = metrics.compute(read_json(path)["trials"], tasks.load(paths.tasks), ("A",))
        print(json.dumps(counts["A"], indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
