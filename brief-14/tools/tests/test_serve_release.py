"""tools/serve_release.py without AWS: what is written, what the function makes of it, and when nothing is written.

The snapshot query runs on DuckDB, on tables named like the metadata tables of Iceberg."""

from __future__ import annotations

import json
import sys
import types

import duckdb
import pytest
import sqlglot
from sqlglot import exp

from gateway.functions.metric import switch
from gateway.tests.fakes import ACCOUNT, ClientError, Clock, FakeAthena
from semantic import model as semantic_model
from tools import serve_release

MODEL = semantic_model.load()
TABLES = ["srv_data_drills", "srv_drill_runs", "srv_gate_summary", "srv_ingest_lag", "srv_tool_calls"]
RELEASE = "20261223-1200-41-1"
# Odd numbers above 2^53: a reader that goes through a double changes them.
NEWEST = {table: 2**53 + 1 + 2 * index for index, table in enumerate(TABLES)}


class FakeSSM:
    def __init__(self, fail: bool = False):
        self.fail, self.written = fail, []

    def put_parameter(self, Name, Value, Overwrite):  # noqa: N803 - any other argument, like Type or Tags, fails here
        assert Name == "/rl/data/serve/release" and Overwrite is True
        if self.fail:
            raise ClientError("AccessDeniedException")
        self.written.append(Value)
        return {"Version": len(self.written) + 1}


class ChangedAthena(FakeAthena):
    """The rows of the query, changed on the way: `change` gets [[table, snapshot ID], ...]."""

    def __init__(self, duck, change):
        super().__init__(duck)
        self.change = change

    def get_query_results(self, **arguments):
        self._rows = self.change([list(row) for row in self._rows])
        return super().get_query_results(**arguments)


@pytest.fixture
def duck():
    connection = duckdb.connect()
    connection.execute("CREATE SCHEMA rl_serve")
    for table, newest in NEWEST.items():
        connection.execute(f'CREATE TABLE rl_serve."{table}$snapshots" (committed_at TIMESTAMP, snapshot_id BIGINT)')
        # The older snapshot has the larger ID: IDs are random, only the time orders them.
        connection.execute(f'INSERT INTO rl_serve."{table}$snapshots" VALUES (\'2026-12-23 12:00:00\', {newest}), (\'2026-12-22 12:00:00\', {2**62})')
    yield connection
    connection.close()


def finish(ssm, athena, release_id: str = RELEASE, clock: Clock | None = None) -> str:
    clock = clock or Clock()
    return serve_release.finish(ssm, athena, MODEL, release_id, clock=clock, sleep=clock.sleep)


def test_begin_writes_the_closed_record_and_the_function_refuses_it():
    ssm = FakeSSM()
    serve_release.begin(ssm, sleep=lambda _: None)
    assert ssm.written == ['{"serve_release_id": null, "snapshots": {}}']
    assert switch._release_id(ssm.written[0]) is None


def test_finish_writes_the_newest_snapshot_of_all_five_tables_and_the_function_accepts_it(duck):
    ssm, athena = FakeSSM(), FakeAthena(duck)
    assert finish(ssm, athena) == ssm.written[0]
    assert len(ssm.written) == 1
    assert json.loads(ssm.written[0]) == {"serve_release_id": RELEASE, "snapshots": {table: str(newest) for table, newest in NEWEST.items()}}
    assert switch._release_id(ssm.written[0]) == RELEASE
    assert [arguments["WorkGroup"] for arguments in athena.started] == ["rl-data-etl"]


def test_the_query_is_athena_sql_over_the_metadata_tables():
    tree = sqlglot.parse_one(serve_release.snapshot_query(MODEL), read="athena")
    assert sorted((table.db, table.name) for table in tree.find_all(exp.Table)) == [("rl_serve", f"{table}$snapshots") for table in TABLES]
    assert len(list(tree.find_all(exp.Select))) == len(TABLES)
    assert all(not union.args["distinct"] for union in tree.find_all(exp.Union))


@pytest.mark.parametrize("change, message", [
    (lambda rows: rows[1:], "srv_data_drills has no row"),
    (lambda rows: [*rows, rows[0]], "srv_data_drills has "),
    (lambda rows: [[name, "" if name == "srv_ingest_lag" else snapshot] for name, snapshot in rows], "srv_ingest_lag has "),
    (lambda rows: [[name, "-1" if name == "srv_ingest_lag" else snapshot] for name, snapshot in rows], "srv_ingest_lag has "),
    (lambda rows: [*rows, ["srv_other", 7]], "srv_other is not in the semantic file"),
    (lambda rows: [], "srv_data_drills has no row.*srv_tool_calls has no row"),
    (lambda rows: [[name, "9" * 1000] for name, _ in rows], "bytes, a standard parameter holds 4096"),
])
def test_a_wrong_result_writes_nothing_and_names_the_tables(duck, change, message):
    ssm = FakeSSM()
    with pytest.raises(serve_release.ReleaseError, match=message):
        finish(ssm, ChangedAthena(duck, change))
    assert ssm.written == []


def test_an_empty_table_without_a_snapshot_does_not_keep_the_tool_closed(duck):
    duck.execute('DELETE FROM rl_serve."srv_gate_summary$snapshots"')
    record = json.loads(finish(FakeSSM(), FakeAthena(duck)))
    assert record["snapshots"] == {table: str(newest) for table, newest in NEWEST.items()} | {"srv_gate_summary": "none"}
    assert switch._release_id(json.dumps(record)) == RELEASE


def test_a_missing_table_writes_nothing(duck):
    duck.execute('DROP TABLE rl_serve."srv_gate_summary$snapshots"')
    ssm = FakeSSM()
    with pytest.raises(Exception, match="srv_gate_summary"):
        finish(ssm, FakeAthena(duck))
    assert ssm.written == []


def test_a_result_with_other_columns_writes_nothing(duck):
    ssm, athena = FakeSSM(), FakeAthena(duck)
    athena.get_query_results = lambda **_: {"ResultSet": {"Rows": []}}
    with pytest.raises(serve_release.ReleaseError, match="gave the columns None"):
        finish(ssm, athena)
    assert ssm.written == []


@pytest.mark.parametrize("outcome", ["FAILED", "SCAN_LIMIT"])
def test_a_failed_or_cancelled_query_writes_nothing(duck, outcome):
    ssm = FakeSSM()
    with pytest.raises(serve_release.ReleaseError, match="ended as (FAILED|CANCELLED): "):
        finish(ssm, FakeAthena(duck, outcome=outcome))
    assert ssm.written == []


def test_a_query_without_an_end_is_stopped_after_a_minute_and_writes_nothing(duck):
    ssm, athena, clock = FakeSSM(), FakeAthena(duck, outcome="NEVER"), Clock()
    started = clock.now
    with pytest.raises(serve_release.ReleaseError, match="was stopped after 60 seconds"):
        finish(ssm, athena, clock=clock)
    assert len(athena.stopped) == 1 and clock.now - started == 60
    assert ssm.written == []


@pytest.mark.parametrize("release_id", ["", " r1", "r1\n", "-r1", "a b", "r" * 65, 'r1"'])
def test_a_bad_release_id_stops_before_the_query(duck, release_id):
    ssm, athena = FakeSSM(), FakeAthena(duck)
    with pytest.raises(serve_release.ReleaseError, match="does not match"):
        finish(ssm, athena, release_id)
    assert athena.started == [] and ssm.written == []


# --- main ---


@pytest.fixture
def aws(duck, monkeypatch):
    """The two clients that main() gets from a fake boto3."""
    clients = {"ssm": FakeSSM(), "athena": FakeAthena(duck, running=0)}

    def client(service, region_name):
        assert region_name == "eu-north-1"
        return clients[service]

    fake = types.ModuleType("boto3")
    fake.client = client
    monkeypatch.setitem(sys.modules, "boto3", fake)
    return clients


def test_main_runs_both_commands(aws, capsys, monkeypatch):
    written_before_the_wait = []
    monkeypatch.setattr(serve_release.time, "sleep", lambda seconds: written_before_the_wait.append((seconds, len(aws["ssm"].written))))
    assert serve_release.main(["begin"]) == 0
    assert written_before_the_wait == [(70.0, 1)]  # first closed, then the wait for calls that still see the old release
    capsys.readouterr()
    assert serve_release.main(["finish", "--release-id", RELEASE]) == 0
    assert [switch._release_id(value) for value in aws["ssm"].written] == [None, RELEASE]
    assert aws["ssm"].written[1] in capsys.readouterr().out


def test_main_masks_the_reason_of_a_failed_query(aws, capsys):
    aws["athena"].outcome = "FAILED"
    assert serve_release.main(["finish", "--release-id", RELEASE]) == 1
    printed = capsys.readouterr()
    assert "GENERIC_INTERNAL_ERROR in account <account>" in printed.err
    assert ACCOUNT not in printed.out + printed.err
    assert aws["ssm"].written == []


@pytest.mark.parametrize("command", [["begin"], ["finish", "--release-id", RELEASE]])
def test_main_masks_an_aws_error(aws, capsys, command):
    aws["ssm"].fail = True
    assert serve_release.main(command) == 1
    printed = capsys.readouterr()
    assert "FAILED: ClientError: " in printed.err and "<account>" in printed.err
    assert ACCOUNT not in printed.out + printed.err


def test_main_needs_a_release_id_for_finish(aws):
    with pytest.raises(SystemExit):
        serve_release.main(["finish"])
    assert aws["ssm"].written == []
