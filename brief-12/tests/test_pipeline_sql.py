"""The statements of the state machine: rendered, parsed as Trino, and run on DuckDB.

The text run here is the text deployed: same templates, same renderer, same table names (DuckDB
schemas rl_raw, rl_stg, rl_ops). The ops tables are built from the migration itself, so a column
renamed there fails here. DuckDB has no "$snapshots" metadata table: the snapshot query is only
parsed against its real name, and its logic is run on a stand-in table.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

import pytest
import sqlglot
from sqlglot import exp

from ops import render_sql
from ops.duckdb_harness import Harness
from ops.render_check import CHECK_NAMES, RenderError, render_check
from ops.render_sql import DEPLOYED_TABLES, KINDS, SETS, SQL_DIR, STATUSES, STG_COLUMNS, render, render_set
from tools.migrate import MIGRATIONS, statements

ROOT = Path(__file__).resolve().parents[1]
INFRA = ROOT / "infra" / "12-ingest"
FIXTURES = ROOT / "fixtures" / "checks"

SHA = "ab" * 32
EXECUTION = "0f8fad5b-d9cb-469f-a165-70867728950e_7c9e6679-7425-40de-944b-e07fc1f90ae7"

# Not in checks/duckdb_compat.sql, because no check needs them.
PIPELINE_MACROS = ("CREATE OR REPLACE MACRO json_format(j) AS CAST(j AS VARCHAR); "
                   "CREATE OR REPLACE MACRO to_unixtime(t) AS epoch(t)")

HOSTILE = [
    "it's broken",
    "'; DROP TABLE rl_ops.ops_batches; --",
    "''",
    "trailing quote '",
    "line one\nline two\r\n\tline three\x00",
    "${batch_id} ${mystery} ${reason_lit}",
    "back\\slash \\' and \\1 \\g<0>",
    '{"errorMessage": "x \' y", "stackTrace": []}',
    "/* comment */ -- and ? and ; and \u2019 \u017elu\u0165ou\u010dk\u00fd \U0001f4a5",
    "lone surrogate \ud800 here",
    "q" * 990 + "'" * 50,
]


def make_batch(case: str = "good", **overrides) -> dict:
    """What Register returns for a check fixture."""
    meta = json.loads((FIXTURES / case / "meta.json").read_text(encoding="utf-8"))
    suffix = f"source={meta['source']}/dt={meta['dt']}/batch={meta['batch_id']}/events.ndjson"
    return {**{k: meta[k] for k in ("batch_id", "source", "dt", "landed_at", "occurred_min", "occurred_max", "row_count")},
            "s3_key": f"incoming/{suffix}", "quarantine_key": f"quarantine/{suffix}",
            "copy_source": f"rl-data-raw/incoming/{suffix}?versionId=v1",
            "version_id": "3sL4kqtJlcpXroDTDmJ+rmSpXd3dIbrHY", "object_sha256": SHA, "bytes": 40960,
            "execution_name": EXECUTION, "lock_expires_at": "1798021800", "now_epoch": "1798018200", **overrides}


BATCH = make_batch()
SUMMARY = {"blocks": "0", "warns": "0", "failed_checks": "[]"}
PUBLISH = {"existing": "0", "after": "120", "merge_query_id": "q-1", "published_at": "2026-12-23T09:31:40.250Z",
           "snapshot_after": "5512345678901234567", "snapshot_before": "4412345678901234567"}
LOCK = {"acquired_at": "2026-12-23T09:31:00.100Z"}
RELEASE = {"released_at": "2026-12-23T09:32:00.200Z"}
REMOVAL = {"rows_deleted": "120", "snapshot_after": "6612345678901234567", "snapshot_before": "5512345678901234567"}
DIAGNOSIS = {"label": "schema_drift", "table": "rl_raw.events", "column": "detection_seconds", "rule": "schema_check_block"}
FAILURE = {"rule": "event_schema", "event_type": "drill_run", "field": "run", "count": 3, "detail": "'run' is required"}

PAYLOADS = {
    "lookup_sha": {"batch": BATCH},
    **{f"status:{s}": {"status": s, "batch": BATCH} for s in ("received", "validated", "duplicate_object")},
    "status:audited": {"status": "audited", "batch": BATCH, "summary": SUMMARY},
    "status:published": {"status": "published", "batch": BATCH, "publish": PUBLISH, "lock": LOCK, "lock_release": RELEASE},
    "status:quarantined": {"status": "quarantined", "batch": BATCH, "stage": "audit", "diagnosis": DIAGNOSIS},
    "status:error": {"status": "error", "batch": BATCH, "error": {"Error": "States.TaskFailed", "Cause": "x"},
                     "error_reason": "", "lock": {}, "lock_release": {}},
    **{f"check:{c}": {"check": c, "batch": BATCH} for c in CHECK_NAMES},
    "summary": {"batch": BATCH},
    "count_existing": {"batch": BATCH},
    "merge": {"batch": BATCH},
    "count_after": {"batch": BATCH},
    "snapshot": {"batch": BATCH},
    "quarantine_row": {"batch": BATCH, "stage": "validate", "summary": {},
                       "validation": {"ok": False, "failure_count": 3, "failures": [FAILURE]}},
    "freshness_lookup": {"now": "2026-12-23T12:00:00Z", "window_seconds": 3600, "sources": ["drill_results", "eval_results"]},
    "freshness_result": {"now": "2026-12-23T12:00:00Z", "source": "eval_results", "age_seconds": "7200", "window_seconds": 3600},
    "unpublish_lookup": {"batch": {"batch_id": BATCH["batch_id"]}},
    "unpublish_count": {"batch": BATCH},
    "unpublish_delete": {"batch": BATCH},
    "unpublished_row": {"batch": {"batch_id": BATCH["batch_id"]}, "reason": "wrong values", "execution_name": "unpublish-1",
                        "removal": REMOVAL, "lock": LOCK, "lock_release": RELEASE},
}


def render_case(name: str) -> str:
    return render(name.split(":")[0], PAYLOADS[name])


# --- DuckDB with the deployed names -----------------------------------------------------------

def table_columns() -> dict[str, list[str]]:
    """Column names of the ops tables, read from the migration."""
    return {name: [line.split()[0] for line in body.strip().splitlines()]
            for name, body in re.findall(r"CREATE TABLE IF NOT EXISTS rl_ops\.(\w+) \((.*?)\n\)", migration_text(), re.S)}


def migration_text() -> str:
    return (MIGRATIONS / "0001_ops_tables.sql").read_text(encoding="utf-8")


class Lake:
    def __init__(self):
        self.harness = Harness()
        self.con = self.harness.con
        self.con.execute(PIPELINE_MACROS)
        self.con.execute("CREATE SCHEMA rl_raw; CREATE SCHEMA rl_stg; CREATE SCHEMA rl_ops")
        self.con.execute("CREATE VIEW rl_raw.events AS SELECT * FROM main.events")
        self.con.execute("CREATE TABLE rl_stg.stg_events AS SELECT * FROM main.stg_events")
        for sql in statements(migration_text(), {"lake_bucket": "rl-data-lake", "ops_prefix": "rl_ops/"}):
            # Iceberg DDL to DuckDB: the storage clauses go, Hive's string is VARCHAR
            self.con.execute(re.sub(r"\bstring\b", "VARCHAR", re.sub(r"\nLOCATION .*", "", sql, flags=re.S)))

    def load(self, case: str, batch: dict) -> None:
        lines = (FIXTURES / case / "events.ndjson").read_text(encoding="utf-8").splitlines()
        self.harness.load_batch([json.loads(line) for line in lines], batch["source"], batch["dt"], batch["batch_id"])

    def run(self, kind: str, **payload) -> list[tuple]:
        return self.con.execute(render(kind, payload)).fetchall()

    def read(self, kind: str, **payload) -> tuple:
        """The one row a getQueryResults state reads: exactly one, and no NULL in it."""
        rows = self.run(kind, **payload)
        assert len(rows) == 1, f"{kind}: {len(rows)} rows"
        assert None not in rows[0], f"{kind}: NULL in {rows[0]}"
        return rows[0]

    def rows(self, table: str) -> list[dict]:
        cur = self.con.execute(f"SELECT * FROM {table}")
        names = [d[0] for d in cur.description]
        return [dict(zip(names, row)) for row in cur.fetchall()]

    def log(self, **values) -> None:
        self.insert("rl_ops.ops_batches", values)

    def insert(self, table: str, values: dict) -> None:
        marks = ", ".join("?" * len(values))
        self.con.execute(f"INSERT INTO {table} ({', '.join(values)}) VALUES ({marks})", list(values.values()))


@pytest.fixture()
def lake() -> Lake:
    return Lake()


# --- the state machine and the renderer agree -------------------------------------------------

def asl(name: str) -> dict:
    # a placeholder outside a JSON string stands for a JSON value
    return json.loads(re.sub(r"(:\s*)\$\{\w+\}", r"\1[]", (INFRA / name).read_text(encoding="utf-8")))


MACHINES = sorted(p.name for p in INFRA.glob("*.asl.json"))


def tasks(node, name=""):
    if isinstance(node, dict):
        if node.get("Type") == "Task":
            yield name, node
        for key, value in node.items():
            yield from tasks(value, key)
    elif isinstance(node, list):
        for value in node:
            yield from tasks(value, name)


def render_calls() -> dict[str, dict]:
    """machine/state -> the task, for every state that asks the Lambda for SQL."""
    return {f"{machine}/{name}": task for machine in MACHINES for name, task in tasks(asl(machine)["States"])
            if task.get("Parameters", {}).get("Payload", {}).get("action") == "render"}


def test_every_kind_and_set_of_the_state_machines_is_known():
    payloads = [task["Parameters"]["Payload"] for task in render_calls().values()]
    assert all(("kind" in p) != ("set" in p) for p in payloads), "one statement or one set"
    assert {p["set"] for p in payloads if "set" in p} == set(SETS), "a set nobody renders"
    kinds = {p["kind"] for p in payloads if "kind" in p} | {kind for s in SETS.values() for kind, _ in s.values()} | {"check"}
    assert kinds == set(KINDS), f"a kind without a template or without a caller: {sorted(kinds ^ set(KINDS))}"


def test_one_template_per_kind():
    assert {p.stem for p in SQL_DIR.glob("*.sql")} == set(KINDS)
    for path in SQL_DIR.glob("*.sql"):
        assert not re.search(r"'\$\{\w+_lit\}'", path.read_text(encoding="utf-8")), f"{path.name}: a literal inside quotes"


@pytest.mark.parametrize("state", sorted(render_calls()))
def test_every_render_state_passes_what_its_template_needs(state):
    """Render with exactly the fields the state sends, nothing more."""
    task = render_calls()[state]
    call = task["Parameters"]["Payload"]
    values = {"batch": BATCH, "removal": REMOVAL, "reason": "why", "execution_name": EXECUTION, "source": BATCH["source"],
              "age_seconds": "7200", "window_seconds": "3600", "sources": [BATCH["source"]], "now": "2026-12-23T12:00:00Z", "summary": SUMMARY, "publish": PUBLISH, "lock": LOCK, "lock_release": RELEASE,
              "stage": "audit", "validation": {"ok": True, "failures": [], "failure_count": 0}, "diagnosis": DIAGNOSIS,
              "error": {"Error": "E", "Cause": "c"}, "error_reason": ""}
    payload = {k: v for k, v in call.items() if not k.endswith(".$")}
    payload.update({k[:-2]: values[k[:-2]] for k in call if k.endswith(".$")})
    if isinstance(payload.get("batch"), dict) and "batch" in call:  # built from single fields
        payload["batch"] = {k[:-2]: BATCH[k[:-2]] for k in call["batch"]}
    payload = {k: (values[k] if v == [] else v) for k, v in payload.items()}  # a deploy-time list
    if "status" in payload:
        assert payload["status"] in STATUSES
    if "kind" in payload:
        assert task["ResultSelector"] == {"sql.$": "$.Payload.sql"}
        sqlglot.parse_one(render(payload["kind"], payload), read="trino")
        return
    sql = render_set(payload["set"], payload)
    assert task["ResultSelector"] == {f"{statement}.$": f"$.Payload.sql.{statement}" for statement in sql}, "every statement by name"
    for text in [v for v in sql.values() if isinstance(v, str)] + [c["sql"] for c in sql.get("checks", [])]:
        sqlglot.parse_one(text, read="trino")


def test_result_columns_are_where_the_state_machine_reads_them():
    """ResultSelector reads Data[n]: pin the position and the name of every column it takes."""
    def names(kind):
        return [c.alias_or_name for c in sqlglot.parse_one(render_case(kind), read="trino").selects]

    assert names("lookup_sha") == ["known", "own"]
    assert names("summary") == ["blocks", "warns", "failed_checks"]
    assert names("count_existing") == ["existing"]
    assert names("count_after") == ["rows_after", "rows_match"]
    assert names("snapshot") == ["snapshot_after", "snapshot_before"]
    assert names("freshness_lookup") == ["stale_count", "source", "last_landed_at", "age_seconds"]
    assert names("unpublish_lookup") == ["status", "removable", "occurred_min", "occurred_max", "now_epoch", "lock_expires_at"]
    assert names("unpublish_count") == ["batch_rows"]
    read = {}
    for name, task in tasks([asl(m)["States"] for m in ("statemachine.asl.json", "unpublish.asl.json")]):
        if task["Resource"].endswith(":getQueryResults"):
            read[name] = {k[:-2]: int(re.search(r"Data\[(\d)\]", v).group(1)) for k, v in task["ResultSelector"].items()}
    assert read == {"LookupShaResult": {"known": 0, "own": 1},
                    "SummaryResult": {"blocks": 0, "warns": 1, "failed_checks": 2},
                    "CountBeforeResult": {"existing": 0},
                    "CountAfterResult": {"after": 0, "rows_match": 1},
                    "SnapshotResult": {"snapshot_after": 0, "snapshot_before": 1},
                    "LookupResult": {"status": 0, "removable": 1, "occurred_min": 2, "occurred_max": 3, "now_epoch": 4, "lock_expires_at": 5},
                    "CountRowsResult": {"rows": 0}, "CountLeftResult": {"rows": 0}}


# --- Trino syntax -----------------------------------------------------------------------------

@pytest.mark.parametrize("name", sorted(PAYLOADS))
def test_every_statement_parses_as_trino(name):
    sql = render_case(name)
    assert "${" not in sql
    assert len(sqlglot.parse(sql, read="trino")) == 1, "one statement"
    assert re.match(r"(SELECT|INSERT INTO|MERGE INTO|DELETE FROM)\b", sql), "Athena gets the verb first, no comment"
    assert len(sql.encode("utf-8")) < 262_144, "Athena's query length limit"


def test_the_case_list_covers_every_kind_status_and_check():
    assert {n.split(":")[0] for n in PAYLOADS} == set(KINDS)
    assert {n.split(":")[1] for n in PAYLOADS if n.startswith("status:")} == set(STATUSES)


@pytest.mark.parametrize("name", ["status:published", "check:schema", "quarantine_row", "freshness_result", "unpublished_row"])
def test_inserts_name_every_column_of_the_migration_in_order(name):
    tree = sqlglot.parse_one(render_case(name), read="trino")
    columns = [c.name for c in tree.this.expressions]
    assert columns == table_columns()[tree.this.this.name]
    assert [c.alias_or_name for c in tree.expression.selects] == columns, "values line up with the column list"


@pytest.mark.parametrize("kind", ["count_existing", "merge", "count_after"])
def test_the_batch_is_read_in_place_and_the_published_table_by_partition(kind):
    sql = render_case(kind)
    assert sql.count("rl_raw.events") == 1
    assert ("FROM rl_raw.events\n    WHERE source = 'drill_results' AND dt = '2026-12-23' "
            "AND \"$path\" LIKE '%/batch=a1b2c3d4e5f60718/%'") in sql
    assert ("t.occurred_at BETWEEN TIMESTAMP '2026-12-22 23:38:00.000000' "
            "AND TIMESTAMP '2026-12-23 09:19:00.000000'") in sql


def test_the_merge_predicate_is_in_the_on_clause_and_the_merge_only_inserts():
    tree = sqlglot.parse_one(render_case("merge"), read="trino")
    on = tree.args["on"]
    assert on.find(exp.Between).this.sql() == "t.occurred_at" and on.find(exp.EQ).sql() == "t.event_id = s.event_id"
    assert "UPDATE" not in render_case("merge") and "DELETE" not in render_case("merge")


def test_the_range_is_widened_to_whole_milliseconds():
    """Trino's from_iso8601_timestamp drops microseconds; a finer bound would lose the first row."""
    sql = render("merge", {"batch": {**BATCH, "occurred_min": "2026-12-22T23:38:00.123456Z", "occurred_max": "2026-12-23T09:19:59.999001Z"}})
    assert "BETWEEN TIMESTAMP '2026-12-22 23:38:00.123000' AND TIMESTAMP '2026-12-23 09:20:00.000000'" in sql


def test_the_delete_names_one_batch_and_its_partitions():
    tree = sqlglot.parse_one(render_case("unpublish_delete"), read="trino")
    assert isinstance(tree, exp.Delete) and tree.this.sql() == "rl_stg.stg_events"
    where = tree.args["where"]
    assert where.find(exp.EQ).sql() == "batch_id = 'a1b2c3d4e5f60718'" and where.find(exp.Between).this.sql() == "occurred_at"
    assert not list(where.find_all(exp.Or))
    assert [k for k in KINDS if "DELETE FROM" in (SQL_DIR / f"{k}.sql").read_text(encoding="utf-8")] == ["unpublish_delete"]


def test_snapshot_names_the_metadata_table_parse_only():
    """Parse only: "$snapshots" exists on Athena, not on DuckDB."""
    sql = render_case("snapshot")
    assert 'FROM "rl_stg"."stg_events$snapshots"' in sql
    sqlglot.parse_one(sql, read="trino")


# --- one row, no NULL, on empty tables --------------------------------------------------------

@pytest.mark.parametrize("kind, expected", [
    ("lookup_sha", (0, 0)),
    ("summary", (0, 0, "[]")),
    ("count_existing", (0,)),
    ("count_after", (0, "false")),
    ("unpublish_count", (0,)),
    ("freshness_lookup", (0, "", "", "")),
])
def test_reads_on_empty_tables_return_one_row_without_null(lake, kind, expected):
    """Athena leaves VarCharValue out for a NULL; the JSONPath then fails past every Catch."""
    assert lake.read(kind, **PAYLOADS[kind]) == expected


def test_snapshot_logic_on_a_stand_in_table(lake):
    """Not the real metadata table: the same two columns, to run the query's logic."""
    lake.con.execute('CREATE TABLE rl_stg."stg_events$snapshots" (committed_at TIMESTAMPTZ, snapshot_id BIGINT)')
    assert lake.read("snapshot", batch=BATCH) == ("", ""), "no snapshot at all"
    lake.con.execute("INSERT INTO rl_stg.\"stg_events$snapshots\" VALUES ('2026-12-23 09:00:00+00', 5512345678901234567)")
    assert lake.read("snapshot", batch=BATCH) == ("5512345678901234567", ""), "the first commit has nothing before it"
    lake.con.execute("INSERT INTO rl_stg.\"stg_events$snapshots\" VALUES ('2026-12-23 10:00:00+00', 11), ('2026-12-23 08:00:00+00', 99)")
    assert lake.read("snapshot", batch=BATCH) == ("11", "5512345678901234567"), "by commit time, not by ID"


# --- the batch's way through the pipeline -----------------------------------------------------

def publish(lake: Lake, batch: dict) -> dict:
    """The locked section, returning what PublishDone returns (snapshots are Athena's)."""
    existing = lake.read("count_existing", batch=batch)[0]
    lake.run("merge", batch=batch)
    after, match = lake.read("count_after", batch=batch)
    assert match == "true"
    return {**PUBLISH, "existing": str(existing), "after": str(after)}


def test_a_good_batch_from_lookup_to_published(lake):
    batch = make_batch()
    lake.load("good", batch)
    assert lake.read("lookup_sha", batch=batch) == (0, 0)
    for status in ("received", "validated"):
        lake.run("status", status=status, batch=batch)
    assert lake.read("lookup_sha", batch=batch) == (0, 1), "the same event again: this batch, not a duplicate"
    assert lake.read("lookup_sha", batch={**batch, "batch_id": "ab" * 8}) == (1, 0), "the same bytes under a new key"
    assert lake.read("lookup_sha", batch={**batch, "object_sha256": "cd" * 32}) == (0, 0)

    for check in CHECK_NAMES:
        lake.run("check", check=check, batch=batch)
    blocks, warns, failed = lake.read("summary", batch=batch)
    assert blocks == 0 and warns > 0, "no history yet: distribution warns"
    assert {f["metric_name"] for f in json.loads(failed)} == {"insufficient_history"}
    lake.run("status", status="audited", batch=batch, summary={"blocks": str(blocks), "warns": str(warns), "failed_checks": failed})

    result = publish(lake, batch)
    lake.run("status", status="published", batch=batch, publish=result, lock=LOCK, lock_release=RELEASE)

    log = {r["status"]: r for r in lake.rows("rl_ops.ops_batches")}
    assert list(log) == ["received", "validated", "audited", "published"]
    for row in log.values():
        assert (row["batch_id"], row["s3_key"], row["object_sha256"], row["row_count"]) == (batch["batch_id"], batch["s3_key"], SHA, 120)
        assert row["landed_at"] == datetime(2026, 12, 23, 9, 30) and row["recorded_at"] is not None
    assert "warn distribution.detection_seconds insufficient_history" in log["audited"]["reason"]
    final = log["published"]
    assert (final["rows_inserted"], final["rows_existing"]) == (120, 0)
    assert final["published_at"] == datetime(2026, 12, 23, 9, 31, 40, 250000)
    assert (final["snapshot_before"], final["snapshot_after"]) == (4412345678901234567, 5512345678901234567)
    assert (final["lock_acquired_at"], final["lock_released_at"]) == (datetime(2026, 12, 23, 9, 31, 0, 100000), datetime(2026, 12, 23, 9, 32, 0, 200000))
    assert final["reason"] is None and final["label"] is None
    assert [r["status"] for r in lake.rows("rl_ops.v_batch_status")] == ["published"], "the view follows the log"


@pytest.mark.parametrize("table", ["ops_batches", "ops_dq_results"])
def test_the_handed_over_fixtures_have_the_columns_and_values_of_the_tables(table):
    """Brief 11's DuckDB target reads these files in place of the tables."""
    folder = ROOT / "handover" / "brief-11" / "fixtures" / "ops"
    rows, batches = ([json.loads(line) for line in (folder / f"{name}.ndjson").read_text(encoding="utf-8").splitlines()]
                     for name in (table, "ops_batches"))
    columns = table_columns()[table]
    assert rows and all(set(r) <= set(columns) for r in rows), "a column the table does not have"
    if table == "ops_batches":
        assert {r["status"] for r in rows} <= {*STATUSES, "unpublished"}
        return
    assert all(list(r) == columns for r in rows)
    known = {(r["batch_id"], r["source"], r["dt"], r["row_count"]) for r in batches}
    assert {(r["batch_id"], r["source"], r["dt"], r["row_count"]) for r in rows} <= known
    assert {r["check_name"] for r in rows} <= set(CHECK_NAMES) and {r["severity"] for r in rows} <= {"block", "warn", "pass", "info"}
    late = [r for r in rows if (r["check_name"], r["metric_name"], r["severity"]) == ("timeliness", "late_rows", "warn")]
    assert len(late) == 1, "one late batch, for the marts of Briefs 11 and 14"


def test_a_repeated_merge_inserts_nothing(lake):
    batch = make_batch()
    lake.load("good", batch)
    lake.run("merge", batch=batch)
    first = lake.con.execute("SELECT * FROM rl_stg.stg_events ORDER BY event_id").fetchall()
    lake.run("merge", batch=batch)
    assert lake.con.execute("SELECT * FROM rl_stg.stg_events ORDER BY event_id").fetchall() == first and len(first) == 120
    assert lake.read("count_after", batch=batch) == (120, "true")


def test_published_columns_are_filled_from_the_batch(lake):
    batch = make_batch()
    lake.load("good", batch)
    lake.run("merge", batch=batch)
    rows = lake.rows("rl_stg.stg_events")
    assert {c for c, _ in STG_COLUMNS} == set(rows[0]), "the harness table and STG_COLUMNS name the same columns"
    # data-interfaces-v1.md, section 7: every column of rl_raw.events plus batch_id. A reader of the marts
    # filters on synthetic, so a column that stays NULL here empties a mart without an error.
    assert set(rows[0]) == {"event_id", "event_type", "schema_version", "occurred_at", "source_repo", "source_commit",
                            "source_path", "synthetic", "payload", "content_sha256", "source", "dt", "batch_id"}
    assert {r["batch_id"] for r in rows} == {batch["batch_id"]} and all(None not in r.values() for r in rows)
    assert {(r["schema_version"], r["synthetic"], r["dt"]) for r in rows} == {(1, True, batch["dt"])}
    assert min(r["occurred_at"] for r in rows) == datetime(2026, 12, 22, 23, 38)
    assert max(r["occurred_at"] for r in rows) == datetime(2026, 12, 23, 9, 19)


def test_an_offset_other_than_z_is_converted_not_dropped(lake):
    lake.con.execute("INSERT INTO main.events (event_id, event_type, occurred_at, payload, content_sha256, source, dt, \"$path\") "
                     "VALUES ('ev-1', 'eval_result', '2026-12-23T03:00:00+02:00', '{}', 'h', 'drill_results', '2026-12-23', 's3://b/incoming/source=drill_results/dt=2026-12-23/batch=a1b2c3d4e5f60718/events.ndjson')")
    lake.run("merge", batch=BATCH)
    assert lake.rows("rl_stg.stg_events")[0]["occurred_at"] == datetime(2026, 12, 23, 1, 0)


def test_same_events_in_new_bytes_are_published_with_zero_inserted(lake):
    first, second = make_batch(), make_batch(batch_id="c000000000000001")
    second["s3_key"] = second["s3_key"].replace(first["batch_id"], second["batch_id"])
    lake.load("good", first)
    publish(lake, first)
    lake.load("good", second)
    result = publish(lake, second)
    lake.run("status", status="published", batch=second, publish=result, lock=LOCK, lock_release=RELEASE)
    row = lake.rows("rl_ops.ops_batches")[0]
    assert (row["rows_inserted"], row["rows_existing"]) == (0, 120)
    assert row["snapshot_before"] == row["snapshot_after"] == 5512345678901234567, "nothing changed, one content"
    assert {r["batch_id"] for r in lake.rows("rl_stg.stg_events")} == {first["batch_id"]}


def test_counts_do_not_match_when_a_row_is_missing_or_double(lake):
    batch = make_batch()
    lake.load("good", batch)
    lake.run("merge", batch=batch)
    lake.con.execute("DELETE FROM rl_stg.stg_events WHERE event_id = (SELECT min(event_id) FROM rl_stg.stg_events)")
    assert lake.read("count_after", batch=batch) == (119, "false")
    lake.run("merge", batch=batch)
    lake.con.execute("INSERT INTO rl_stg.stg_events SELECT * FROM rl_stg.stg_events LIMIT 1")
    assert lake.read("count_after", batch=batch) == (121, "false")


# --- audit ------------------------------------------------------------------------------------

@pytest.mark.parametrize("check", CHECK_NAMES)
def test_the_insert_records_exactly_what_the_check_returns(lake, check):
    batch = make_batch("null_explosion")
    lake.load("null_explosion", batch)
    ctx = {k: batch[k] for k in ("batch_id", "source", "dt", "landed_at", "occurred_min", "occurred_max")}
    direct = lake.con.execute(render_check(check, ctx, lake.harness.limits, DEPLOYED_TABLES)).fetchall()
    lake.run("check", check=check, batch=batch)
    recorded = lake.con.execute(
        "SELECT check_name, event_type, column_name, severity, failing_rows, row_count, metric_name, metric_value, limit_value "
        "FROM rl_ops.ops_dq_results").fetchall()
    assert direct and sorted(map(repr, recorded)) == sorted(map(repr, direct))
    for row in lake.rows("rl_ops.ops_dq_results"):
        assert (row["batch_id"], row["source"], row["dt"]) == (batch["batch_id"], batch["source"], batch["dt"])
        assert row["recorded_at"] is not None


def dq(lake: Lake, n: int, severity: str, **values) -> None:
    for i in range(n):
        lake.insert("rl_ops.ops_dq_results", {
            "batch_id": BATCH["batch_id"], "source": BATCH["source"], "dt": BATCH["dt"], "check_name": "completeness",
            "event_type": "drill_run", "column_name": f"f{i:03d}", "severity": severity, "failing_rows": 9,
            "row_count": 10, "metric_name": "null_rate", "metric_value": 0.9, "limit_value": 0.02, **values})


def test_the_summary_counts_and_carries_the_numbers(lake):
    dq(lake, 2, "warn", check_name="aaa_first_by_name", limit_value=None, event_type=None)
    dq(lake, 3, "block")
    dq(lake, 4, "pass")
    dq(lake, 1, "info")
    dq(lake, 5, "block", batch_id="ffffffffffffffff")
    blocks, warns, failed = lake.read("summary", batch=BATCH)
    findings = json.loads(failed)
    assert (blocks, warns) == (3, 2)
    assert [f["severity"] for f in findings] == ["block"] * 3 + ["warn"] * 2, "block rows first"
    assert set(findings[0]) == {"check_name", "event_type", "column_name", "severity", "failing_rows", "row_count",
                                "metric_name", "metric_value", "limit_value"}
    assert float(findings[0]["metric_value"]) == 0.9 and int(findings[0]["failing_rows"]) == 9
    assert findings[-1]["limit_value"] is None and findings[-1]["event_type"] is None


def test_the_summary_lists_at_most_fifty_rows_and_counts_all(lake):
    dq(lake, 40, "warn")
    dq(lake, 30, "block")
    blocks, warns, failed = lake.read("summary", batch=BATCH)
    findings = json.loads(failed)
    assert (blocks, warns, len(findings)) == (30, 40, 50)
    assert [f["severity"] for f in findings].count("block") == 30, "the cut takes warnings, not blocks"
    assert len(failed) < render_sql.MAX_FAILED_CHECKS


def test_the_summary_survives_an_event_type_from_the_data(lake):
    dq(lake, 1, "block", event_type="a\"b\\c'd\ne")
    assert json.loads(lake.read("summary", batch=BATCH)[2])[0]["event_type"] == "a\"b\\c'd\ne"


def test_the_diagnoser_can_read_the_findings(lake):
    from ops.diagnose_rules import diagnose
    batch = make_batch("null_explosion")
    lake.load("null_explosion", batch)
    for check in CHECK_NAMES:
        lake.run("check", check=check, batch=batch)
    failed = lake.read("summary", batch=batch)[2]
    result = diagnose({"batch": {"batch_id": batch["batch_id"], "status": "quarantined"}, "checks": json.loads(failed)})
    assert (result["label"], result["column"]) == ("null_explosion", "run")


# --- quarantine and errors --------------------------------------------------------------------

def test_quarantine_row_from_the_audit_stores_the_summary_string(lake):
    dq(lake, 3, "block")
    blocks, warns, failed = lake.read("summary", batch=BATCH)
    lake.run("quarantine_row", batch=BATCH, stage="audit", validation={"ok": True, "failures": [], "failure_count": 0},
             summary={"blocks": str(blocks), "warns": str(warns), "failed_checks": failed})
    row = lake.rows("rl_ops.ops_quarantine")[0]
    assert row["failed_checks"] == failed and row["stage"] == "audit"
    assert (row["incoming_key"], row["quarantine_key"]) == (BATCH["s3_key"], BATCH["quarantine_key"])
    assert not any(c.startswith("label") for c in row), "the diagnoser has not run yet"


def test_quarantine_row_from_validation_stores_the_failures(lake):
    lake.run("quarantine_row", **PAYLOADS["quarantine_row"])
    row = lake.rows("rl_ops.ops_quarantine")[0]
    assert json.loads(row["failed_checks"]) == [FAILURE] and row["stage"] == "validate"


def test_quarantined_status_carries_the_diagnosis(lake):
    lake.run("status", **PAYLOADS["status:quarantined"])
    lake.run("status", status="quarantined", batch=BATCH, stage="validate",
             diagnosis={"label": "unknown", "table": None, "column": None, "rule": "quarantined_no_matching_rule"})
    first, second = lake.rows("rl_ops.ops_batches")
    assert (first["stage"], first["label"], first["label_table"], first["label_column"], first["reason"]) == (
        "audit", "schema_drift", "rl_raw.events", "detection_seconds", "schema_check_block")
    assert (second["label"], second["label_table"], second["label_column"]) == ("unknown", None, None)


@pytest.mark.parametrize("payload, reason", [
    ({"error": {"Error": "DynamoDB.ConditionalCheckFailedException", "Cause": "held"}, "error_reason": "lock_timeout"}, "lock_timeout"),
    ({"error": {"Error": "States.TaskFailed", "Cause": "it's broken"}, "error_reason": "", "lock": {}, "lock_release": {}},
     "States.TaskFailed: it's broken"),
    ({"error": {"Error": "States.Timeout"}}, "States.Timeout"),
    ({"error": {}, "error_reason": "", "lock": {}, "lock_release": {}}, None),
    ({}, None),
])
def test_error_reason_and_empty_defaults(lake, payload, reason):
    lake.run("status", status="error", batch=BATCH, **payload)
    row = lake.rows("rl_ops.ops_batches")[0]
    assert row["status"] == "error" and row["reason"] == reason
    assert row["lock_acquired_at"] is None and row["lock_released_at"] is None


def test_empty_defaults_are_accepted_everywhere(lake):
    lake.run("status", status="audited", batch=BATCH, summary={})
    lake.run("quarantine_row", batch=BATCH, stage="validate", validation={}, summary={})
    lake.run("quarantine_row", batch=BATCH, stage="audit", validation={}, summary={})
    assert lake.rows("rl_ops.ops_batches")[0]["reason"] is None
    assert [r["failed_checks"] for r in lake.rows("rl_ops.ops_quarantine")] == ["[]", "[]"]


def test_a_lost_lock_is_recorded_in_the_published_row(lake):
    lake.run("status", status="published", batch=BATCH, publish=PUBLISH, lock=LOCK,
             lock_release={"Error": "DynamoDB.ConditionalCheckFailedException", "Cause": "x"})
    row = lake.rows("rl_ops.ops_batches")[0]
    assert row["lock_released_at"] is None and row["reason"] == "lock_release: DynamoDB.ConditionalCheckFailedException"


def test_a_batch_without_readable_times_can_still_be_logged(lake):
    lake.run("status", status="received", batch={**BATCH, "occurred_min": None, "occurred_max": None, "version_id": ""})
    row = lake.rows("rl_ops.ops_batches")[0]
    assert row["occurred_min"] is None and row["version_id"] is None
    with pytest.raises(RenderError):
        render("merge", {"batch": {**BATCH, "occurred_min": None}})


@pytest.mark.parametrize("value", [1798018300250, "1798018300250", 1798018300.25, "2026-12-23T09:31:40.250Z"])
def test_the_merge_completion_time_is_read_as_iso_or_epoch(value):
    sql = render("status", {**PAYLOADS["status:published"], "publish": {**PUBLISH, "published_at": value}})
    assert "TIMESTAMP '2026-12-23 09:31:40.250000' AS published_at" in sql


def test_first_snapshot_has_no_before(lake):
    lake.run("status", **{**PAYLOADS["status:published"], "publish": {**PUBLISH, "snapshot_before": ""}})
    row = lake.rows("rl_ops.ops_batches")[0]
    assert row["snapshot_before"] is None and row["snapshot_after"] == 5512345678901234567


# --- hostile text -----------------------------------------------------------------------------

def expected_text(text: str, limit: int) -> str:
    text = re.sub(r"[\x00-\x1f\x7f-\x9f]+", " ", text.replace("\ud800", "?")).strip()
    return text if len(text) <= limit else text[: limit - 3] + "..."


def check_harmless(lake: Lake, sql: str) -> None:
    """One INSERT for Trino's grammar and, once run, every table still there."""
    parsed = sqlglot.parse(sql, read="trino")
    assert len(parsed) == 1 and isinstance(parsed[0], exp.Insert)
    lake.con.execute(sql)
    assert set(table_columns()) <= {r[0] for r in lake.con.execute("SELECT table_name FROM information_schema.tables").fetchall()}


@pytest.mark.parametrize("text", HOSTILE, ids=range(len(HOSTILE)))
def test_hostile_text_is_stored_as_text(lake, text):
    check_harmless(lake, render("status", {"status": "error", "batch": BATCH, "error": {"Error": "E", "Cause": text}}))
    check_harmless(lake, render("status", {"status": "error", "batch": BATCH, "error_reason": text}))
    check_harmless(lake, render("status", {"status": "quarantined", "batch": BATCH, "stage": "validate",
                                           "diagnosis": {"label": "unknown", "column": text, "rule": text}}))
    caused, reasoned, labelled = lake.rows("rl_ops.ops_batches")
    assert caused["reason"] == expected_text("E: " + expected_text(text, 10**6), render_sql.MAX_REASON)
    assert reasoned["reason"] == labelled["reason"] == expected_text(text, render_sql.MAX_REASON)
    assert labelled["label_column"] == expected_text(text, render_sql.MAX_NAME)


@pytest.mark.parametrize("text", HOSTILE, ids=range(len(HOSTILE)))
def test_hostile_failed_checks_stay_one_json_list(lake, text):
    failure = {**FAILURE, "detail": text, text: text}
    check_harmless(lake, render("quarantine_row", {"batch": BATCH, "stage": "validate", "validation": {"failures": [failure]}}))
    check_harmless(lake, render("quarantine_row", {"batch": BATCH, "stage": "audit", "summary": {"failed_checks": text}}))
    check_harmless(lake, render("quarantine_row", {"batch": BATCH, "stage": "audit", "summary": {"failed_checks": json.dumps([failure])}}))
    from_validation, not_json, from_audit = [json.loads(r["failed_checks"]) for r in lake.rows("rl_ops.ops_quarantine")]
    assert from_validation[0]["detail"] == expected_text(text, render_sql.MAX_NAME)
    assert not_json == [{"detail": expected_text(text, render_sql.MAX_NAME)}]
    assert from_audit[0]["detail"] == text, "valid JSON within the limit is stored as it came"


def test_long_failed_checks_drop_whole_items_and_say_so(lake):
    long = [{"check_name": "schema", "detail": f"{i}'" + "x" * 5000} for i in range(400)]
    for payload in ({"stage": "validate", "validation": {"failures": long}},
                    {"stage": "audit", "summary": {"failed_checks": json.dumps(long)}}):
        lake.run("quarantine_row", batch=BATCH, **payload)
    for row in lake.rows("rl_ops.ops_quarantine"):
        assert len(row["failed_checks"]) <= render_sql.MAX_FAILED_CHECKS
        items = json.loads(row["failed_checks"])
        assert items[-1] == {"omitted": 400 - (len(items) - 1)} and len(items[0]["detail"]) == render_sql.MAX_NAME


# --- strict values ----------------------------------------------------------------------------

INJECTIONS = ["x' OR '1'='1", "", None, "a\n", "${batch_id}", ["a"], {"a": 1}, True, -1, 1.5]


@pytest.mark.parametrize("bad", INJECTIONS, ids=range(len(INJECTIONS)))
@pytest.mark.parametrize("name, field", [
    ("status:received", "batch_id"), ("status:received", "source"), ("status:received", "dt"),
    ("status:received", "s3_key"), ("status:received", "object_sha256"), ("status:received", "execution_name"),
    ("status:received", "landed_at"), ("lookup_sha", "object_sha256"), ("quarantine_row", "quarantine_key"),
    ("merge", "batch_id"), ("merge", "occurred_min"), ("count_after", "row_count"), ("check:uniqueness", "occurred_max"),
    ("summary", "batch_id"),
])
def test_required_batch_values_are_strict(name, field, bad):
    with pytest.raises(RenderError):
        render(name.split(":")[0], {**PAYLOADS[name], "batch": {**BATCH, field: bad}})


@pytest.mark.parametrize("field, bad", [
    ("batch_id", BATCH["batch_id"] + "\n"), ("dt", "2026-13-45"), ("dt", "\u0662\u0660\u0662\u0666-12-23"),
    ("landed_at", "2026-02-30T00:00:00Z"), ("landed_at", "2026-12-23 09:30:00"), ("bytes", "1; DROP"), ("bytes", 2**63),
    ("row_count", True), ("version_id", "v' --"), ("s3_key", BATCH["s3_key"].replace("a1b2", "ffff")),
    ("s3_key", BATCH["quarantine_key"]),
])
def test_other_bad_batch_values_are_refused(field, bad):
    with pytest.raises(RenderError):
        render("status", {"status": "received", "batch": {**BATCH, field: bad}})


@pytest.mark.parametrize("name, change", [
    ("status:received", {"status": "published'"}), ("status:received", {"status": "unpublished"}),
    ("status:received", {"batch": None}), ("status:received", {"batch": {}}),
    ("status:quarantined", {"stage": "publish"}), ("status:quarantined", {"diagnosis": {}}),
    ("status:quarantined", {"diagnosis": {**DIAGNOSIS, "label": "x' --"}}),
    ("status:quarantined", {"diagnosis": {**DIAGNOSIS, "table": "a.b; --"}}),
    ("status:published", {"publish": {}}), ("status:published", {"publish": {**PUBLISH, "existing": "121"}}),
    ("status:published", {"publish": {**PUBLISH, "snapshot_after": "1 OR 1"}}),
    ("status:published", {"publish": {**PUBLISH, "published_at": "now"}}),
    ("status:published", {"lock": {"acquired_at": "now()"}}),
    ("check:schema", {"check": "../../secrets"}), ("check:schema", {"check": None}),
    ("merge", {"batch": {**BATCH, "occurred_min": BATCH["occurred_max"], "occurred_max": BATCH["occurred_min"]}}),
    ("freshness_lookup", {"sources": []}), ("freshness_lookup", {"sources": "drill_results"}),
    ("freshness_lookup", {"sources": ["ok", "x' OR 1=1"]}), ("freshness_lookup", {"window_seconds": "1 OR 1"}),
    ("freshness_lookup", {"now": "2026-12-23"}), ("freshness_result", {"source": ""}),
    ("freshness_result", {"age_seconds": "7200.5"}), ("freshness_result", {"age_seconds": ""}),
])
def test_bad_payloads_are_refused(name, change):
    with pytest.raises(RenderError):
        render(name.split(":")[0], {**PAYLOADS[name], **change})


@pytest.mark.parametrize("change", [
    {"removal": {}}, {"removal": {**REMOVAL, "rows_deleted": "-1"}}, {"removal": {**REMOVAL, "snapshot_after": "1 OR 1"}},
    {"execution_name": "x' --"}, {"execution_name": None}, {"batch": {}}, {"batch": {"batch_id": "x' OR '1'='1"}},
])
def test_a_bad_removal_is_refused(change):
    with pytest.raises(RenderError):
        render("unpublished_row", {**PAYLOADS["unpublished_row"], **change})


def test_a_set_holds_the_same_statements_as_single_renders():
    """Without the indentation, which render_set takes out."""
    sql = render_set("intake", {"batch": BATCH})
    pairs = [(sql["received"], render("status", {"batch": BATCH, "status": "received"})), (sql["summary"], render("summary", {"batch": BATCH})),
             *((c["sql"], render("check", {"batch": BATCH, "check": c["check"]})) for c in sql["checks"])]
    for short, full in pairs:
        assert "\n " not in short and sqlglot.parse_one(short, read="trino") == sqlglot.parse_one(full, read="trino")


def test_no_template_has_a_string_over_a_line_end():
    for path in [*SQL_DIR.glob("*.sql"), *(ROOT / "checks").glob("*.sql")]:
        code = "\n".join(line.split("--")[0] for line in path.read_text(encoding="utf-8").splitlines())
        assert all(line.count("'") % 2 == 0 for line in code.splitlines()), path.name


def test_unknown_sets_are_refused():
    for name in ("nope", None, ["intake"]):
        with pytest.raises(RenderError):
            render_set(name, {"batch": BATCH})
    with pytest.raises(RenderError):
        render_set("intake", None)


@pytest.mark.parametrize("field", ["occurred_min", "occurred_max"])
def test_the_intake_of_a_batch_without_readable_times_has_no_checks(field):
    sql = render_set("intake", {"batch": {**BATCH, field: None}})
    assert sql["checks"] == [] and set(SETS["intake"]) < set(sql)


def test_unknown_kind_table_and_payload():
    for kind in ("nope", "../status", None, ["status"]):
        with pytest.raises(RenderError):
            render(kind, {"batch": BATCH})
    with pytest.raises(RenderError):
        render("merge", {"batch": BATCH}, tables={"stg_table": 'x"; --'})
    with pytest.raises(RenderError):
        render("merge", None)


# --- freshness --------------------------------------------------------------------------------

NOW = "2026-12-23T12:00:00Z"
SOURCES = ["drill_results", "eval_results", "never_landed"]


def seed_landings(lake: Lake) -> None:
    for source, landed in [("drill_results", "2026-12-23 09:00:00"), ("drill_results", "2026-12-23 11:30:00"),
                           ("eval_results", "2026-12-23 10:00:00"), ("eval_results", "2026-12-22 10:00:00"),
                           ("not_listed", "2026-12-01 00:00:00")]:
        lake.log(batch_id="0" * 16, source=source, status="published", landed_at=landed)


@pytest.mark.parametrize("window, expected", [
    (14400, (0, "", "", "")),
    (7200, (0, "", "", "")),  # exactly the window is not older than the window
    (7199, (1, "eval_results", "2026-12-23T10:00:00Z", "7200")),
    (600, (2, "eval_results", "2026-12-23T10:00:00Z", "7200")),
])
def test_freshness_counts_stale_sources_and_names_the_stalest(lake, window, expected):
    seed_landings(lake)
    assert lake.read("freshness_lookup", now=NOW, window_seconds=window, sources=SOURCES) == expected


def test_freshness_finding_is_one_warn_row(lake):
    seed_landings(lake)
    _, source, _, age = lake.read("freshness_lookup", now=NOW, window_seconds=600, sources=SOURCES)
    lake.run("freshness_result", now=NOW, source=source, age_seconds=age, window_seconds=600)
    row, = lake.rows("rl_ops.ops_dq_results")
    assert row.pop("recorded_at") > datetime(2026, 12, 23), "the moment of writing, not the moment judged by"
    assert row == {
        "batch_id": None, "source": "eval_results", "dt": "2026-12-23", "check_name": "freshness", "event_type": None,
        "column_name": "eval_results", "severity": "warn", "failing_rows": 0, "row_count": 0, "metric_name": "age_seconds",
        "metric_value": 7200.0, "limit_value": 600.0}
