"""fixtures/raw/ keeps the contracts, the layout and the numbers of data-interfaces-v1.md."""

from __future__ import annotations

import json
import re
import statistics
from collections import Counter
from decimal import Decimal
from pathlib import Path

import pytest

from collectors.common import ROOT, batch_id, canonical_json, load_sources, object_path, problems, sort_key

RAW = ROOT / "fixtures" / "raw"


def broken_lines(folder: Path) -> list[str]:
    """`<path>:<line>: <problem>` for every event below `folder` that breaks a contract."""
    found = []
    for path in sorted(folder.rglob("events.ndjson")):
        for number, line in enumerate(path.read_bytes().splitlines(), start=1):
            found += [f"{path.relative_to(folder).as_posix()}:{number}: {p}" for p in problems(json.loads(line))]
    return found


@pytest.fixture(scope="module")
def events() -> list[dict]:
    return [json.loads(line) for path in sorted(RAW.rglob("events.ndjson")) for line in path.read_bytes().splitlines()]


def test_every_event_keeps_its_contract():
    assert broken_lines(RAW) == []


def test_one_broken_event_is_found(tmp_path):
    source = next(p for p in sorted(RAW.rglob("events.ndjson")) if "source=drills_b03" in p.as_posix())
    lines = source.read_text(encoding="ascii").splitlines()
    event = json.loads(lines[1])
    event["payload"]["recovery_seconds"] = "fast"
    lines[1] = canonical_json(event)
    target = tmp_path / source.relative_to(RAW)
    target.parent.mkdir(parents=True)
    target.write_text("\n".join(lines) + "\n", encoding="ascii", newline="\n")
    found = broken_lines(tmp_path)
    assert len(found) == 1 and ":2: payload/recovery_seconds" in found[0]


def test_layout_and_bytes():
    sources = load_sources()
    seen = set()
    for path in RAW.rglob("events.ndjson"):
        data = path.read_bytes()
        rows = [json.loads(line) for line in data.splitlines()]
        assert data == "".join(canonical_json(e) + "\n" for e in rows).encode("ascii")
        assert rows == sorted(rows, key=sort_key)
        for e in rows:
            source = sources[e["source"]]
            assert object_path(e) == path.relative_to(RAW).as_posix()
            assert (e["source_repo"], e["source_commit"]) == (source["repository"], source["commit"])
            assert e["batch_id"] == batch_id(e["source"], e["occurred_at"][:10], source["commit"], source["revision"])
            assert e["event_type"] in source["event_types"]
            assert e["event_id"] not in seen
            seen.add(e["event_id"])


def test_counts_and_size(events):
    assert Counter((e["source"], e["event_type"]) for e in events) == {
        ("drills_b03", "drill_run"): 12, ("drills_b04", "drill_run"): 7, ("evals_b10", "eval_result"): 126,
        ("agent_b05", "agent_run"): 90, ("agent_b05", "tool_call"): 301,
        ("agent_b06", "agent_run"): 1, ("agent_b06", "tool_call"): 3,
    }
    assert {e["source"] for e in events if e["synthetic"]} == {"evals_b10"}
    assert all(e["synthetic"] for e in events if e["source"] == "evals_b10")
    assert sum(p.stat().st_size for p in RAW.rglob("events.ndjson")) < 1_000_000


def test_no_prose_in_any_payload(events):
    def strings(value):
        if isinstance(value, dict):
            for v in value.values():
                yield from strings(v)
        elif isinstance(value, list):
            for v in value:
                yield from strings(v)
        elif isinstance(value, str):
            yield value

    for e in events:
        for text in strings(e["payload"]):
            assert re.fullmatch(r"[A-Za-z0-9_./:-]{1,120}", text), (e["source_path"], len(text))


def test_measured_seconds_are_floats_and_limits_are_integers(events):
    """JSON Schema takes 174 and 174.0 as the same number; the hash does not."""
    for e in events:
        if e["event_type"] != "drill_run":
            continue
        for row in (e["payload"], *e["payload"]["alerts"]):
            for name, value in row.items():
                if name.endswith("_limit_seconds") or name == "observation_window_seconds":
                    assert value is None or type(value) is int, name
                elif name.endswith("_seconds"):
                    assert value is None or (type(value) is float and value == round(value, 1)), name


def test_drills_give_the_table_of_section_8_2(events):
    groups: dict = {}
    for e in events:
        if e["event_type"] == "drill_run":
            groups.setdefault((e["payload"]["drill"], e["payload"]["fresh_node"]), []).append(e["payload"])

    def median(rows, field):
        values = [r[field] for r in rows if r[field] is not None]
        return round(statistics.median(values), 2) if values else None

    assert {
        key: (len(rows), median(rows, "detection_seconds"), median(rows, "recovery_seconds"),
              sum(r["recovery_within_limit"] and r["detection_within_limit"] is not False for r in rows))
        for key, rows in groups.items()
    } == {
        ("bad-release", None): (4, 92.55, 76.1, 4), ("disk-full", None): (4, 86.5, 12.25, 4),
        ("oom-kill", None): (4, 96.25, 182.5, 4), ("restore-db", False): (2, None, 8.0, 2),
        ("restore-db", True): (3, None, 445.0, 1), ("silent-stop", None): (2, 974.5, 24.85, 2),
    }


def test_agent_runs_give_the_numbers_of_section_6(events):
    runs = [e["payload"] for e in events if e["source"] == "agent_b05" and e["event_type"] == "agent_run"]
    assert sum(Decimal(r["cost_usd"]) for r in runs) == Decimal("0.0403865800")
    assert sum(r["model_calls"] for r in runs) == 135
    assert sum(r["error_type"] == "ModelErrorException" for r in runs) == 14
    assert sum(r["violation"] == "evidence_id" for r in runs) == 6
    calls = Counter((e["source"], e["payload"]["gen_ai_tool_name"]) for e in events if e["event_type"] == "tool_call")
    assert calls == {
        **{("agent_b05", t): 45 for t in ("node_disk", "node_kernel", "k8s_workload", "k8s_release", "backup_status")},
        ("agent_b05", "report_triage"): 76,
        **{("agent_b06", t): 1 for t in ("get_evidence", "get_runbook", "report_triage")},
    }


def test_synthetic_evaluation_agrees_with_its_summary(events):
    """The rules of project50: evals/suite.py, computed again from the events."""
    for file in (ROOT / "collectors" / "synthetic" / "evals_b10").rglob("*-live.json"):
        d = json.loads(file.read_text(encoding="utf-8"))
        rows = [e["payload"] for e in events if e["event_type"] == "eval_result" and e["payload"]["aa_rerun"] == d["aa"]]
        for config, summary in d["summary"].items():
            mine = [r for r in rows if r["config"] == config]
            tasks = {r["task_id"] for r in mine}
            passed = sum(all(r["passed"] for r in mine if r["task_id"] == t) for t in tasks)
            assert (len(tasks), passed) == (summary["all"]["tasks"], summary["all"]["tasks_passed"])
            assert sum(r["passed"] for r in mine) == summary["all"]["trials_passed"]
            assert sum(Decimal(r["cost_usd"]) for r in mine) == Decimal(summary["cost_usd"])
