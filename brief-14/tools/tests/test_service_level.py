"""tools/service_level.py without AWS: every number on small tables with a known answer, and that nothing missing, empty,
stale or changing is ever shown as ok."""

from __future__ import annotations

import datetime as dt
import json
import re
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import duckdb
import pytest
import sqlglot
from sqlglot import exp

from gateway.functions.metric.switch import ENABLED_PARAMETER, RELEASE_ID, RELEASE_PARAMETER
from gateway.tests.fakes import ACCOUNT, Clock, FakeAthena, FakeSSM
from semantic import model as semantic_model
from tools import service_level as sl

MODEL = semantic_model.load()
TABLES = sorted(d.table for d in MODEL.datasets.values())
NOW = dt.datetime(2026, 12, 23, 12, 0, tzinfo=dt.timezone.utc)
RELEASE = "20261223-0900-41-1"
SNAPSHOTS = {table: str(2**53 + 1 + 2 * index) for index, table in enumerate(TABLES)}


def test_the_tables_of_the_other_briefs_have_the_columns_the_page_reads():
    """World and the fixtures make these tables by hand, so a renamed column would show only on Athena."""
    root = Path(__file__).resolve().parents[3]
    releases = (root / "brief-11" / "dbt" / "models" / "ops" / "ops_releases.sql").read_text(encoding="utf-8")
    assert {"release_id", "started_at", "finished_at"} <= set(re.findall(r" as (\w+),?$", releases, re.M))
    assert f"'release_id': '^{RELEASE_ID.pattern}$'" in releases, "the function would refuse a release ID that dbt accepts"
    migration = (root / "brief-12" / "ops" / "migrations" / "0001_ops_tables.sql").read_text(encoding="utf-8")
    table = re.search(r"ops_batches\s*\((.*?)\n\)", migration, re.S).group(1)
    columns = set(re.findall(r"^\s*(\w+)\s+\w+", table, re.M))
    assert {"batch_id", "source", "object_sha256", "status", "published_at", "recorded_at"} <= columns


class World:
    """Good tables: two batches, both served by the build of the record, and a log that is two hours old."""

    def __init__(self):
        self.duck = duckdb.connect()
        self.duck.execute("CREATE SCHEMA rl_ops; CREATE SCHEMA rl_serve")
        self.duck.execute("CREATE TABLE rl_ops.ops_batches (batch_id VARCHAR, source VARCHAR, object_sha256 VARCHAR, status VARCHAR, published_at TIMESTAMP, recorded_at TIMESTAMP)")
        self.duck.execute("CREATE TABLE rl_ops.ops_releases (release_id VARCHAR, started_at TIMESTAMP, finished_at TIMESTAMP)")
        for dataset in MODEL.datasets.values():
            lag = "" if "lag_seconds" not in dataset.columns else ", lag_seconds DOUBLE"
            self.duck.execute(f"CREATE TABLE rl_serve.{dataset.table} ({dataset.time_column} DATE{lag})")
            values = "('2026-12-22', 60.0), ('2026-12-23', 90.5)" if lag else "('2026-12-22')"
            self.duck.execute(f"INSERT INTO rl_serve.{dataset.table} VALUES {values}")
            self.duck.execute(f'CREATE TABLE rl_serve."{dataset.table}$snapshots" AS SELECT {SNAPSHOTS[dataset.table]} AS snapshot_id, TIMESTAMP \'2026-12-23 09:05:00\' AS committed_at')
        self.batch("a", "published", "2026-12-22 10:00:00")
        self.batch("b", "published", "2026-12-23 08:00:00")
        self.release(RELEASE, "2026-12-23 09:00:00", "2026-12-23 09:10:00")
        self.values = {ENABLED_PARAMETER: "true", RELEASE_PARAMETER: json.dumps({"serve_release_id": RELEASE, "snapshots": SNAPSHOTS})}
        self.now = NOW

    def batch(self, batch, status, recorded, published=True, sha=None, source="drills_b03"):
        self.duck.execute("INSERT INTO rl_ops.ops_batches VALUES (?, ?, ?, ?, ?, ?)",
                          [batch, source, sha or f"sha-{batch}", status, recorded if published and status in ("published", "unpublished") else None, recorded])

    def release(self, name, started, finished):
        self.duck.execute("INSERT INTO rl_ops.ops_releases VALUES (?, ?, ?)", [name, started, finished])

    def page(self, **arguments):
        return sl.build(sl.duck_query(self.duck), lambda: self.values, MODEL, self.now, fixtures=False, **arguments)

    def lines(self, **arguments):
        return parse(self.page(**arguments))


def parse(page: str) -> dict[str, tuple[str, str, str]]:
    rows = [[cell.strip() for cell in line.strip("|").split("|")] for line in page.splitlines() if line.startswith("| ")]
    assert all(len(row) == 4 for row in rows)
    return {row[0]: tuple(row[1:]) for row in rows if row[0] != "Number"}


@pytest.fixture
def world():
    result = World()
    yield result
    result.duck.close()


def test_a_good_state_is_ok_and_uses_counts_not_percentages(world):
    page = world.page()
    lines = parse(page)
    assert {name: line[:2] for name, line in lines.items()} == {
        sl.LAG_HISTORY: ("2 of 2 batches", "ok"),
        sl.LAG_NOW: ("0 batches", "ok"),
        sl.PIPELINE: ("90.5 s", "info"),
        sl.LANDED: ("2 of 2 objects", "ok"),
        sl.SERVED: ("2 of 2 batches", "ok"),
        sl.FILLED: ("5 of 5 tables", "ok"),
        sl.RELEASE: (RELEASE, "info"),
        sl.RELEASE_TIME: ("2026-12-23 09:10 UTC", "ok"),
        sl.TOOL: ("open", "ok"),
        sl.SNAPSHOTS: ("5 of 5 tables", "ok"),
    }
    assert "%" not in page
    assert "The contracts are active." in page
    assert "FIXTURES" not in page


def test_lag_separates_late_overdue_and_waiting(world):
    world.batch("late", "published", "2026-12-20 10:00:00")  # the first build after it is on 23 December
    world.release("other", "2026-12-23 09:30:00", "2026-12-23 09:40:00")
    world.batch("waiting", "published", "2026-12-23 09:31:00")  # published during that build, so it does not count for it
    lines = world.lines()
    assert lines[sl.LAG_HISTORY][:2] == ("2 of 3 batches", "not ok")
    assert lines[sl.LAG_HISTORY][2] == "1 served late, 0 overdue"
    assert lines[sl.LAG_NOW] == ("1 batch", "ok", "oldest published 0 d 2 h 29 min ago, 0 longer than 1 day")
    world.now = NOW + dt.timedelta(days=2)
    lines = world.lines()
    assert lines[sl.LAG_HISTORY][:2] == ("2 of 4 batches", "not ok")
    assert lines[sl.LAG_NOW][:2] == ("1 batch", "not ok")  # an old log does not hide a broken promise


def test_the_limit_itself_is_in_time(world):
    world.duck.execute("DELETE FROM rl_ops.ops_batches")
    world.batch("edge", "published", "2026-12-22 09:10:00")
    assert world.lines()[sl.LAG_HISTORY][0] == "1 of 1 batches"
    world.duck.execute("UPDATE rl_ops.ops_batches SET published_at = '2026-12-22 09:09:59'")
    assert world.lines()[sl.LAG_HISTORY][0] == "0 of 1 batches"


def test_a_batch_without_a_time_of_publication_is_not_ok_silently(world):
    world.batch("undated", "published", "2026-12-23 08:30:00", published=False)
    lines = world.lines()
    assert lines[sl.LAG_HISTORY][1] == lines[sl.LAG_NOW][1] == "unknown"
    assert "1 more without a time" in lines[sl.LAG_HISTORY][2]


def test_completeness_names_every_way_to_be_missing(world):
    world.batch("q", "received", "2026-12-23 07:00:00")
    world.batch("q", "quarantined", "2026-12-23 07:01:00")
    world.batch("e", "error", "2026-12-23 07:00:00")
    world.batch("u", "published", "2026-12-23 07:00:00")
    world.batch("u", "unpublished", "2026-12-23 07:30:00")
    world.batch("f", "audited", "2026-12-23 11:00:00")
    world.batch("s", "quarantined", "2026-12-23 07:00:00", source="synthetic_drills")
    lines = world.lines()
    assert lines[sl.LANDED] == ("2 of 6 objects", "not ok", "1 in quarantine, 1 failed, 1 removed after publication, 1 in flight")
    assert lines[sl.SERVED][:2] == ("2 of 2 batches", "ok")


def test_the_same_bytes_count_once(world):
    world.batch("e", "error", "2026-12-23 07:00:00", sha="same")
    world.batch("again", "published", "2026-12-23 08:00:00", sha="same")
    world.batch("copy", "duplicate_object", "2026-12-23 08:30:00", sha="same")
    assert world.lines()[sl.LANDED][:2] == ("3 of 3 objects", "ok")


@pytest.mark.parametrize("status", ["audited", "a_new_status"])
def test_an_open_or_strange_status_is_unknown(world, status):
    world.batch("f", status, "2026-12-23 11:00:00")
    assert world.lines()[sl.LANDED][:2] == ("2 of 3 objects", "unknown")


def test_served_batches_are_compared_as_of_the_newest_build(world):
    world.batch("after", "published", "2026-12-23 10:00:00")
    assert world.lines()[sl.SERVED][:2] == ("2 of 2 batches", "ok")
    world.duck.execute("DELETE FROM rl_serve.srv_ingest_lag WHERE lag_seconds > 80")
    assert world.lines()[sl.SERVED][:2] == ("1 of 2 batches", "not ok")
    world.duck.execute("INSERT INTO rl_serve.srv_ingest_lag VALUES ('2026-12-23', 1), ('2026-12-23', 1)")
    assert world.lines()[sl.SERVED][:2] == ("unknown", "unknown")


def test_an_empty_serving_table_is_named(world):
    world.duck.execute("DELETE FROM rl_serve.srv_data_drills")
    value, status, note = world.lines()[sl.FILLED]
    assert (value, status) == ("4 of 5 tables", "not ok") and "srv_data_drills: empty" in note


@pytest.mark.parametrize("newest, text", [("2026-12-22 11:00:00", "is stale"), ("2026-12-23 12:06:00", "in the future")])
def test_a_log_that_is_stale_or_from_the_future_supports_no_ok(world, newest, text):
    world.duck.execute(f"UPDATE rl_ops.ops_batches SET published_at = '2026-12-22 10:00:00', recorded_at = '{newest}'")
    world.duck.execute("UPDATE rl_ops.ops_releases SET started_at = '2026-12-23 12:10:00' WHERE true")
    lines = world.lines()
    for name in (sl.LAG_NOW, sl.LANDED, sl.SERVED):
        assert lines[name][1] == "unknown" and text in lines[name][2], name


def test_empty_tables_are_unknown(world):
    for table in ("rl_ops.ops_batches", "rl_ops.ops_releases", "rl_serve.srv_ingest_lag"):
        world.duck.execute(f"DELETE FROM {table}")
    lines = world.lines()
    for name in (sl.LAG_HISTORY, sl.LAG_NOW, sl.PIPELINE, sl.LANDED, sl.SERVED, sl.RELEASE_TIME):
        assert lines[name][:2] == ("unknown", "unknown"), name


@pytest.mark.parametrize("missing, lost", [
    ("rl_ops.ops_batches", {sl.LAG_HISTORY, sl.LAG_NOW, sl.LANDED, sl.SERVED}),
    ("rl_ops.ops_releases", {sl.LAG_HISTORY, sl.LAG_NOW, sl.SERVED, sl.RELEASE_TIME}),
    ("rl_serve.srv_ingest_lag", {sl.PIPELINE, sl.SERVED, sl.FILLED}),
    ('rl_serve."srv_tool_calls$snapshots"', {sl.SNAPSHOTS}),
])
def test_a_missing_table_loses_only_its_own_numbers(world, missing, lost):
    world.duck.execute(f"DROP TABLE {missing}")
    lines = world.lines()
    assert {name for name, line in lines.items() if line[0] == "unknown"} == lost
    # Without proof of the snapshots, the served batches are counted but not ok.
    assert {name for name, line in lines.items() if line[1] == "unknown"} == lost | ({sl.SERVED} if sl.SNAPSHOTS in lost else set())


@pytest.mark.parametrize("values, reason", [
    ({ENABLED_PARAMETER: "true", RELEASE_PARAMETER: '{"serve_release_id": null, "snapshots": {}}'}, "names no release"),
    ({ENABLED_PARAMETER: "true", RELEASE_PARAMETER: "not JSON"}, "names no release"),
    ({ENABLED_PARAMETER: "true"}, "names no release"),
    ({ENABLED_PARAMETER: "false", RELEASE_PARAMETER: json.dumps({"serve_release_id": RELEASE, "snapshots": SNAPSHOTS})}, "switch is not true"),
    ({RELEASE_PARAMETER: json.dumps({"serve_release_id": RELEASE, "snapshots": SNAPSHOTS})}, "switch is not true"),
])
def test_the_tool_is_closed_when_the_function_would_refuse(world, values, reason):
    world.values = values
    lines = world.lines()
    assert lines[sl.TOOL][:2] == ("closed", "not ok") and reason in lines[sl.TOOL][2]
    if "names no release" in reason:
        assert {lines[name][1] for name in (sl.RELEASE, sl.RELEASE_TIME, sl.SNAPSHOTS, sl.SERVED)} == {"unknown"}


def test_unreadable_parameters_are_unknown_not_closed(world):
    def fail():
        raise RuntimeError(f"denied for arn:aws:iam::{ACCOUNT}:role/x | second\nline")

    page = sl.build(sl.duck_query(world.duck), fail, MODEL, NOW, fixtures=False)
    lines = parse(page)
    assert {lines[name][:2] for name in (sl.RELEASE, sl.RELEASE_TIME, sl.TOOL, sl.SNAPSHOTS)} == {("unknown", "unknown")}
    assert ACCOUNT not in page and "<account>" in page


def test_a_record_that_changes_during_the_page_supports_no_ok(world):
    answers = [world.values, {**world.values, RELEASE_PARAMETER: '{"serve_release_id": null, "snapshots": {}}'}]
    lines = parse(sl.build(sl.duck_query(world.duck), lambda: answers.pop(0), MODEL, NOW, fixtures=False))
    for name in (sl.RELEASE_TIME, sl.TOOL, sl.SNAPSHOTS, sl.SERVED, sl.FILLED):
        assert lines[name][1] == "unknown" and "changed while" in lines[name][2], name


def test_snapshots_and_releases_that_do_not_match(world):
    world.duck.execute('INSERT INTO rl_serve."srv_tool_calls$snapshots" VALUES (7, \'2026-12-23 11:00:00\')')
    world.release("newer", "2026-12-23 10:55:00", "2026-12-23 11:05:00")
    lines = world.lines()
    assert lines[sl.SNAPSHOTS] == ("4 of 5 tables", "not ok", "different or not in the record: srv_tool_calls")
    assert lines[sl.RELEASE_TIME][1] == "not ok" and "newer" in lines[sl.RELEASE_TIME][2]
    assert lines[sl.SERVED][1] == "unknown"


def test_the_promise_comes_from_the_contracts(world, tmp_path):
    folder = tmp_path / "serve"
    shutil.copytree(sl.CONTRACTS, folder)
    assert sl.promise(MODEL, folder) == sl.Promise(1, True)
    paths = sorted(folder.glob("*.odcs.yaml"))
    active = paths[0].read_text(encoding="utf-8")
    paths[0].write_text(active.replace("status: active", "status: draft"), encoding="utf-8")
    assert "**This is a proposal:**" in world.page(contracts=folder), "one draft is enough"
    paths[0].write_text(active, encoding="utf-8")
    for path in paths:
        path.write_text(path.read_text(encoding="utf-8").replace("    value: 1\n", "    value: 2\n"), encoding="utf-8")
    page = world.page(contracts=folder)
    assert "within 2 days" in page and "The contracts are active." in page
    paths[0].write_text(paths[0].read_text(encoding="utf-8").replace("    value: 2\n", "    value: 3\n"), encoding="utf-8")
    lines = world.lines(contracts=folder)
    for name in (sl.LAG_HISTORY, sl.LAG_NOW, sl.LANDED):
        assert lines[name][1] == "unknown" and "different latencies" in lines[name][2]


def test_every_query_is_one_athena_select_over_known_tables():
    allowed = {("rl_ops", "ops_batches"), ("rl_ops", "ops_releases")} | {("rl_serve", t) for t in TABLES} | {("rl_serve", f"{t}$snapshots") for t in TABLES}
    for name, sql in sl.queries(MODEL, 1, NOW).items():
        statements = sqlglot.parse(sql, read="athena")
        assert len(statements) == 1 and isinstance(statements[0], (exp.Select, exp.Union)), name
        inner = {cte.alias for cte in statements[0].find_all(exp.CTE)}
        assert {(t.db, t.name) for t in statements[0].find_all(exp.Table) if t.name not in inner or t.db} <= allowed, name
        assert "$days" not in sql and "$now" not in sql


class ReadOnlySSM(FakeSSM):
    pass  # it has get_parameters and nothing else, so a write would fail


def test_live_uses_the_etl_workgroup_and_gives_the_same_page(world):
    athena, clock = FakeAthena(world.duck), Clock()
    ssm = ReadOnlySSM(release=world.values[RELEASE_PARAMETER])
    assert sl.live(athena, ssm, NOW, clock=clock, sleep=clock.sleep) == world.page()
    assert {call["WorkGroup"] for call in athena.started} == {"rl-data-etl"}
    assert len(athena.started) == len(sl.queries(MODEL, 1, NOW))


@pytest.mark.parametrize("outcome", ["FAILED", "SCAN_LIMIT", "NEVER"])
def test_failed_queries_give_unknown_and_no_account_id(world, outcome):
    athena, clock = FakeAthena(world.duck, outcome=outcome), Clock()
    page = sl.live(athena, ReadOnlySSM(release=world.values[RELEASE_PARAMETER]), NOW, clock=clock, sleep=clock.sleep)
    lines = parse(page)
    assert {name for name, line in lines.items() if line[1] != "unknown"} == {sl.RELEASE, sl.TOOL}
    assert ACCOUNT not in page
    assert len(athena.stopped) == (len(athena.started) if outcome == "NEVER" else 0)


@pytest.mark.parametrize(("outcome", "code"), [("SUCCEEDED", 0), ("FAILED", 1)])
def test_the_live_command_fails_when_no_query_was_answered(world, monkeypatch, capsys, outcome, code):
    clients = {"athena": FakeAthena(world.duck, outcome=outcome), "ssm": ReadOnlySSM(release=world.values[RELEASE_PARAMETER])}
    profiles = []

    def session(profile_name, region_name):
        profiles.append(profile_name)
        return SimpleNamespace(client=clients.__getitem__)

    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(Session=session))
    assert sl.main(["live", "--profile", "mine"]) == code and profiles == ["mine"]
    seen = capsys.readouterr()
    assert bool(seen.out) == (code == 0) and ("no query on Athena" in seen.err) == (code == 1)
    assert ACCOUNT not in seen.out + seen.err


def test_the_live_command_does_not_fall_back_to_the_default_profile(capsys):
    with pytest.raises(SystemExit):
        sl.main(["live"])
    assert "--profile" in capsys.readouterr().err


def test_the_offline_page_says_that_it_is_invented(capsys):
    assert sl.main(["offline"]) == 0
    page = capsys.readouterr().out
    assert page.splitlines()[0].endswith("(MADE FROM FIXTURES)")
    assert "Every number on this page is invented" in page
    assert {line[1] for line in parse(page).values()} == {"ok", "not ok", "unknown", "info"}
    assert "\r" not in page and page.isascii()


def test_sql_prints_every_query(capsys):
    assert sl.main(["sql"]) == 0
    assert re.findall(r"^-- (\w+)$", capsys.readouterr().out, re.M) == list(sl.queries(MODEL, 1, NOW))
