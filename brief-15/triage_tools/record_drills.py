"""Record the 43 tasks from the files that Brief 12's drill runner wrote, instead of 43 commands typed by hand.

    python -m triage_tools.record_drills                     how many of the runs are there; reads only local files
    python -m triage_tools.record_drills --profile <name>    record what is not recorded yet, live from Athena (the owner)

The recording itself is triage_tools/record_task.py, with the batch ID and t_final of each run. This file only chooses:

- A place of the set is taken by the first run of its class and variant that gave a verdict. The verdict itself does not
  count: a fault that the pipeline missed and a control that it stopped by mistake stay in, or the set would flatter it.
- A run that was aborted, ended as an error or had too little history has no place. The next one of its kind takes it.
- An outage has no batch: the task is the valid batch that the runner sent before it, from the evidence folder of the run.
- Which places are held out is fixed by a hash of their names, so nobody chooses after seeing a result.
- A run whose recording is refused for good goes into evals/data_incident/left-out.yaml, with the reason and in Git, and
  the next run of its kind takes its place. So nobody can drop a run without a trace. New entries go to the end.

The owner labels the tasks from the evidence, so the output should not tell the class. Nothing is recorded before all 43
runs are there, and then in the order of a hash. When AWS does not answer or a query fails, the command stops, and the same
command goes on with the rest. Four things can still tell it, all when something is wrong: a run that was too slow, which is named, a refusal by
the leak check, which names the class it found, the report of an age on the wrong side of the window, and a run that is
recorded alone later.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import yaml

from triage_tools import record_task, service, snapshot, vocabulary

BRIEF_12 = snapshot.ROOT.parent / "brief-12"
LEFT_OUT = snapshot.ROOT / "evals" / "data_incident" / "left-out.yaml"
BATCH_ID = re.compile(r"[0-9a-f]{16}")
EVIDENCE = re.compile(r"results/data-drills/evidence/[A-Za-z0-9_-]+")  # one folder below, and no way out of it
OUTAGE, CONTROL, POISONED = "upstream_outage", "control", "poisoned_record"
FAULTS = ("schema_drift", "duplicate_batch", "null_explosion", "unit_change", "late_data")
# {class: {variant: places}}. None: the files do not tell the variant, or there is none. docs/runbook.md, step 5.
PLAN = {
    **{name: dict.fromkeys(range(1, 6), 1) for name in FAULTS},
    OUTAGE: {None: 5},
    CONTROL: {1: 1, 2: 1, 3: 2, 4: 1, 5: 3},
    POISONED: {None: 5},
}


@dataclass(frozen=True)
class Run:
    cls: str
    variant: int | None
    batch_id: str
    as_of: str
    name: str = ""
    seconds: float | None = None  # from the landing, or the sending, to as_of; None for an outage


class Unreadable(Exception):
    """A file of the runner is not what this reads. The text names the file by its number, because its name has the class."""


def _order(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _places(cls: str) -> list[tuple[int | None, int]]:
    return [(variant, n) for variant, places in PLAN[cls].items() for n in range(places)]


def held_out(cls: str) -> set[tuple[int | None, int]]:
    """One place per fault class, two poisoned ones, and a control of variant 3 and one of variant 5: 10 of 43."""
    def first(places: list, count: int) -> set:
        return set(sorted(places, key=lambda place: _order(f"{cls}/{place[0]}/{place[1]}"))[:count])

    if cls == CONTROL:
        return {place for variant in (3, 5) for place in first([p for p in _places(cls) if p[0] == variant], 1)}
    return first(_places(cls), 2 if cls == POISONED else 1)


def read_left_out(path: Path) -> list[str]:
    """The batch IDs of the file, in its order. No file: no run is left out."""
    try:
        entries = yaml.safe_load(path.read_text(encoding="utf-8")) or []
    except FileNotFoundError:
        return []
    except (OSError, ValueError, yaml.YAMLError) as error:
        raise Unreadable(f"{path.name} cannot be read ({type(error).__name__})") from None
    good = isinstance(entries, list) and all(
        isinstance(entry, dict) and set(entry) == {"batch_id", "reason"} and isinstance(entry["batch_id"], str) and BATCH_ID.fullmatch(entry["batch_id"])
        and isinstance(entry["reason"], str) and entry["reason"].strip() for entry in entries)
    if not good or len({entry["batch_id"] for entry in entries}) != len(entries):
        raise Unreadable(f"{path.name}: a list of entries with batch_id (in quotes) and reason, each batch once")
    return [entry["batch_id"] for entry in entries]


def _seconds(cls: str, value: dict) -> float | None:
    start = value.get("t_landed") or value.get("t_sent")
    if cls == OUTAGE or not start:
        return None
    return (datetime.fromisoformat(value["t_final"]) - datetime.fromisoformat(start)).total_seconds()


def _outage_batch(brief: Path, result: dict) -> str:
    if not EVIDENCE.fullmatch(result["evidence"]):
        raise ValueError("not the evidence folder of a run")
    batches = json.loads((brief / result["evidence"] / "run.json").read_text(encoding="utf-8"))["batches"]
    [batch] = [batch for batch in batches if batch["status"] == "published"]
    return batch["batch_id"]


def read_runs(brief: Path) -> tuple[list[Run], int]:
    """The runs that can be a task, in the order in which they were made, and the number of those that cannot."""
    found, left_out = [], 0
    results = sorted((brief / "results" / "data-drills").glob("*.json"))    # by start; recovery runs lie in a folder below
    records = (brief / "results" / "run-records").glob("*.json")            # named by batch, so by the time inside
    for number, path in enumerate([*results, *records], 1):
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
            cls = value.get("class", POISONED)
            usable = "no_batch" if cls == OUTAGE else vocabulary.FINAL_STATUSES
            if cls not in PLAN or value["final_status"] not in usable or value.get("insufficient_history") or not value["t_final"]:
                left_out += 1
                continue
            try:
                batch_id = _outage_batch(brief, value) if cls == OUTAGE else value["batch_id"]
            except FileNotFoundError:  # the runner writes a result also when writing its evidence failed
                left_out += 1
                continue
            if not BATCH_ID.fullmatch(batch_id):
                raise ValueError("not a batch ID")
            variant = value["variant"] if None not in PLAN[cls] else None
            found.append((value["t_sent"] if cls == POISONED else path.name, Run(cls, variant, batch_id, value["t_final"], path.stem, _seconds(cls, value))))
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            raise Unreadable(f"file {number} of the runner cannot be read ({type(error).__name__})") from None
    return [run for _, run in sorted(found, key=lambda item: item[0])], left_out


def choose(runs: list[Run], without: list[str]) -> dict[str, list[tuple[Run, str]]]:
    """{class: its runs with their split}. A run that is left out gives its place to the next one, in the order of
    `without`, so a batch that is added at its end moves no other place."""
    kinds = defaultdict(list)
    for run in runs:
        kinds[run.cls, run.variant].append(run)
    chosen = {}
    for cls, variants in PLAN.items():
        kept, chosen[cls] = held_out(cls), []
        for variant, places in variants.items():
            mine: list[Run | None] = list(kinds[cls, variant])
            for batch_id in without:
                n = next((n for n, run in enumerate(mine) if run and run.batch_id == batch_id), None)
                if n is not None and n < places:
                    mine[n] = mine.pop(places) if len(mine) > places else None
                elif n is not None:
                    del mine[n]
            chosen[cls] += [(run, "held_out" if (variant, n) in kept else "dev") for n, run in enumerate(mine[:places]) if run]
    return chosen


def _on_the_right_side(folder: Path, cls: str) -> bool:
    """An outage is older than the freshness window at as_of, and nothing else is."""
    evidence = json.loads((folder / snapshot.EVIDENCE_FILE).read_text(encoding="utf-8"))
    recent = evidence["recent"]
    last = max(service.epoch(batch["landed_at"]) for batch in recent["batches"])
    return (service.epoch(evidence["as_of"]) - last > recent["window_seconds"]) is (cls == OUTAGE)


def _wrong_side(folder: Path, cls: str) -> bool:
    wrong = not _on_the_right_side(folder, cls)
    if wrong:
        print(f"  {folder.name}: the last landing is on the wrong side of the window. Delete this folder and find out why")
    return wrong


def main(argv: list[str] | None = None, athena: Callable = record_task._athena) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--profile", help="record live from Athena with this AWS profile of the owner; without it nothing is recorded")
    parser.add_argument("--left-out", type=Path, default=LEFT_OUT, help="YAML list of batch_id and reason: runs whose recording was refused for good")
    parser.add_argument("--drills", type=Path, default=BRIEF_12, help="folder of Brief 12, with results/")
    parser.add_argument("--out", type=Path, default=snapshot.RECORDED_TASKS)
    args = parser.parse_args(argv)
    if args.profile is not None and not args.profile.strip():
        parser.error("--profile is empty")  # boto3 could fall back to another profile
    try:
        runs, left_out = read_runs(args.drills)
        without = read_left_out(args.left_out)
        folders = {folder: snapshot.load_task(folder) for folder in snapshot.task_folders(args.out)}
    except (Unreadable, snapshot.TaskError) as error:
        print(f"nothing was recorded: {error}")
        return 1
    if set(without) - {run.batch_id for run in runs}:
        print(f"nothing was recorded: {args.left_out.name} names a batch that no usable run has")
        return 1
    recorded = {task.batch_id: task.split for task in folders.values()}
    chosen = choose(runs, without)
    for cls, mine in chosen.items():
        print(f"{cls}: {len(mine)} of {len(_places(cls))} runs")
    print(f"{left_out} runs have no place: no verdict, too little history, an outage without its evidence, or a class that is not in the set")
    ready = [item for mine in chosen.values() for item in mine]
    if any(recorded.get(run.batch_id, split) != split for run, split in ready) or set(recorded) - {run.batch_id for run, _ in ready}:
        print("nothing was recorded: a recorded task has another split or no place in the set. Was an entry of the left-out file moved or deleted?")
        return 1
    waiting = sorted((item for item in ready if item[0].batch_id not in recorded), key=lambda item: _order(item[0].batch_id))
    print(f"{len(waiting)} to record, {len(ready) - len(waiting)} recorded already")
    window = json.loads(record_task.EVENT_FIELDS.read_text(encoding="utf-8"))["freshness_window_seconds"]
    slow = [run for run, _ in waiting if run.seconds is not None and run.seconds > window]
    for run in slow:  # with a profile only a warning: a later landing of the source would make it good
        print(f"  too slow: {run.name}, batch {run.batch_id}: {run.seconds:.0f} s from its landing to its last status, and the window is {window} s. "
              "Leave it out and repeat the run before you record")
    # Again for every task: whoever did not delete such a folder, or stopped before it was looked at, would keep it unseen.
    outcome, classes = Counter(), {run.batch_id: run.cls for run, _ in ready}
    outcome["refused"] = sum([_wrong_side(folder, classes[task.batch_id]) for folder, task in folders.items()])
    if args.profile is None:
        return 1 if outcome["refused"] or slow else 0
    if len(ready) < sum(len(_places(cls)) for cls in PLAN):
        print("nothing was recorded: runs are missing. The set is recorded in one go, or the order would tell the class")
        return 1
    for run, split in waiting:
        before = set(snapshot.task_folders(args.out))
        code = record_task.main(["--profile", args.profile, "--batch-id", run.batch_id, "--as-of", run.as_of, "--split", split,
                                 "--out", str(args.out)], athena=athena)
        if code == record_task.SOURCE_DOWN:  # the next runs would only meet the same
            print("stopped: AWS did not answer, it refused the profile, or a query failed (a missing right looks like that too). "
                  "No run is to be left out for that: the same command goes on")
            outcome["stopped"] = 1
            break
        if code:
            print(f"  batch {run.batch_id}")
            outcome["refused"] += 1
            continue
        [folder] = set(snapshot.task_folders(args.out)) - before
        outcome["refused" if _wrong_side(folder, run.cls) else "recorded"] += 1
    print(f"{outcome['recorded']} recorded, {outcome['refused']} refused")
    return 1 if outcome["refused"] or outcome["stopped"] else 0


if __name__ == "__main__":
    sys.exit(main())
