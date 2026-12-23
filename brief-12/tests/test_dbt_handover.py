"""The dbt handover (handover/brief-11/dbt/) builds on DuckDB inside a throwaway dbt project.

Assembles: the handover macros, sources and mart; a stub stg_events model (Brief 11's real one is
not here); a stub model that calls stg_events(); the ops fixture. Then runs dbt-duckdb four times:
build (default switch), compile and ls with stg_events_external, compile with xdb_engine=athena for the
Trino parse. All four run in one process of their own, because loading dbt takes most of the time, and
that process has ended before a test opens the DuckDB file. Skipped when dbt is not installed (requirements-ci.txt installs it).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import sqlglot

ROOT = Path(__file__).resolve().parents[1]
HANDOVER = ROOT / "handover" / "brief-11"
dbt = pytest.importorskip("dbt.version", reason="dbt-core not installed")

MIGRATION_COLUMNS = re.findall(r"^\s{2}(\w+)\s+\w+,?$",
                               (ROOT / "ops" / "migrations" / "0001_ops_tables.sql").read_text(encoding="utf-8")
                               .split("ops_dq_results")[0], flags=re.M)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture(scope="module")
def project(tmp_path_factory) -> Path:
    base = tmp_path_factory.mktemp("dbt_handover")
    proj = base / "dbt"
    shutil.copytree(HANDOVER / "dbt" / "macros", proj / "macros")
    shutil.copytree(HANDOVER / "dbt" / "models", proj / "models")
    shutil.copytree(HANDOVER / "fixtures", base / "fixtures")
    _write(proj / "dbt_project.yml", "\n".join([
        "name: brief11_stub",
        "version: '0.0.1'",
        "profile: brief11_stub",
        "model-paths: [models]",
        "macro-paths: [macros]",
        "vars:",
        "  stg_events_external: false",
        "models:",
        "  brief11_stub:",
        "    +materialized: table",
        "",
    ]))
    _write(proj / "profiles.yml", "\n".join([
        "brief11_stub:",
        "  target: duckdb",
        "  outputs:",
        "    duckdb:",
        "      type: duckdb",
        f"      path: {(base / 'stub.duckdb').as_posix()}",
        "      settings:",
        "        TimeZone: UTC",
        "",
    ]))
    _write(proj / "models" / "staging" / "stg_events.sql", "\n".join([
        "{{ config(enabled = not var('stg_events_external', false)) }}",
        "select 'e1' as event_id, 'drill_run' as event_type, cast('2026-12-23 09:00:00' as timestamp) as occurred_at,",
        "       '1a2b3c4d5e6f7a8b' as batch_id, 'deadbeef' as content_sha256",
        "",
    ]))
    _write(proj / "models" / "staging" / "uses_stg_events.sql", "select count(*) as n from {{ stg_events() }}\n")
    return proj


EXTERNAL = ["--target", "duckdb", "--vars", "{stg_events_external: true}"]
RUNS = {
    "build": ["build", "--target", "duckdb"],
    "external": ["compile", *EXTERNAL, "--select", "uses_stg_events"],
    "list": ["ls", *EXTERNAL, "--resource-type", "model"],
    "athena": ["compile", "--target", "duckdb", "--vars", "{xdb_engine: athena}", "--select", "mart_ingest_lag"],
}
DRIVER = """
import contextlib, io, json, sys
from dbt.cli.main import dbtRunner
runs, proj, report = json.loads(sys.argv[1]), sys.argv[2], {}
for name, args in runs.items():
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        result = dbtRunner().invoke([*args, "--project-dir", proj, "--target-path", f"{proj}/target/{name}"])
    report[name] = {"ok": result.success, "out": out.getvalue(), "exception": repr(result.exception)}
with open(f"{proj}/report.json", "w", encoding="utf-8") as f:
    json.dump(report, f)
"""


@pytest.fixture(scope="module")
def report(project) -> dict:
    """run name -> ok, out, exception. The compiled SQL of a run is under target/<run name>/."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("AWS_")}
    env.update({"DBT_PROFILES_DIR": str(project), "DBT_SEND_ANONYMOUS_USAGE_STATS": "false", "DBT_USE_COLORS": "false"})
    done = subprocess.run([sys.executable, "-c", DRIVER, json.dumps(RUNS), project.as_posix()],
                          capture_output=True, text=True, env=env, cwd=project, timeout=900)
    assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-3000:]
    return json.loads((project / "report.json").read_text(encoding="utf-8"))


def output(report: dict, run: str) -> str:
    assert report[run]["ok"], report[run]["out"][-6000:] + report[run]["exception"]
    return report[run]["out"]


def compiled(proj: Path, run: str, model: str) -> str:
    path = proj / "target" / run / "compiled" / "brief11_stub" / "models"
    hits = list(path.rglob(f"{model}.sql"))
    assert hits, f"no compiled SQL for {model} under {path}"
    return hits[0].read_text(encoding="utf-8")


def test_fixture_rows_use_migration_columns():
    rows = [json.loads(ln) for ln in (HANDOVER / "fixtures" / "ops" / "ops_batches.ndjson").read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(rows) >= 12
    assert MIGRATION_COLUMNS[:3] == ["batch_id", "source", "dt"]
    for row in rows:
        assert set(row) <= set(MIGRATION_COLUMNS), set(row) - set(MIGRATION_COLUMNS)
        assert re.fullmatch(r"[0-9a-f]{16}", row["batch_id"])
    finals = {}
    for row in rows:
        finals[row["batch_id"]] = row["status"]
    assert set(finals.values()) == {"published", "quarantined", "duplicate_object", "error", "received"}


def test_build_on_duckdb_with_the_default_switch(project, report):
    out = output(report, "build")
    summary = re.search(r"Done\. PASS=(\d+) WARN=(\d+) ERROR=(\d+) SKIP=(\d+)", out)
    assert summary, out[-2000:]
    assert summary.group(1) == "7" and summary.group(3) == "0" and summary.group(4) == "0", summary.group(0)
    # the unit test ran and passed
    assert re.search(r"PASS mart_ingest_lag::mart_ingest_lag_counts_each_batch_once_by_its_final_status", out), out[-4000:]
    # the macro resolved to the ref: compiled SQL names the stub model's relation, not a read_ndjson
    sql = compiled(project, "build", "uses_stg_events")
    assert "stg_events" in sql and "read_ndjson" not in sql
    # the mart reads the fixture
    mart = compiled(project, "build", "mart_ingest_lag")
    assert "read_ndjson('../fixtures/ops/ops_batches.ndjson')" in mart
    assert "quantile_cont(p.lag_seconds, 0.5)" in mart


def test_mart_numbers_over_the_fixture(project, report):
    import duckdb
    output(report, "build")
    con = duckdb.connect(str(project.parent / "stub.duckdb"), read_only=True)
    try:
        rows = con.execute("""
            select source, dt, batches, published, quarantined, duplicate_objects, errors, unpublished, in_flight,
                   lag_p50_seconds, lag_p95_seconds, lag_max_seconds
            from mart_ingest_lag order by source, dt""").fetchall()
    finally:
        con.close()
    assert rows == [
        ("drills_b03", "2026-12-23", 5, 2, 1, 1, 0, 0, 1, 115.0, 128.5, 130),
        ("evals_b10", "2026-12-22", 1, 1, 0, 0, 0, 0, 0, 200.0, 200.0, 200),
        ("evals_b10", "2026-12-23", 2, 1, 0, 0, 1, 0, 0, 95.0, 95.0, 95),
    ]


def test_external_switch_reads_the_source_and_disables_the_model(project, report):
    output(report, "external")
    sql = compiled(project, "external", "uses_stg_events")
    assert "read_ndjson('../fixtures/ops/stg_events.ndjson')" in sql
    names = {ln.strip().split(".")[-1] for ln in output(report, "list").splitlines() if ln.strip().startswith("brief11_stub.")}
    assert "stg_events" not in names and "mart_ingest_lag" in names, names


def test_athena_sql_parses_as_trino(project, report):
    output(report, "athena")
    sql = compiled(project, "athena", "mart_ingest_lag")
    assert "approx_percentile(p.lag_seconds, 0.95)" in sql and "quantile_cont" not in sql
    # the source resolves to a plain relation for Athena: replace DuckDB's external location, parse as Trino
    trino_sql = re.sub(r"read_ndjson\('[^']*'\)", '"rl_ops"."ops_batches"', sql)
    sqlglot.parse_one(trino_sql, read="trino")
