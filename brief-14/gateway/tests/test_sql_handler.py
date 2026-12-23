"""The function of run_sql with fake AWS clients: the switch, the guard, the budget, EXPLAIN and the query, in that
order, and what each one answers when it stops a call."""

from __future__ import annotations

import json
from pathlib import Path

import duckdb
import pytest
import yaml

from gateway.functions.metric import budget, switch
from gateway.functions.sql import guard, handler, tool_schema
from gateway.tests.fakes import ACCOUNT, ClientError, FakeAthena, World, context

SESSION = "session-0001"
SQL = "SELECT drill, COUNT(*) AS runs, AVG(detection_seconds) AS s FROM srv_drill_runs GROUP BY drill ORDER BY drill"
REFUSALS = yaml.safe_load(Path(__file__).with_name("test_sql_refusals.yaml").read_text(encoding="utf-8"))["rows"]


class SqlAthena(FakeAthena):
    """FakeAthena for free SQL: an EXPLAIN scans nothing and has an outcome of its own, a statement DuckDB cannot
    bind fails as Athena would report it, and a result describes its columns."""

    def __init__(self, duck, explain: str = "SUCCEEDED", reason: str = "", **options):
        super().__init__(duck, **options)
        self.query_outcome, self.query_scanned = self.outcome, self.scanned
        self.explain, self.reason, self.fail_query, self.results_read = explain, reason, None, 0

    def start_query_execution(self, **arguments):
        dry_run = arguments["QueryString"].startswith("EXPLAIN ")
        self.outcome = self.explain if dry_run else self.query_outcome
        self.scanned = 0 if dry_run else self.query_scanned
        if not dry_run and self.fail_query:
            raise ClientError(self.fail_query)
        try:
            return super().start_query_execution(**arguments)
        except duckdb.Error:
            self.outcome, self.reason = "FAILED", f"TYPE_MISMATCH: line 1:8: in account {ACCOUNT}"
            return {"QueryExecutionId": f"00000000-0000-4000-8000-{len(self.started):012d}"}

    def get_query_execution(self, QueryExecutionId):  # noqa: N803
        response = super().get_query_execution(QueryExecutionId)
        if response["QueryExecution"]["Status"]["State"] == "FAILED" and self.reason:
            response["QueryExecution"]["Status"]["StateChangeReason"] = self.reason
        return response

    def get_query_results(self, QueryExecutionId, MaxResults):  # noqa: N803
        self.results_read += 1
        response = super().get_query_results(QueryExecutionId, MaxResults)
        kinds = [str(column[1]).lower().replace("hugeint", "bigint") for column in self.duck.description]
        response["ResultSet"]["ResultSetMetadata"] = {"ColumnInfo": [{"Name": name, "Type": kind} for name, kind in zip(self._names, kinds, strict=True)]}
        return response

    @property
    def texts(self) -> list[str]:
        return [arguments["QueryString"] for arguments in self.started]


class SqlWorld(World):
    def __init__(self, model, duck, **athena):
        super().__init__(model, duck)
        self.athena = SqlAthena(duck, **athena)

    def run(self, sql: object = SQL, **changes) -> dict:
        return handler.serve({"sql": sql, "session_id": SESSION, **changes}, context("run_sql", "sql"), self.deps)


@pytest.fixture
def world(model, duck):
    return SqlWorld(model, duck)


def test_a_statement_is_planned_then_run_and_answers_like_query_metric(world, model, duck):
    body = world.run()
    checked = guard.check(model, SQL)
    assert world.athena.texts == ["EXPLAIN " + checked.sql, checked.sql], "the generated SQL, never the caller's"
    assert body["rows"] == [list(row) for row in duck.execute(checked.sql).fetchall()] and body["row_count"] == 5
    assert body["columns"] == [{"name": "drill", "type": "string"}, {"name": "runs", "type": "integer"}, {"name": "s", "type": "double"}]
    assert body["sql"] == checked.sql and body["parameters"] == [] and body["limit_reached"] is False
    assert body["evidence_id"] == "ev:athena:00000000-0000-4000-8000-000000000002", "the query, not its EXPLAIN"
    assert world.athena.results_read == 1, "the plan is not read"
    request = {"metric": "drill_runs", "dimensions": [], "start": "2026-12-14", "end": "2026-12-20", "limit": 50, "session_id": SESSION}
    metric_world = World(model, duck)
    assert set(body) == set(metric_world.call("query_metric", request)), "one shape for both tools"
    json.dumps(body, allow_nan=False)


def test_both_executions_use_the_workgroup_and_name_no_output_location(world):
    world.run()
    for started in world.athena.started:
        assert started["WorkGroup"] == "rl-data-agent" and started["QueryExecutionContext"] == {"Database": "rl_serve"}
        assert set(started) == {"QueryString", "WorkGroup", "QueryExecutionContext"}


def test_dates_booleans_and_nulls_are_typed(world):
    body = world.run("SELECT run_date, detection_within_limit, detection_seconds FROM srv_drill_runs WHERE drill = 'restore-db' LIMIT 1")
    assert [column["type"] for column in body["columns"]] == ["date", "boolean", "double"]
    assert len(body["rows"][0][0]) == 10 and body["rows"][0][1:] == [None, None] and body["limit_reached"] is True


def test_a_value_json_does_not_have_goes_as_text():
    assert [handler._json_value(value) for value in (float("nan"), float("inf"), 1.5, None, "x")] == ["nan", "inf", 1.5, None, "x"]


# --- 1. the switch, and who asked -------------------------------------------------------------------


@pytest.mark.parametrize("value", ["false", "True", None])
def test_the_switch_is_first(world, value):
    world.ssm.values[switch.ENABLED_PARAMETER] = value
    assert world.run("DROP TABLE x", session_id="?") == {"error": "agent disabled", "retryable": False}
    assert not world.athena.started and not world.dynamo.items


@pytest.mark.parametrize("target, tool", [("metric", "query_metric"), ("metric", "run_sql"), ("sql", "query_metric"), ("sql", "")])
def test_only_its_own_tool_is_served(world, target, tool):
    body = handler.serve({"sql": SQL, "session_id": SESSION}, context(tool, target), world.deps)
    assert body == {"error": "unknown_tool", "retryable": False} and not world.athena.started


@pytest.mark.parametrize("event, code", [
    ("SELECT 1", "bad_input"), ({"sql": SQL}, "bad_session"), ({"sql": SQL, "session_id": "a b"}, "bad_session"),
    ({"session_id": SESSION}, "missing_argument"), ({"sql": 7, "session_id": SESSION}, "bad_input"),
    ({"sql": SQL, "session_id": SESSION, "limit": 5000}, "unknown_argument"),
])
def test_malformed_arguments_are_refused(world, event, code):
    body = handler.serve(event, context("run_sql", "sql"), world.deps)
    assert body["error"] == code and handler.is_error(body) and not world.dynamo.items


# --- 2. the guard -----------------------------------------------------------------------------------


@pytest.mark.parametrize("row", REFUSALS, ids=[f"{number:02d}-{row['code']}" for number, row in enumerate(REFUSALS, start=1)])
def test_a_refused_statement_costs_no_query_and_no_budget_and_is_not_logged(world, row, capsys):
    body = world.run(row["sql"])
    assert handler.is_error(body) and body["error"] == row["code"] and body["retryable"] is False
    assert not world.athena.started and not world.dynamo.items
    log = json.loads(capsys.readouterr().out)
    assert log == {"target": "sql", "tool": "run_sql", "session_id": SESSION, "outcome": row["code"]}


def test_without_a_release_no_query_runs(world):
    world.ssm.values[switch.RELEASE_PARAMETER] = None
    assert world.run() == {"error": "release_unknown", "retryable": True} and not world.dynamo.items


# --- 3. the budget ----------------------------------------------------------------------------------


def test_one_call_is_one_query_of_the_budget(world):
    world.run()
    assert len(world.athena.started) == 2
    assert world.session(SESSION)["query_count"] == 1 and world.session(SESSION)["scanned_bytes"] == 3_000_000


def test_the_twenty_first_call_is_refused_before_its_explain(world):
    for _ in range(budget.SESSION_MAX_QUERIES):
        assert "rows" in world.run()
    assert world.run() == {"error": "budget_exhausted", "retryable": False, "limit": "queries"}
    assert len(world.athena.started) == 2 * budget.SESSION_MAX_QUERIES


def test_the_two_tools_share_one_budget(world):
    for _ in range(budget.SESSION_MAX_QUERIES):
        world.deps.budget.reserve(SESSION) and world.deps.budget.settle(budget.Reservation(f"session#{SESSION}", "day#2026-12-23", budget.RESERVE_BYTES), 0)
    assert world.run()["error"] == "budget_exhausted"


# --- 4. EXPLAIN -------------------------------------------------------------------------------------


def test_a_statement_athena_cannot_plan_is_not_run_but_counted(world):
    body = world.run("SELECT detection_seconds + drill AS x FROM srv_drill_runs")
    assert body == {"error": "explain_failed", "retryable": False, "reason": "TYPE_MISMATCH"}
    assert len(world.athena.started) == 1
    assert world.session(SESSION)["query_count"] == 1 and world.session(SESSION)["scanned_bytes"] == 0


@pytest.mark.parametrize("reason", [f"GENERIC_INTERNAL_ERROR: account {ACCOUNT}", f"arn:aws:athena:eu-north-1:{ACCOUNT}: no", "", "SOMETHING_NEW: x"])
def test_an_unknown_reason_is_not_passed_on(model, duck, reason, capsys):
    world = SqlWorld(model, duck, explain="FAILED", reason=reason)
    assert world.run() == {"error": "explain_failed", "retryable": False}
    assert ACCOUNT not in capsys.readouterr().out


def test_an_explain_athena_does_not_start_gives_its_reservation_back(world):
    world.athena.fail = "InvalidRequestException"
    assert world.run() == {"error": "explain_failed", "retryable": False}
    assert world.session(SESSION)["query_count"] == 1 and world.session(SESSION)["scanned_bytes"] == 0


def test_an_explain_that_does_not_end_is_stopped_and_stays_charged(model, duck):
    world = SqlWorld(model, duck, explain="NEVER")
    assert world.run() == {"error": "timeout", "retryable": True}
    assert len(world.athena.started) == len(world.athena.stopped) == 1
    assert world.session(SESSION)["scanned_bytes"] == budget.RESERVE_BYTES


# --- 5. the query -----------------------------------------------------------------------------------


@pytest.mark.parametrize("outcome, error, retryable, scanned", [
    ("SCAN_LIMIT", "scan_limit_exceeded", False, 3_000_000), ("FAILED", "query_failed", False, 3_000_000), ("NEVER", "timeout", True, budget.RESERVE_BYTES),
])
def test_a_query_that_fails_after_a_good_plan(model, duck, outcome, error, retryable, scanned):
    world = SqlWorld(model, duck, outcome=outcome)
    assert world.run() == {"error": error, "retryable": retryable}
    assert len(world.athena.started) == 2 and world.session(SESSION)["scanned_bytes"] == scanned


@pytest.mark.parametrize("place", ["dynamodb", "explain", "query"])
def test_an_aws_error_is_unavailable_and_its_text_stays_inside(world, place, capsys):
    if place == "dynamodb":
        world.dynamo.fail = "ThrottlingException"
    elif place == "explain":
        world.athena.fail = "ThrottlingException"
    else:
        world.athena.fail_query = "ThrottlingException"
    body = world.run()
    assert body == {"error": "unavailable", "retryable": True}
    assert ACCOUNT not in capsys.readouterr().out


# --- the tool schema --------------------------------------------------------------------------------


def test_the_schema_file_is_the_generated_one(model):
    assert tool_schema.PATH.read_text(encoding="utf-8").replace("\r\n", "\n") == tool_schema.render(model)


def test_the_schema_names_every_table_and_column_and_stays_out_of_the_agents_file(model):
    (tool,) = tool_schema.document(model)["tools"]
    for dataset in model.datasets.values():
        assert dataset.table in tool["description"] and all(column in tool["description"] for column in dataset.columns)
    assert tool["inputSchema"]["required"] == ["sql", "session_id"]
    assert "run_sql" not in (Path(__file__).resolve().parents[1] / "tools.schema.json").read_text(encoding="utf-8")
