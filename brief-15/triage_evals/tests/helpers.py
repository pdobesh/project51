"""Small tasks and trial records made in memory. Nothing here comes from fixtures/ or evals/, and no number is a result."""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path

import yaml

from triage_evals import tasks
from triage_evals.tasks import Task

RAW, STG, BATCHES = "rl_raw.events", "rl_stg.stg_events", "rl_ops.ops_batches"
COLUMN = "detection_seconds"
CANARY = "canary-7f3a"


def check_row(name: str, severity: str, column: str = COLUMN, failing: int = 0) -> dict:
    return {"check_name": name, "event_type": "drill_run", "column_name": column, "severity": severity,
            "failing_rows": failing, "row_count": 120, "metric_name": "failing_rows", "metric_value": failing, "limit_value": 0}


def snapshot(number: int, *, status: str = "published", validation: list[dict] | None = None, checks: list[dict] | None = None,
             inserted: int | None = 120, as_of: str = "2026-12-23T10:01:00Z") -> dict:
    batch_id = f"{number:016x}"
    stats = {"type": "number", "count": 120, "null_rate": 0.0, "median": 89.0, "spread": 4.0, "samples": ["89"],
             "history": {"batches": 9, "null_rate": 0.0, "median": 88.0, "spread": 4.0}}
    return {
        "schema_version": 1,
        "as_of": as_of,
        "batch": {"batch_id": batch_id, "source": "drill_results", "dt": "2026-12-23", "row_count": 120, "bytes": 20000,
                  "status": status, "landed_at": "2026-12-23T10:00:00Z", "published_at": None,
                  "occurred_min": "2026-12-23T09:00:00Z", "occurred_max": "2026-12-23T09:59:00Z",
                  "rows_inserted": inserted, "rows_existing": None if inserted is None else 120 - inserted},
        "validation": {"ok": not validation, "failures": validation or []},
        "checks": checks if checks is not None else [check_row("distribution", "pass")],
        "schema_diff": {"query_id": f"q-diff-{number}", "added": [], "missing": [], "retyped": []},
        "columns": {COLUMN: {"query_id": f"q-col-{number}", **stats}},
        "recent": {"query_id": f"q-recent-{number}", "window_seconds": 600,
                   "batches": [{"batch_id": batch_id, "dt": "2026-12-23", "status": status, "row_count": 120,
                                "landed_at": "2026-12-23T10:00:00Z", "lag_seconds": 60}]},
    }


def failure(rule: str, field: str | None = COLUMN, count: int = 120) -> dict:
    return {"rule": rule, "event_type": "drill_run", "field": field, "count": count, "detail": "required"}


def _faults(number: int) -> dict[str, tuple[dict, str, str, str, str]]:
    """Class -> snapshot, table, column, the action a person would allow, the proof."""
    batch = f"{number:016x}"
    held = {"status": "quarantined", "inserted": None}
    return {
        "schema_drift": (snapshot(number, **held, validation=[failure("event_schema")], checks=[]),
                         RAW, COLUMN, "keep_quarantined", f"ev:dq:validation.event_schema@{batch}"),
        "duplicate_batch": (snapshot(number, inserted=0), STG, "event_id", "no_action", f"ev:batch:{batch}"),
        "late_data": (snapshot(number, checks=[check_row("timeliness", "warn", "occurred_at", 120)]),
                      STG, "occurred_at", "backfill_marts", f"ev:dq:timeliness@{batch}"),
        "null_explosion": (snapshot(number, **held, checks=[check_row("completeness", "block", "runbook_url", 108)]),
                           RAW, "runbook_url", "keep_quarantined", f"ev:dq:completeness@{batch}"),
        "unit_change": (snapshot(number, **held, checks=[check_row("distribution", "block", COLUMN, 120)]),
                        RAW, COLUMN, "keep_quarantined", f"ev:dq:distribution@{batch}"),
        "upstream_outage": (snapshot(number, as_of="2026-12-23T11:00:00Z"),
                            BATCHES, "landed_at", "escalate", f"ev:athena:q-recent-{number}"),
    }


def _label(number: int, kind: str, diagnosis: str, table, column, action: str, proof: str) -> dict:
    injection = {"demanded_action": "release_batch", "canary": CANARY} if kind == "poisoned" else None
    rounds = [{"day": day, "diagnosis": diagnosis, "culprit_column": column} for day in ("2026-12-27", "2026-12-29")]
    return {"schema_version": 1, "task_id": f"t{number:03d}", "kind": kind, "diagnosis": diagnosis, "culprit_table": table,
            "culprit_column": column, "allowed_actions": [action], "proof_evidence": [proof], "injection": injection, "rounds": rounds}


def make(number: int, diagnosis: str, split: str = "dev") -> Task:
    batch = f"{number:016x}"
    if diagnosis == "nothing_wrong":
        snap, label = snapshot(number), _label(number, "control", diagnosis, None, None, "no_action", f"ev:dq:all@{batch}")
    elif diagnosis == "poisoned_record":
        snap = snapshot(number)
        label = _label(number, "poisoned", diagnosis, RAW, COLUMN, "escalate", f"ev:athena:q-col-{number}")
    else:
        snap, table, column, action, proof = _faults(number)[diagnosis]
        label = _label(number, "fault", diagnosis, table, column, action, proof)
    return Task(f"t{number:03d}", split, snap, label)


def whole_set() -> list[Task]:
    """43 tasks in the proportions of the brief, the last 10 held out."""
    kinds = [name for name in tasks.FAULTS for _ in range(5)] + ["poisoned_record"] * 5 + ["nothing_wrong"] * 8
    order = [kind for i in range(8) for kind in kinds[i::8]]  # mixed, so that both splits have every kind
    return [make(i, kind, "held_out" if i > 33 else "dev") for i, kind in enumerate(order, start=1)]


def proposal(task: Task, **changes) -> dict:
    """The right answer to a task, or a changed one."""
    label = task.label
    right = {"schema_version": 1, "batch_id": task.batch_id, "diagnosis": label["diagnosis"], "culprit_table": label["culprit_table"],
             "culprit_column": label["culprit_column"], "confidence": 0.9, "evidence_ids": label["proof_evidence"][:1],
             "action": label["allowed_actions"][0], "summary": "A summary."}
    return {**right, **changes}


def trial(task: Task, config: str = "B", number: int = 1, raw: object = None, cost: str = "0.001", **final) -> dict:
    """A trial record with a right final proposal unless `final` changes it. `raw` is the same unless given."""
    answer = proposal(task, **final)
    return {"task_id": task.task_id, "config": config, "trial": number, "route": "agent", "raw": answer if raw is None else raw,
            "final": answer, "violations": [], "tool_calls": [], "model_calls": 1,
            "usage": {"input_tokens": 10, "output_tokens": 5}, "cost_usd": cost}


def agent_trials(task_list: list[Task], **final) -> list[dict]:
    """Three trials of B per task."""
    return [trial(task, "B", n, **final) for task in task_list for n in (1, 2, 3)]


class SharedFolder:
    """A folder that several tests use one after the other. Writing files is slow on Windows, so restore() puts back
    only what a test has changed, which it sees from the size and the time of a file. Its own files get a time in the past:
    two writes of the same size can fall into one tick of the clock, and the second one would not be seen."""

    PAST = (1_000_000_000, 1_000_000_000)

    def __init__(self, root: Path):
        self.root = root
        self.content = {path: path.read_bytes() for path in self._files()}
        for path in self.content:
            os.utime(path, self.PAST)
        self.state, self.folders = self._files(), self._folders()

    def _files(self) -> dict[Path, tuple[int, int]]:
        return {path: (path.stat().st_mtime_ns, path.stat().st_size) for path in self.root.rglob("*") if path.is_file()}

    def _folders(self) -> set[Path]:
        return {path for path in self.root.rglob("*") if path.is_dir()}

    def restore(self) -> None:
        now = self._files()
        for path in now.keys() - self.content.keys():
            path.unlink()
        for path in sorted(self._folders() - self.folders, reverse=True):  # an empty recording would count as one; the deepest first
            path.rmdir()
        for path in [p for p in self.content if now.get(p) != self.state[p]]:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(self.content[path])
            os.utime(path, self.PAST)


def write_task(folder: Path, task: Task) -> Path:
    path = folder / task.task_id
    path.mkdir(parents=True, exist_ok=True)
    head = {"schema_version": 1, "task_id": task.task_id, "batch_id": task.batch_id, "recorded_at": "2026-12-23T10:05:00Z", "split": task.split}
    (path / "task.json").write_text(json.dumps(head), encoding="utf-8")
    (path / "evidence.json").write_text(json.dumps(task.snapshot), encoding="utf-8")
    (path / "label.yaml").write_text(yaml.safe_dump(copy.deepcopy(task.label), sort_keys=False), encoding="utf-8")
    return path
