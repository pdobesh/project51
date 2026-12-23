"""The volume generator on a small set."""

from __future__ import annotations

import json
from datetime import date

import pytest

from collectors.common import ROOT, load_sources, object_path, problems
from tools import make_volume


def make(out, seed=1, events=600, days=3):
    return make_volume.generate(out, seed, events, date(2026, 10, 1), days)


def rows(out):
    return [(p, [json.loads(line) for line in p.read_bytes().splitlines()]) for p in sorted(out.rglob("events.ndjson"))]


def test_small_volume(tmp_path):
    result = make(tmp_path)
    objects = rows(tmp_path)
    events = [e for _, day in objects for e in day]
    assert result["events"] == len(events) >= 600
    assert [p.parent.parent.name for p, _ in objects] == ["dt=2026-10-01", "dt=2026-10-02", "dt=2026-10-03"]
    assert len({e["event_id"] for e in events}) == len(events)
    real = {json.loads(line)["event_id"] for p in (ROOT / "fixtures" / "raw").rglob("events.ndjson") for line in p.read_bytes().splitlines()}
    source = load_sources()["synthetic_volume"]
    for path, day in objects:
        for e in day:
            assert problems(e) == []
            assert object_path(e) == path.relative_to(tmp_path).as_posix()
            assert e["synthetic"] is True and e["event_type"] == "tool_call" and e["source"] == "synthetic_volume"
            assert (e["source_repo"], e["source_commit"]) == (source["repository"], source["commit"])
            assert e["payload"]["agent_run_id"].startswith("synthetic/1/")
            assert (e["payload"]["duration_ms"] is None) == (e["payload"]["status"] == "not_executed")
            assert e["event_id"] not in real


def test_the_seed_decides_every_byte(tmp_path):
    first, again, other = make(tmp_path / "a"), make(tmp_path / "b"), make(tmp_path / "c", seed=2)
    assert first == again
    assert first["sha256"] != other["sha256"]
    assert [p.read_bytes() for p, _ in rows(tmp_path / "a")] == [p.read_bytes() for p, _ in rows(tmp_path / "b")]


@pytest.mark.parametrize("days", [0, 61])
def test_at_most_60_days(tmp_path, days):
    with pytest.raises(SystemExit):
        make(tmp_path, days=days)


def test_recorded_set_is_large_enough():
    recorded = json.loads(make_volume.RECORD.read_text(encoding="ascii"))
    assert recorded["events"] >= 1_000_000
    assert recorded["objects"] == recorded["days"] <= 60
    assert recorded["seed"] == make_volume.SEED
