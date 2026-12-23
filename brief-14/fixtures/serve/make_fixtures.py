"""Write the serving fixtures: one CSV per serving table, the test data of the compiler and the evaluation.

    python fixtures/serve/make_fixtures.py            rewrite the CSV files
    python fixtures/serve/make_fixtures.py --check    exit 1 if a file differs from what this script writes

PROVISIONAL (PLAN.md Z2): until the dbt project of Brief 11 exists, these rows stand in for
`dbt build --target duckdb` of the serving models. The columns are those of semantic/rl_semantic.yaml, the names
those of data-interfaces-v1.md. The numbers are made up and are not results of any brief.

The rows are built so that a mistake changes a number (brief, Session B):
  - srv_tool_calls holds synthetic rows on every day and for every tool, more of them than real rows, so
    a metric that forgets `NOT synthetic` gives a different count;
  - every drill, configuration, source, fault class and tool has different values, and every drill a different
    number of rows, so a missing or a wrong filter never gives the right number by accident;
  - what the real data leaves empty is empty here: restore-db has no detection, one restore on a fresh node
    never recovered, and no real tool call has a duration;
  - the days run from Monday 2026-11-02 to Sunday 2026-12-20, seven whole weeks, so a range that is one
    day off drops or adds rows.

The generator is seeded: the same script always writes the same bytes (LF line endings).
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import random
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
FIRST_DAY = dt.date(2026, 11, 2)  # a Monday
WEEKS = 7
SEED = 14

# Per kind of drill: the runs in each of the seven weeks, the limit of the detection and of the recovery in seconds.
DRILLS = {
    "bad-release": ((1, 2, 2, 1, 2, 2, 1), 210, 150),
    "disk-full": ((1, 1, 2, 0, 1, 1, 1), 180, 90),
    "oom-kill": ((2, 1, 1, 2, 1, 1, 1), 180, 300),
    "restore-db-fresh-node": ((1, 0, 0, 1, 0, 1, 0), None, 1800),
    "restore-db-running-node": ((1, 1, 0, 1, 1, 0, 1), None, 900),
    "silent-stop": ((1, 1, 0, 1, 0, 0, 3), 1020, 90),
}
CONFIGS = {"A": 0.0, "B": 0.42, "C": 0.11, "D": 0.19}  # cost in USD of one evaluation of 30 tasks
SPLITS = {"dev": 20, "held-out": 10}
SOURCES = {"agent_b05": 390, "agent_b06": 4, "agent_b10": 700, "data_drill_results": 7, "drills_b03": 12, "drills_b04": 5, "evals_b10": 90}
# Real calls of a tool on a day with runs.
TOOLS = {"backup_status": 1, "get_evidence": 4, "get_runbook": 2, "k8s_release": 3, "k8s_workload": 3, "node_disk": 5, "node_kernel": 2}
FAULTS = {"control": 10, "duplicate_batch": 5, "late_data": 5, "null_explosion": 5, "schema_drift": 6, "unit_change": 5, "upstream_outage": 5}


def drill_runs(rng: random.Random) -> list[dict]:
    rows = []
    for week in range(WEEKS):
        for number, (case, (runs, detection_limit, recovery_limit)) in enumerate(sorted(DRILLS.items())):
            restore = detection_limit is None
            for run in range(runs[week]):
                seconds = None if restore else round(detection_limit * rng.uniform(0.3, 1.19), 1)
                failed = case == "restore-db-fresh-node" and week == 0
                rows.append({
                    "run_date": FIRST_DAY + dt.timedelta(days=7 * week + (number + 2 * run) % 7),
                    "drill": "restore-db" if restore else case, "drill_case": case, "detection_seconds": seconds,
                    "recovery_seconds": None if failed else round(recovery_limit * rng.uniform(0.02, 1.2), 1),
                    "detection_limit_seconds": detection_limit, "detection_within_limit": None if restore else seconds <= detection_limit,
                })
    return rows


def gate_summary(rng: random.Random) -> list[dict]:
    rows = []
    for week in range(WEEKS):
        for number, (config, cost) in enumerate(sorted(CONFIGS.items())):
            for split, tasks in sorted(SPLITS.items()):
                majority = max(1, min(tasks, round(tasks * (0.45 + 0.1 * number) + rng.randint(-2, 2))))
                rows.append({
                    "eval_date": FIRST_DAY + dt.timedelta(days=7 * week + 2 + number % 2), "config": config, "split": split,
                    "tasks": tasks, "correct_majority": majority, "correct_all": max(0, majority - rng.randint(0, 3)),
                    "cost_usd": round(cost * tasks / 30 * rng.uniform(0.9, 1.1), 4),
                })
    return rows


def ingest_lag(rng: random.Random) -> list[dict]:
    rows = []
    for day in range(7 * WEEKS):
        for number, (source, size) in enumerate(sorted(SOURCES.items())):
            if (day + number) % (number + 2) == 0:  # each source has its own rhythm
                rows.append({
                    "published_date": FIRST_DAY + dt.timedelta(days=day), "source": source,
                    "lag_seconds": round(rng.uniform(20, 90) + 15 * number, 1),
                    "row_count": round(size * rng.uniform(0.7, 1.3)), "late": rng.random() < 0.15,
                })
    return rows


def data_drills(rng: random.Random) -> list[dict]:
    rows = []
    for number, (fault, runs) in enumerate(sorted(FAULTS.items())):
        for run in range(runs):
            caught = fault == "control" or rng.random() < 0.85
            rows.append({
                "run_date": FIRST_DAY + dt.timedelta(days=28 + (3 * run + number) % 21), "fault_class": fault,
                "caught_at_expected_stage": caught, "detection_seconds": round(rng.uniform(15, 140), 1),
                "bad_rows_published": 0 if caught else rng.randint(40, 400),
                "rule_label_correct": fault != "control" and rng.random() < 0.8,
            })
    return rows


def tool_calls(rng: random.Random) -> list[dict]:
    rows = []
    for day in range(7 * WEEKS):
        date = FIRST_DAY + dt.timedelta(days=day)
        for number, (tool, calls) in enumerate(sorted(TOOLS.items())):
            if (day + number) % 3 != 2:  # agents ran on two days of three, shifted by tool
                for _ in range(calls - (day + number) % 2):
                    rows.append({"call_date": date, "tool": tool, "duration_ms": None, "synthetic": False})
            for _ in range(5 + (day + 2 * number) % 3):  # the volume rows: every day, every tool
                rows.append({"call_date": date, "tool": tool, "duration_ms": round(rng.uniform(10, 2000), 1), "synthetic": True})
    return rows


TABLES = {
    "srv_drill_runs": drill_runs, "srv_gate_summary": gate_summary, "srv_ingest_lag": ingest_lag,
    "srv_data_drills": data_drills, "srv_tool_calls": tool_calls,
}


def render(table: str) -> str:
    """The CSV text of one table. Each table has its own seeded generator, so one table can change alone."""
    rows = TABLES[table](random.Random(f"{SEED}:{table}"))
    rows.sort(key=lambda row: tuple(str(value) for value in row.values()))
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=list(rows[0]), lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({key: (str(value).lower() if isinstance(value, bool) else value) for key, value in row.items()})  # None: empty
    return out.getvalue()


def main(argv: list[str]) -> int:
    check = argv == ["--check"]
    if argv and not check:
        print(__doc__)
        return 2
    differing = 0
    for table in TABLES:
        path, text = HERE / f"{table}.csv", render(table)
        if check:
            same = path.is_file() and path.read_bytes().replace(b"\r\n", b"\n") == text.encode("utf-8")
            differing += not same
            print(f"{'same   ' if same else 'differs'} {path.name}")
        else:
            path.write_text(text, encoding="utf-8", newline="\n")
            print(f"wrote {path.name}: {text.count(chr(10)) - 1} rows")
    return 1 if differing else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
