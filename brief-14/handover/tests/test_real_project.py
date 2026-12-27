"""From the raw events to the numbers of query_metric, over the real models of Brief 11's dbt project.

test_dbt_serve.py builds the serving models on stand-ins, which cannot show that a real model above them changed. Here
the serving models and everything they depend on are built from copies of brief-11/dbt/ and brief-11/fixtures/raw/. What
the metrics have to say is counted without dbt: from the event files, and for ingest from the fixture of the ops log
(brief-11/dbt/fixtures/ops/). One dbt run, about a minute.

There is no committed event of a data drill and no live evaluation yet, so those two tables are only empty with the
right columns here.
"""

from __future__ import annotations

import json
import os
import shutil
import statistics
import subprocess
import sys
from pathlib import Path

import duckdb
import pytest

from semantic.compile import compile_request
from semantic.fixture_db import DUCK_TYPES, run
from semantic.model import load

BRIEF_11 = Path(__file__).resolve().parents[3] / "brief-11"
DRIVER = "import sys; from dbt.cli.main import dbtRunner; sys.exit(0 if dbtRunner().invoke(sys.argv[1:]).success else 1)"
# cautious: only the tests whose models are all selected. The unit tests run in test_dbt_serve.py and in Brief 11's job.
# stg_events_external is set here: after step 4 of brief-12's runbook the project has it true, and there is no pipeline offline.
BUILD = ["build", "--target", "duckdb", "--select", "+path:models/serve", "--indirect-selection", "cautious", "--exclude-resource-type", "unit_test",
         "--vars", "{stg_events_external: false}"]


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    base = tmp_path_factory.mktemp("real")
    shutil.copytree(BRIEF_11 / "dbt", base / "dbt", ignore=shutil.ignore_patterns("target", "logs", "*.duckdb"))
    shutil.copytree(BRIEF_11 / "fixtures" / "raw", base / "fixtures" / "raw")
    env = {name: value for name, value in os.environ.items() if not name.startswith(("AWS_", "RL_", "DBT_"))}
    env.update(DBT_PROFILES_DIR=".", DBT_TARGET_PATH="../target", DBT_LOG_PATH="../logs", DBT_SEND_ANONYMOUS_USAGE_STATS="false",
               NO_COLOR="1", PYTHONUTF8="1", RL_DUCKDB_PATH="../real.duckdb")
    done = subprocess.run([sys.executable, "-c", DRIVER, *BUILD], cwd=base / "dbt", env=env, capture_output=True, text=True, encoding="utf-8", timeout=600)
    assert done.returncode == 0, done.stdout[-6000:] + done.stderr[-2000:]
    with duckdb.connect(str(base / "real.duckdb"), read_only=True) as connection:
        yield connection


@pytest.fixture(scope="module")
def semantic():
    return load()


@pytest.fixture(scope="module")
def events() -> dict[str, list[dict]]:
    """event type -> the real events, each once"""
    found: dict[str, dict] = {}
    for path in sorted((BRIEF_11 / "fixtures" / "raw").rglob("*.ndjson")):
        for line in path.read_text(encoding="utf-8").splitlines():
            event = json.loads(line)
            if not event.get("synthetic"):
                found[event["event_id"]] = event
    kinds: dict[str, list[dict]] = {}
    for event in found.values():
        kinds.setdefault(event["event_type"], []).append(event)
    return kinds


@pytest.fixture(scope="module")
def ask(built, semantic):
    def answer(metric: str, *dimensions: str, **more) -> list[tuple]:
        request = {"metric": metric, "dimensions": list(dimensions), "start": "2026-10-01", "end": "2026-12-31", "limit": 50, **more}
        return run(built, compile_request(semantic, request, dialect="duckdb"))

    return answer


def test_the_real_tables_have_the_columns_and_types_of_the_semantic_file(built, semantic):
    for dataset in semantic.datasets.values():
        rows = built.execute("SELECT column_name, data_type FROM information_schema.columns WHERE table_schema = ? AND table_name = ?",
                             [semantic.database, dataset.table]).fetchall()
        assert dict(rows) == {name: DUCK_TYPES[kind] for name, kind in dataset.columns.items()}, dataset.table


def test_every_metric_runs_on_the_real_tables(ask, semantic):
    for name, metric in semantic.metrics.items():
        ask(name, *metric.requires)


def test_the_drill_metrics_say_what_the_events_say(ask, events):
    drills = [event["payload"] for event in events["drill_run"]]
    assert drills
    assert ask("drill_runs") == [(len(drills),)]
    by_drill: dict[str, list[dict]] = {}
    for drill in drills:
        by_drill.setdefault(drill["drill"], []).append(drill)
    assert ask("drill_runs", "drill") == sorted((name, len(rows)) for name, rows in by_drill.items())
    medians = dict(ask("median_detection_seconds", "drill"))
    for name, rows in by_drill.items():
        seconds = [row["detection_seconds"] for row in rows if row.get("detection_seconds") is not None]
        assert medians[name] == (pytest.approx(statistics.median(seconds)) if seconds else None), name


def test_the_tool_call_metric_counts_the_executed_calls(ask, events):
    executed = [event["payload"] for event in events["tool_call"] if event["payload"]["status"] != "not_executed"]
    assert 0 < len(executed) < len(events["tool_call"]), "the fixtures hold calls of both kinds"
    assert ask("tool_calls") == [(len(executed),)]


def test_the_ingest_metrics_count_the_batches_whose_last_status_is_published(ask):
    log: dict[str, list[dict]] = {}
    for line in (BRIEF_11 / "dbt" / "fixtures" / "ops" / "ops_batches.ndjson").read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        log.setdefault(row["batch_id"], []).append(row)
    last = {batch: max(rows, key=lambda row: row["recorded_at"]) for batch, rows in log.items()}
    published = [batch for batch, row in last.items() if row["status"] == "published" and not row["source"].startswith("synthetic")]
    assert 0 < len(published) < len(log), "the fixtures hold batches of both kinds"
    assert ask("batches_published") == [(len(published),)]
    rows = sum(max(row["rows_inserted"] or 0 for row in log[batch] if row["status"] == "published") for batch in published)
    assert ask("rows_published") == [(rows,)]
