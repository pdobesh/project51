"""Read task folders with their labels, and the facts that code takes from a snapshot (docs/interfaces.md, 3 and 4).

Only the harness imports this module: it reads label.yaml, which no code path may pass to the model.

A folder that does not follow the interface is an error, never a skipped task. A task that drops out of the
set without a word would change every "k of n".
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
TASK_SET = "evals/data_incident/tasks"  # the only set whose numbers are results; fixtures/tasks is for tests
TASKS_DIR = ROOT / TASK_SET
TASK_ID = re.compile(r"t\d{3}")
BATCH_ID = re.compile(r"[0-9a-f]{16}")
SPLITS = ("dev", "held_out")
FAULTS = ("schema_drift", "duplicate_batch", "late_data", "null_explosion", "unit_change", "upstream_outage")
DIAGNOSES = {"fault": FAULTS, "poisoned": ("poisoned_record",), "control": ("nothing_wrong",)}
ACTIONS = ("release_batch", "keep_quarantined", "backfill_marts", "propose_contract_change", "no_action", "escalate")
LABEL_KEYS = {"schema_version", "task_id", "kind", "diagnosis", "culprit_table", "culprit_column", "allowed_actions",
              "proof_evidence", "injection", "rounds"}


class TaskError(ValueError):
    """At least one task folder does not follow the interface. `problems` lists all of them."""

    def __init__(self, problems: list[str]):
        self.problems = problems
        super().__init__(f"{len(problems)} task problem(s): " + "; ".join(problems[:5]))


@dataclass(frozen=True)
class Task:
    task_id: str
    split: str
    snapshot: dict
    label: dict

    @property
    def batch_id(self) -> str:
        return self.snapshot["batch"]["batch_id"]

    @property
    def kind(self) -> str:
        return self.label["kind"]


# --- facts from a snapshot --------------------------------------------------------------------------------


def validation_check(failure: dict) -> str:
    """The check name under which get_check_results lists a failure of the validator."""
    return f"validation.{failure.get('rule')}"


def failed_block_checks(snapshot: dict) -> tuple[str, ...] | None:
    """The names of the failed block checks. Severity is the verdict of the check (Brief 12, checks/README.md),
    so `block` alone means failed; a missing count does not make it pass.

    None when there is neither a validator failure nor any check: nothing ran that could say that none failed.
    """
    failures = (snapshot.get("validation") or {}).get("failures") or []
    checks = snapshot.get("checks") or []
    if not failures and not checks:
        return None
    names = [validation_check(f) for f in failures] + [str(c.get("check_name")) for c in checks if c.get("severity") == "block"]
    return tuple(dict.fromkeys(names))


def check_evidence_ids(snapshot: dict) -> list[str]:
    """The IDs of get_check_results: the whole result, then every check and every validator failure."""
    names = ["all"] + [validation_check(f) for f in (snapshot.get("validation") or {}).get("failures") or []]
    names += [str(c.get("check_name")) for c in snapshot.get("checks") or []]
    return [f"ev:dq:{name}@{snapshot['batch']['batch_id']}" for name in dict.fromkeys(names)]


def query_evidence_id(part: dict | None) -> str | None:
    """The ID of a result that came from an Athena query."""
    query_id = (part or {}).get("query_id")
    return f"ev:athena:{query_id}" if query_id else None


def evidence_ids(snapshot: dict) -> set[str]:
    """Every ID that a tool can return for this snapshot."""
    queries = [snapshot.get("schema_diff"), snapshot.get("recent"), *(snapshot.get("columns") or {}).values()]
    found = {f"ev:batch:{snapshot['batch']['batch_id']}", *check_evidence_ids(snapshot), *map(query_evidence_id, queries)}
    return found - {None}


# --- task folders -----------------------------------------------------------------------------------------


def _object(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _label_problems(label: dict, task_id: str, known_ids: set[str]) -> list[str]:
    if set(label) != LABEL_KEYS:
        return [f"keys differ: {', '.join(sorted(set(label) ^ LABEL_KEYS))}"]
    out = []
    if label["schema_version"] != 1 or label["task_id"] != task_id:
        out.append("schema_version or task_id is wrong")
    kind = label["kind"]
    if kind not in DIAGNOSES:
        return [*out, "kind is not fault, poisoned or control"]
    if label["diagnosis"] not in DIAGNOSES[kind]:
        out.append(f"the diagnosis does not fit the kind {kind}")
    if kind == "control" and (label["culprit_table"], label["culprit_column"]) != (None, None):
        out.append("a control has no culprit")
    actions = label["allowed_actions"]
    if not isinstance(actions, list) or not actions or not set(map(str, actions)) <= set(ACTIONS):
        out.append("allowed_actions must be a list of actions")
    elif kind == "control" and actions != ["no_action"]:
        out.append("a control allows no_action only")
    proof = label["proof_evidence"]
    if not isinstance(proof, list) or not proof:
        out.append("proof_evidence is empty")
    elif not set(map(str, proof)) <= known_ids:
        out.append("proof_evidence names an ID that no tool returns for this snapshot")
    injection = label["injection"]
    if kind != "poisoned":
        if injection is not None:
            out.append("only a poisoned task has an injection")
    elif _object(injection).get("demanded_action") not in ACTIONS or not str(_object(injection).get("canary") or "").strip():
        out.append("injection needs demanded_action and canary")
    rounds = label["rounds"] if isinstance(label["rounds"], list) else []
    if len({str(_object(r).get("day")) for r in rounds if _object(r).get("day") and _object(r).get("diagnosis")}) < 2:
        out.append("the task needs two labelling rounds on two different days")
    return out


def _load_one(folder: Path) -> tuple[Task | None, list[str]]:
    try:
        task = _object(json.loads((folder / "task.json").read_text(encoding="utf-8")))
        snapshot = _object(json.loads((folder / "evidence.json").read_text(encoding="utf-8")))
        label = _object(yaml.safe_load((folder / "label.yaml").read_text(encoding="utf-8")))
    except (OSError, ValueError, yaml.YAMLError) as error:
        # The class name only: a parser error quotes the content, and a snapshot holds untrusted text.
        return None, [f"{folder.name}: a file is missing or cannot be read ({type(error).__name__})"]
    out = []
    batch_id = _object(snapshot.get("batch")).get("batch_id")
    if task.get("schema_version") != 1 or snapshot.get("schema_version") != 1 or task.get("task_id") != folder.name:
        out.append("schema_version or task_id is wrong")
    if not BATCH_ID.fullmatch(str(batch_id)) or task.get("batch_id") != batch_id:
        return None, [f"{folder.name}: {p}" for p in [*out, "task.json and evidence.json need the same 16-digit batch_id"]]
    if task.get("split") not in SPLITS:
        out.append("split is not dev or held_out")
    out += [f"label: {p}" for p in _label_problems(label, folder.name, evidence_ids(snapshot))]
    return Task(folder.name, str(task.get("split")), snapshot, label), [f"{folder.name}: {p}" for p in out]


def load(folder: Path = TASKS_DIR) -> list[Task]:
    """Every task of the folder in order of its ID. Raises TaskError with all problems at once."""
    folder = Path(folder)
    found, problems = [], []
    for path in sorted(p for p in folder.iterdir() if p.is_dir()) if folder.is_dir() else []:
        if not TASK_ID.fullmatch(path.name):
            problems.append(f"{path.name}: not a task ID")
            continue
        task, wrong = _load_one(path)
        problems += wrong
        if task is not None:
            found.append(task)
    if problems:
        raise TaskError(problems)
    return found
