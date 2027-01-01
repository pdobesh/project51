"""How far the recorded task set is, against the plan of the brief (evals/data_incident/README.md).

    python -m triage_tools.task_status    exit 0 when the set is complete, 1 otherwise

For the time between recording and labelling. triage_evals.live only says that a set is not complete, and
triage_evals.tasks stops at the first label that is not finished; here every task is counted, finished or not.

A task counts for its diagnosis as soon as its label names one that fits the kind. So the table shows after the first
round which drills are still missing, while Brief 12 can still run them.

Of a held-out task nothing is printed that points to its diagnosis. The reasons why a label is not complete do that
("a poisoned task has one"), so they are printed for dev tasks only.

Rounds that disagree are listed and are not an error: a disagreement stays in the label.
"""

from __future__ import annotations

import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from triage_tools import snapshot, vocabulary

HELD_OUT = 10
PLAN = {(kind, diagnosis): 8 if kind == "control" else 5 for kind, group in vocabulary.DIAGNOSES.items() for diagnosis in group}


@dataclass
class Status:
    recorded: int = 0
    splits: Counter = field(default_factory=Counter)
    labelled: Counter = field(default_factory=Counter)              # (kind, diagnosis) -> tasks
    not_complete: dict[str, str] = field(default_factory=dict)      # task ID -> why, or that it is held out
    one_round: list[str] = field(default_factory=list)
    disagree: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)                 # every one names the task folder

    def complete(self) -> bool:
        return not self.errors and not self.not_complete and dict(self.labelled) == PLAN and self.splits["held_out"] == HELD_OUT


def _label(folder: Path) -> tuple[dict, list[str]]:
    """The label as far as it is filled in, and what is still wrong with it."""
    try:
        return snapshot.load_label(folder), []
    except snapshot.TaskError as error:
        problems = [problem.removeprefix(f"{folder.name}/") for problem in error.problems]
    try:
        draft = yaml.safe_load((folder / snapshot.LABEL_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError, yaml.YAMLError):
        draft = None
    return draft if isinstance(draft, dict) else {}, problems


def read(root: Path) -> Status:
    status = Status()
    try:
        folders = snapshot.task_folders(root)
    except snapshot.TaskError as error:
        status.errors += error.problems
        return status
    status.recorded = len(folders)
    for folder in folders:
        try:
            task = snapshot.load_task(folder)
        except snapshot.TaskError as error:
            status.errors += error.problems
            continue
        status.splits[task.split] += 1
        label, problems = _label(folder)
        if problems:
            status.not_complete[folder.name] = "; ".join(problems) if task.split == "dev" else "held out: the reasons are not printed"
        answer = (label.get("kind"), label.get("diagnosis"))
        if answer in list(PLAN):  # a list compares; a draft can hold values that have no hash
            status.labelled[answer] += 1
        listed = label.get("rounds")
        rounds = [entry for entry in listed if isinstance(entry, dict)] if isinstance(listed, list) else []
        if len({str(entry.get("day")) for entry in rounds}) == 1 and not (len(rounds) > 1 and snapshot.one_day_is_enough(task.snapshot)):
            status.one_round.append(folder.name)
        answers = [(entry.get("diagnosis"), entry.get("culprit_column")) for entry in rounds]
        if any(given != answers[0] for given in answers):
            status.disagree.append(folder.name)
    return status


def text(status: Status) -> str:
    dev = snapshot.RECORDED_PLANNED - HELD_OUT
    lines = [f"recorded             {status.recorded} of {snapshot.RECORDED_PLANNED} tasks",
             f"split                dev {status.splits['dev']} of {dev}, held out {status.splits['held_out']} of {HELD_OUT}",
             "",
             "with a diagnosis in the label"]
    lines += [f"  {kind:<9} {diagnosis:<16} {status.labelled[kind, diagnosis]:>2} of {planned}" for (kind, diagnosis), planned in PLAN.items()]
    lines += ["", f"label not complete   {len(status.not_complete)}"]
    lines += [f"  {task_id}  {why}" for task_id, why in status.not_complete.items()]
    lines.append(f"one round            {len(status.one_round)}  {' '.join(status.one_round)}".rstrip())
    lines.append(f"rounds that disagree {len(status.disagree)}  {' '.join(status.disagree)}".rstrip())
    lines.append(f"load errors          {len(status.errors)}")
    lines += [f"  {error}" for error in status.errors]
    return "\n".join([*lines, "", f"the set is {'complete' if status.complete() else 'not complete'}"])


def main(root: Path = snapshot.RECORDED_TASKS) -> int:
    status = read(root)
    print(text(status))
    return 0 if status.complete() else 1


if __name__ == "__main__":
    sys.exit(main())
