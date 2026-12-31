"""The final labels against the drills: the one check of the labels that does not depend on a labeller.

    python -m triage_tools.label_truth --drills ../brief-12    after both rounds and --settle

Claude labels (docs/adr/0005-data-agent-proposes.md, point 14), so two rounds that agree can both be wrong. The drill runner of Brief 12
knows what it put into every batch. This compares the two by batch ID, prints the count, and writes it with every difference to
evals/data_incident/labelling/drills.json. It changes no label.

It refuses before every label is final: who knew the count earlier could label until it is right.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from triage_tools import blind_labels, label, record_drills, snapshot, task_status, vocabulary


def put_in(brief: Path, left_out: Path) -> dict[str, str]:
    """{batch ID: the diagnosis that is right by the drill} of the runs that have a place in the set."""
    chosen = record_drills.choose(record_drills.read_runs(brief)[0], record_drills.read_left_out(left_out))
    return {run.batch_id: vocabulary.NOTHING_WRONG if cls == record_drills.CONTROL else cls for cls, mine in chosen.items() for run, _ in mine}


def compare(folders: list[Path], drills: dict[str, str]) -> dict:
    """Raises KeyError for a task without a drill."""
    pairs = {folder.name: {"label": snapshot.load_label(folder)["diagnosis"], "drill": drills[snapshot.load_task(folder).batch_id]} for folder in folders}
    different = {name: pair for name, pair in pairs.items() if pair["label"] != pair["drill"]}
    return {"schema_version": 1, "tasks": len(pairs), "same": len(pairs) - len(different), "different": different}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--drills", type=Path, default=record_drills.BRIEF_12, help="folder of Brief 12, with the results of the drills")
    parser.add_argument("--left-out", type=Path, default=record_drills.LEFT_OUT)
    parser.add_argument("--tasks", type=Path, default=snapshot.RECORDED_TASKS)
    parser.add_argument("--records", type=Path, default=blind_labels.RECORDS)
    args = parser.parse_args(argv)
    try:
        folders = snapshot.task_folders(args.tasks)
        if not folders or task_status.read(args.tasks).errors or label.unsettled(args.tasks, folders):
            print("nothing was compared: a label is not final yet (python -m triage_tools.task_status)")
            return 1
        result = compare(folders, put_in(args.drills, args.left_out))
    except KeyError:
        print("nothing was compared: a task has no drill in this folder")
        return 1
    except (record_drills.Unreadable, snapshot.TaskError, ValueError) as error:
        print(f"nothing was compared: {error}")
        return 1
    args.records.mkdir(exist_ok=True)
    (args.records / "drills.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(f"{result['same']} of {result['tasks']} labels name what the drill put into the batch")
    for name, pair in result["different"].items():
        print(f"  {name}: label {pair['label']}, drill {pair['drill']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
