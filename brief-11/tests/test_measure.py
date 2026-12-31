"""tools/measure.py without AWS: what is asked, what is counted, and what is never written."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import types
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from tools import measure
from tools.measure import MARTS, MeasureError, mart_sql
from tools.probe_safety import Masker, UnsafeEvidence

ACCOUNT = "111122223333"
ROOT = Path(__file__).resolve().parents[1]
NOW = datetime.now(timezone.utc).replace(microsecond=0)
START = NOW - timedelta(hours=2)
SPAN = ["--since", START.isoformat(), "--until", (NOW - timedelta(hours=1)).isoformat()]
LIMIT_REASON = "Query cancelled! : Bytes scanned limit was exceeded"


def query_id(number: int) -> str:
    return f"{number:08x}-0000-4000-8000-00000000000a"


def execution(number: int, state="SUCCEEDED", after=0, seconds=10, size: int | None = 0, kind="DML", engine=2000) -> dict:
    submitted = START + timedelta(seconds=after)
    statistics = {} if size is None else {"DataScannedInBytes": size, "EngineExecutionTimeInMillis": engine}
    return {"QueryExecutionId": query_id(number), "StatementType": kind, "Statistics": statistics,
            "Status": {"State": state, "SubmissionDateTime": submitted, "CompletionDateTime": submitted + timedelta(seconds=seconds)}}


class FakeAthena:
    def __init__(self):
        self.calls, self.log = [], []
        self.group = {"State": "ENABLED", "Configuration": {"EnforceWorkGroupConfiguration": True, "BytesScannedCutoffPerQuery": 100_000_000}}
        self.id, self.polls, self.state, self.reason, self.scanned = query_id(1), 2, "SUCCEEDED", None, 1234
        self.pages, self.history, self.left_out = [], {}, 0
        self.results: list[dict] = []
        self.interrupt = False

    def get_work_group(self, WorkGroup):
        self.calls.append(("group", WorkGroup))
        return {"WorkGroup": self.group}

    def start_query_execution(self, **request):
        self.calls.append(("start", request))
        return {"QueryExecutionId": self.id}

    def stop_query_execution(self, QueryExecutionId):
        self.calls.append(("stop", QueryExecutionId))
        self.polls, self.state, self.reason = 0, "CANCELLED", "Query was cancelled by the user"

    def get_query_execution(self, QueryExecutionId):
        if self.interrupt:
            raise KeyboardInterrupt
        self.polls -= 1
        status = {"State": "RUNNING" if self.polls >= 0 else self.state}
        if self.reason:
            status["StateChangeReason"] = self.reason
        return {"QueryExecution": {"Status": status, "StatementType": "DML",
                                   "Statistics": {} if self.scanned is None else {"DataScannedInBytes": self.scanned}}}

    def get_paginator(self, name):
        assert name == "get_query_results"
        return types.SimpleNamespace(paginate=lambda QueryExecutionId: self.results)

    def list_query_executions(self, WorkGroup, MaxResults, NextToken="0"):
        self.calls.append(("list", WorkGroup))
        number = int(NextToken)
        page = {"QueryExecutionIds": self.pages[number]} if self.pages else {}
        return page | ({"NextToken": str(number + 1)} if number + 1 < len(self.pages) else {})

    def batch_get_query_execution(self, QueryExecutionIds):
        assert 1 <= len(QueryExecutionIds) <= 50
        if self.left_out and len(QueryExecutionIds) > 1:
            self.left_out -= 1
            QueryExecutionIds = QueryExecutionIds[:-1]
        return {"QueryExecutions": [self.history[item] for item in QueryExecutionIds if item in self.history]}

    def fill(self, *pages: list[dict]) -> None:
        self.pages = [[item["QueryExecutionId"] for item in page] for page in pages]
        self.history = {item["QueryExecutionId"]: item for page in pages for item in page}


TYPES = {"synthetic": "boolean", "fresh_node": "boolean", "cost_usd": "decimal", "suite": "varchar", "run_label": "varchar",
         "config_hash": "varchar", "config": "varchar", "task_split": "varchar", "source": "varchar", "drill": "varchar", "recovery_from": "varchar"}


def kind(name: str) -> str:
    return TYPES.get(name) or ("double" if re.search("per_|median|share", name) and name != "trials_per_task" else "bigint")


def row(mart: str, **values) -> dict:
    default = {"varchar": "x", "boolean": "false", "decimal": "0.000463905000000000", "double": "4.63905E-4", "bigint": "3"}
    return {name: values.get(name, default[kind(name)]) for name in MARTS[mart][0]}


def answer(mart: str, rows: list[dict]) -> list[dict]:
    names = MARTS[mart][0]
    info = {"ResultSetMetadata": {"ColumnInfo": [{"Name": name, "Type": kind(name)} for name in names]}}
    data = [{"Data": [{} if cell is None else {"VarCharValue": cell} for cell in line]} for line in [names, *[r.values() for r in rows]]]
    return [{"ResultSet": {**info, "Rows": data[:2]}}, {"ResultSet": {**info, "Rows": data[2:]}}]


@pytest.fixture
def athena(tmp_path, monkeypatch):
    """main() with a fake session. `arn` and `reply` can be changed by a test."""
    fake = FakeAthena()
    fake.arn, fake.reply = f"arn:aws:iam::{ACCOUNT}:user/owner", "yes"

    class Session:
        def __init__(self, profile_name, region_name):
            assert (profile_name, region_name) == ("p", "eu-north-1")

        def client(self, name):
            if name == "sts":
                return types.SimpleNamespace(get_caller_identity=lambda: {"Account": ACCOUNT, "Arn": fake.arn})
            assert name == "athena"
            return fake

    monkeypatch.setitem(sys.modules, "boto3", types.SimpleNamespace(Session=Session))
    monkeypatch.setattr("builtins.input", lambda _: fake.reply)
    monkeypatch.setattr(measure.time, "sleep", lambda _: None)
    monkeypatch.setattr(measure, "RESULTS", tmp_path / "lake")
    monkeypatch.setattr(measure, "code_version", lambda: {"commit": "a" * 40, "uncommitted_changes": False})
    # the functions took the real sleep as a default
    for name in ("run_query", "measure_mart", "describe", "history", "measure_build", "measure_limit"):
        function = getattr(measure, name)
        monkeypatch.setattr(function, "__defaults__", (lambda _: None,))
    return fake


def run(*argv: str) -> int:
    return measure.main([argv[0], "--profile", "p", *argv[1:]])


def result(name: str) -> dict:
    return json.loads((measure.RESULTS / f"{name}.json").read_text(encoding="utf-8"))


def files() -> list[str]:
    return sorted(path.name for path in measure.RESULTS.glob("*")) if measure.RESULTS.exists() else []


# --- mart ---------------------------------------------------------------------------------------------------------


def test_a_mart_keeps_every_value_as_text_and_counts_both_kinds(athena):
    rows = [row("mart_gate_summary", cost_per_1000_alerts_usd="0.001543209375"),
            row("mart_gate_summary", synthetic="true", cost_per_correct_task_usd=None), row("mart_gate_summary", synthetic="true")]
    athena.results = answer("mart_gate_summary", rows)
    assert run("mart", "--mart", "mart_gate_summary") == 0
    record = result("mart_gate_summary")
    assert record["rows"] == rows
    assert (record["count"], record["count_real"], record["count_synthetic"], record["bytes_scanned"]) == (3, 1, 2, 1234)
    assert (record["schema_version"], record["tool"], record["kind"], record["commit"]) == (1, "measure", "mart", "a" * 40)
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", record["measured_at"])
    assert record["columns"][5] == {"name": "synthetic", "type": "boolean"}
    assert record["usd"] == round(10 * 1024**2 / 1024**4 * 5, 8)
    assert athena.calls == [("start", {"QueryString": mart_sql("mart_gate_summary"), "WorkGroup": "rl-data-etl"})]


@pytest.mark.parametrize("change, message", [
    ({"suite": f"rl-data-lake-{ACCOUNT}-eu-north-1"}, "a value of suite looks private"),
    ({"run_label": "s3://bucket/key"}, "a value of run_label looks private"),
    ({"cost_usd": f"0.{ACCOUNT}"}, "still matches: account"),
    ({"trials": "444455556666"}, "a value of trials looks private"),
    ({"trials": "many"}, "ValueError"),
])
def test_a_private_or_broken_value_writes_nothing(athena, capsys, change, message):
    athena.results = answer("mart_gate_summary", [row("mart_gate_summary", **change)])
    assert run("mart", "--mart", "mart_gate_summary") == 2
    out = capsys.readouterr()
    assert message in out.err and ACCOUNT not in out.out + out.err and files() == []


def test_no_rows_other_columns_and_a_failed_query_are_no_result(athena, capsys):
    athena.results = answer("mart_drill_slo", [])
    assert run("mart", "--mart", "mart_drill_slo") == 2 and "is empty" in capsys.readouterr().err
    athena.results = answer("mart_gate_summary", [row("mart_gate_summary")])
    assert run("mart", "--mart", "mart_drill_slo") == 2 and "other columns" in capsys.readouterr().err
    athena.state, athena.reason = "FAILED", f"no access to s3://rl-data-lake-{ACCOUNT}-eu-north-1/x"
    assert run("mart", "--mart", "mart_drill_slo") == 2
    err = capsys.readouterr().err
    assert "FAILED" in err and "<s3 path>" in err and ACCOUNT not in err and files() == []


def test_an_earlier_result_is_kept(athena):
    athena.results = answer("mart_drill_slo", [row("mart_drill_slo")])
    assert run("mart", "--mart", "mart_drill_slo") == 0
    path = measure.RESULTS / "mart_drill_slo.json"
    old = path.read_text(encoding="utf-8").replace(result("mart_drill_slo")["measured_at"], "2026-12-01T08:00:00Z")
    path.write_text(old, encoding="utf-8")
    assert run("mart", "--mart", "mart_drill_slo") == 0
    assert files() == ["mart_drill_slo-20261201T080000Z.json", "mart_drill_slo.json"]
    assert (measure.RESULTS / files()[0]).read_text(encoding="utf-8") == old


def test_the_queries_fit_the_marts(tmp_path):
    """dbt builds both marts on DuckDB; every column is asked for, and the order leaves no two rows equal."""
    pytest.importorskip("dbt.adapters.duckdb")
    duckdb = pytest.importorskip("duckdb")
    env = {name: value for name, value in os.environ.items() if not name.startswith(("AWS_", "RL_", "DBT_"))}
    env.update(DBT_PROFILES_DIR=".", DBT_TARGET_PATH=str(tmp_path / "target"), DBT_LOG_PATH=str(tmp_path / "logs"),
               DBT_SEND_ANONYMOUS_USAGE_STATS="false", RL_DUCKDB_PATH=str(tmp_path / "test.duckdb"))
    # stg_events_external false: the database starts empty, so dbt has to build stg_events from the fixtures itself.
    done = subprocess.run([str(Path(sys.executable).with_name("dbt")), "run", "--target", "duckdb", "--select", *(f"+{mart}" for mart in MARTS),
                           "--vars", "{stg_events_external: false}"],
                          cwd=ROOT / "dbt", env=env, capture_output=True, text=True, encoding="utf-8")
    assert done.returncode == 0, done.stdout[-3000:]
    with duckdb.connect(str(tmp_path / "test.duckdb"), read_only=True) as connection:
        for mart, (columns, order) in MARTS.items():
            assert [line[0] for line in connection.execute(f"describe rl_mart.{mart}").fetchall()] == list(columns)
            rows = connection.execute(mart_sql(mart)).fetchall()
            keys = [tuple(line[columns.index(name)] for name in order) for line in rows]
            assert rows and len(set(keys)) == len(keys)


# --- build --------------------------------------------------------------------------------------------------------


def test_a_build_counts_every_page_and_every_state(athena):
    mb = 1024**2
    outside = [execution(90, after=-1, size=mb), execution(91, after=3600, size=mb)]
    # not in the order of time, and a page without a query of the window or without any query comes in between
    athena.fill([execution(1, after=5, size=30 * mb), outside[0]], [outside[1]], [],
                [execution(2, "FAILED", after=0, size=5 * mb), execution(3, "CANCELLED", after=20, seconds=40, size=20 * mb + 1),
                 execution(4, kind="DDL", after=1, size=0)])
    athena.left_out = 2
    assert run("build", *SPAN, "--volume", "1x") == 0
    record = result("build-1x")
    assert record["queries"] == 4 and record["states"] == {"SUCCEEDED": 2, "FAILED": 1, "CANCELLED": 1}
    assert record["statement_types"] == {"DDL": 1, "DML": 3}
    assert record["bytes_scanned"] == 55 * mb + 1 and record["engine_seconds"] == 8.0 and record["wall_seconds"] == 60.0
    assert record["billed_mb"] == 30 + 21  # the cancelled query is billed, the failed one and DDL are not
    assert record["usd"] == round(51 * mb / 1024**4 * 5, 8)
    assert record["volume"] == "1x" and record["queries_without_bytes"] == 0
    assert athena.calls == [("list", "rl-data-etl")] * 4 + [("group", "rl-data-etl")]  # no query was started


def test_a_build_names_its_largest_scan_next_to_the_limit(athena):
    athena.group["Configuration"]["BytesScannedCutoffPerQuery"] = 1_000_000_000
    queries = [execution(1, size=700), execution(2, "CANCELLED", size=1_000_000_001), execution(3, size=None), execution(4, "FAILED", size=900)]
    for query in queries:
        query["Query"] = "merge into secret_table"
    # a query outside the window is not the largest of the build
    athena.fill(queries[:2], [*queries[2:], execution(5, after=-1, size=5_000_000_000)])
    assert run("build", *SPAN, "--volume", "100x") == 0
    record = result("build-100x")
    assert record["largest_scan"] == {"bytes": 1_000_000_001, "state": "CANCELLED", "statement_type": "DML"}
    assert record["scan_limit_bytes"] == 1_000_000_000 and "secret_table" not in json.dumps(record)


def test_an_unknown_largest_scan_and_no_limit_are_null(athena):
    athena.group["Configuration"].pop("BytesScannedCutoffPerQuery")
    athena.fill([execution(1, size=None)])
    assert run("build", *SPAN, "--volume", "1x") == 0
    assert result("build-1x")["largest_scan"] is None and result("build-1x")["scan_limit_bytes"] is None


def test_missing_statistics_are_said(athena):
    athena.fill([execution(1, size=10), execution(2, "CANCELLED", size=None)])
    athena.history[query_id(2)]["Status"].pop("CompletionDateTime")
    assert run("build", *SPAN, "--volume", "100x") == 0
    record = result("build-100x")
    assert (record["queries_without_bytes"], record["queries_without_engine_time"], record["wall_seconds"]) == (1, 1, None)


@pytest.mark.parametrize("pages, message", [
    ([], "nothing to measure"), ([[execution(1, after=-5)]], "nothing to measure"),
    ([[execution(1), execution(2, "RUNNING")]], "still runs"),
])
def test_a_window_without_a_finished_build_writes_nothing(athena, capsys, pages, message):
    athena.fill(*pages)
    assert run("build", *SPAN, "--volume", "1x") == 2
    assert message in capsys.readouterr().err and files() == []


def test_a_query_that_athena_does_not_describe_stops_the_measurement(athena, capsys):
    athena.fill([execution(1), execution(2)])
    del athena.history[query_id(2)]
    assert run("build", *SPAN, "--volume", "1x") == 2
    assert "did not describe 1 " in capsys.readouterr().err and files() == []


@pytest.mark.parametrize("since, until", [(1, 2), (2, 2), (1, -1), (46 * 24, 1)])
def test_a_wrong_window_is_refused(since, until):
    with pytest.raises(MeasureError):
        measure.measure_build(None, NOW - timedelta(hours=since), NOW - timedelta(hours=until), "1x", NOW)


# --- limit --------------------------------------------------------------------------------------------------------


def test_the_limit_cancels_the_query(athena):
    athena.state, athena.reason, athena.scanned = "CANCELLED", LIMIT_REASON, 104_857_600
    athena.id = "0000000a-0000-4000-8000-444455556666"  # an ID may end in twelve digits
    assert run("limit") == 0
    record = result("scan-limit")
    assert (record["query_id"], record["state"], record["reason"]) == (athena.id, "CANCELLED", LIMIT_REASON)
    assert (record["cancelled_by_limit"], record["bytes_scanned"], record["scan_limit_bytes"]) == (True, 104_857_600, 100_000_000)
    assert record["usd"] == round(100 * 1024**2 / 1024**4 * 5, 8)
    assert athena.calls == [("group", "rl-data-ci"), ("start", {"QueryString": measure.LIMIT_SQL, "WorkGroup": "rl-data-ci"})]


@pytest.mark.parametrize("state, reason, outcome", [
    ("SUCCEEDED", None, "not cancelled"),
    ("FAILED", f"HIVE_CURSOR_ERROR: s3://rl-data-raw-{ACCOUNT}-eu-north-1/incoming/x", "failed"),
    ("CANCELLED", "Query was cancelled by the user", "cancelled for another reason"),
    ("CANCELLED", None, "cancelled for another reason"),
])
def test_any_other_end_is_recorded_and_is_no_success(athena, state, reason, outcome):
    athena.state, athena.reason = state, reason
    assert run("limit") == 1
    record = result("scan-limit")
    assert (record["state"], record["outcome"], record["cancelled_by_limit"]) == (state, outcome, False)
    assert ACCOUNT not in json.dumps(record) and "s3://" not in json.dumps(record)


def test_unknown_bytes_stay_unknown(athena):
    athena.state, athena.reason, athena.scanned = "CANCELLED", LIMIT_REASON, None
    assert run("limit") == 0
    assert result("scan-limit")["bytes_scanned"] is None and result("scan-limit")["usd"] is None


@pytest.mark.parametrize("change", [
    {"EnforceWorkGroupConfiguration": False}, {"EnforceWorkGroupConfiguration": None}, {"BytesScannedCutoffPerQuery": None},
    {"BytesScannedCutoffPerQuery": 1_000_000_000}, {"BytesScannedCutoffPerQuery": 10_000_000},
])
def test_without_the_expected_limit_no_query_starts(athena, change):
    athena.group["Configuration"].update(change)
    assert run("limit") == 2
    assert athena.calls == [("group", "rl-data-ci")] and files() == []


def test_a_disabled_workgroup_or_one_without_settings_starts_nothing(athena):
    athena.group["State"] = "DISABLED"
    assert run("limit") == 2
    athena.group = {"State": "ENABLED"}
    assert run("limit") == 2
    assert athena.calls == [("group", "rl-data-ci")] * 2 and files() == []


def test_a_query_that_does_not_end_is_stopped_and_is_no_success(athena):
    athena.polls = 10**6
    assert run("limit") == 1
    assert ("stop", athena.id) in athena.calls and result("scan-limit")["outcome"].startswith("stopped by this tool")


def test_an_interrupt_stops_the_query(athena):
    athena.interrupt = True
    assert run("limit") == 2
    assert athena.calls[-1] == ("stop", athena.id) and files() == []


def test_the_limit_and_the_projection_are_the_ones_of_the_lake_stack():
    lake = ROOT / "infra" / "11-lake"
    assert re.search(rf'"{measure.CI}"\s*= {{[^}}]*scan_limit = {measure.CI_SCAN_LIMIT},', (lake / "athena.tf").read_text(encoding="utf-8"))
    table = (lake / "glue.tf").read_text(encoding="utf-8")
    assert sorted(re.findall(r'"projection\.\w+\.type"\s*= "(\w+)"', table)) == ["date", "enum"]  # `injected` would refuse the query
    partitions = re.findall(r'partition_keys {\s*name = "(\w+)"', table)
    assert sorted(partitions) == ["dt", "source"]
    assert not re.search(rf"(?i)\b(where|limit|{'|'.join(partitions)})\b", measure.LIMIT_SQL)
    assert '["payload", "string"]' in table and "payload" in measure.LIMIT_SQL


# --- everything ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("command", [["mart", "--mart", "mart_drill_slo"], ["build", *SPAN, "--volume", "1x"], ["limit"]])
@pytest.mark.parametrize("arn", ["iam::111122223333:user/claude-ro", "sts::111122223333:assumed-role/claude-ro/session"])
def test_claude_is_refused(athena, capsys, command, arn):
    athena.arn = f"arn:aws:{arn}"
    assert run(*command) == 2
    out = capsys.readouterr()
    assert "must not run this" in out.err and ACCOUNT not in out.out + out.err and not athena.calls


@pytest.mark.parametrize("command", [["mart", "--mart", "mart_drill_slo"], ["limit"]])
def test_only_yes_starts_a_query(athena, command):
    athena.reply = "y"
    assert run(*command) == 2 and not athena.calls


@pytest.mark.parametrize("argv", [
    [], ["mart", "--mart", "mart_drill_slo"], ["limit"], ["limit", "--profile", ""], ["limit", "--prof", "p"],
    ["mart", "--profile", "p", "--mart", "mart_ingest_lag"], ["build", "--profile", "p", *SPAN], ["build", "--profile", "p", *SPAN, "--volume", "10x"],
    ["build", "--profile", "p", "--since", "2026-12-23T10:00:00", "--until", "2026-12-23T11:00:00Z", "--volume", "1x"],
    ["build", "--profile", "p", "--since", "today", "--until", "2026-12-23T11:00:00Z", "--volume", "1x"],
])
def test_the_command_line_refuses(argv, capsys):
    with pytest.raises(SystemExit) as stopped:
        measure.parse(argv)
    assert stopped.value.code == 2


def test_only_checked_forms_skip_the_scan():
    with pytest.raises(UnsafeEvidence):
        measure.checked({"a": "444455556666"}, ACCOUNT, ["444455556666"])
    with pytest.raises(UnsafeEvidence):
        measure.checked({"a": f"0000000a-0000-4000-8000-{ACCOUNT}"}, ACCOUNT, [f"0000000a-0000-4000-8000-{ACCOUNT}"])
    assert Decimal(json.loads(measure.checked({"a": "0.001543209375"}, ACCOUNT, ["0.001543209375"]))["a"]) == Decimal("0.001543209375")


def test_git_inside_the_repository_is_refused(monkeypatch):
    monkeypatch.setattr(measure.shutil, "which", lambda name: str(measure.ROOT / "git.exe"))
    with pytest.raises(MeasureError, match="inside the repository"):
        measure.git_path()
    monkeypatch.setattr(measure.shutil, "which", lambda name: None)
    with pytest.raises(MeasureError, match="not on PATH"):
        measure.git_path()


def test_the_commit_and_changes_come_from_git():
    def git(command, **_):
        return types.SimpleNamespace(returncode=0, stderr="", stdout="b" * 40 + "\n" if command[2] == "rev-parse" else " M tools/measure.py\n")

    assert measure.code_version(git) == {"commit": "b" * 40, "uncommitted_changes": True}
    with pytest.raises(MeasureError):
        measure.code_version(lambda command, **_: types.SimpleNamespace(returncode=128, stderr="no repository", stdout=""))


def test_the_masker_leaves_the_reason_of_the_limit_readable():
    assert measure.LIMIT_REASON.search(Masker(ACCOUNT).text(LIMIT_REASON))
