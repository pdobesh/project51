"""The real sources of Brief 11 in the pipeline (PLAN.md D25 and point 20), on Brief 11's own raw fixtures.

Only the offline parts: the validator, the checks and the MERGE on DuckDB. Nothing here ran on AWS.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from lambdas.validate.validator import load_contracts, validate
from ops.duckdb_harness import summarize
from ops.render_check import load_limits
from test_pipeline_sql import Lake, make_batch

BRIEF_11 = Path(__file__).resolve().parents[2] / "brief-11"
RAW = sorted((BRIEF_11 / "fixtures" / "raw").glob("source=*/dt=*/batch=*/events.ndjson"))
SOURCES = yaml.safe_load((BRIEF_11 / "collectors" / "sources.yaml").read_text(encoding="utf-8"))["sources"]
LIMITS = load_limits()
SOON, LATER = "2026-12-24T12:00:00.000Z", "2027-02-01T12:00:00.000Z"


def read(path: Path) -> tuple[list[dict], dict]:
    source, dt, batch_id = (part.split("=")[1] for part in path.parts[-4:-1])
    return [json.loads(line) for line in path.read_bytes().splitlines()], {"source": source, "dt": dt, "batch_id": batch_id}


def context(events: list[dict], batch: dict, landed_at: str) -> dict:
    times = [e["occurred_at"] for e in events]
    return {**batch, "landed_at": landed_at, "occurred_min": min(times), "occurred_max": max(times)}


@pytest.fixture(params=RAW, ids=lambda p: "/".join(p.parts[-4:-2]))
def raw(request):
    return request.param


def test_every_collected_source_is_accepted_and_the_volume_is_not():
    collected = {name for name, entry in SOURCES.items() if entry["collector"]}
    assert set(LIMITS["allowed_sources"]) == collected | {"synthetic_drills", "data_drill_results"}
    assert "synthetic_volume" in SOURCES and "synthetic_volume" not in LIMITS["allowed_sources"]
    assert not collected & set(LIMITS["freshness_sources"]), "they do not land all through a session"


def test_there_are_fixtures_to_judge():
    assert {read(p)[1]["source"] for p in RAW} == {s for s in LIMITS["allowed_sources"] if s.startswith(("agent_", "drills_", "evals_"))} - {"agent_b10"}


def test_the_validator_accepts_the_batch_with_our_limits(raw):
    batch = {**read(raw)[1], "bytes": raw.stat().st_size}
    answer = validate(raw.read_bytes().splitlines(), batch, LIMITS, load_contracts(BRIEF_11 / "contracts"))
    assert answer["ok"], answer["failures"]


def test_the_first_batch_of_a_source_only_warns(raw):
    events, batch = read(raw)
    lake = Lake()
    lake.harness.load_batch(events, *batch.values())
    results = lake.harness.run_all(context(events, batch, SOON))
    assert summarize(results)["blocks"] == 0
    assert {(r["check_name"], r["metric_name"]) for rows in results.values() for r in rows if r["severity"] == "warn"} <= {
        ("distribution", "insufficient_history"), ("timeliness", "late_rows")}


def test_events_older_than_thirty_days_are_blocked(raw):
    """A file that lands late is refused, docs/runbooks/data-quarantine.md, step 8."""
    events, batch = read(raw)
    lake = Lake()
    lake.harness.load_batch(events, *batch.values())
    blocks = {r["metric_name"] for r in lake.harness.run_check("timeliness", context(events, batch, LATER)) if r["severity"] == "block"}
    assert blocks == {"too_old_rows"}


def test_what_dbt_loaded_is_not_written_again(raw):
    """A new pin gives every batch a new ID and key. The events keep event_id and content_sha256."""
    events, old = read(raw)
    lake = Lake()
    lake.harness.load_published(events, old["batch_id"])
    lake.con.execute("INSERT INTO rl_stg.stg_events SELECT * FROM main.stg_events")

    again = {**old, "batch_id": "c000000000000001"}
    lake.harness.load_batch([{**e, "batch_id": again["batch_id"], "source_commit": "0" * 40} for e in events], *again.values())
    ctx = context(events, again, SOON)
    assert not [r for r in lake.harness.run_check("uniqueness", ctx) if r["severity"] == "block"], "the same content is no conflict"

    batch = make_batch(**{k: v for k, v in ctx.items()}, row_count=len(events),
                       s3_key="incoming/source={source}/dt={dt}/batch={batch_id}/events.ndjson".format(**again))
    assert lake.read("count_existing", batch=batch)[0] == len(events)
    lake.run("merge", batch=batch)
    assert lake.con.execute("SELECT count(*), min(batch_id), max(batch_id) FROM rl_stg.stg_events").fetchone() == (
        len(events), old["batch_id"], old["batch_id"])
