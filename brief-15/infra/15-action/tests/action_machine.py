"""Run action.asl.json without AWS: its own SQL on DuckDB, Brief 12's machine as a status that a test sets.

A small interpreter, for the states and functions that this one definition uses; anything else raises. From Brief 12 come
only the migration runner and its first migration, so the table and the view are the real ones. Two points are simpler
than AWS: nobody waits before a retry, and a path to a missing value ends the test with a KeyError.
"""

from __future__ import annotations

import copy
import datetime as dt
import functools
import importlib.util
import json
import re
from fnmatch import fnmatchcase
from pathlib import Path

import duckdb
import sqlglot

STACK = Path(__file__).resolve().parents[1]
BRIEF = STACK.parents[1]
MIGRATIONS = BRIEF / "ops" / "migrations"
BRIEF_12 = BRIEF.parent / "brief-12"
ACCOUNT = "111122223333"
VALUES = {
    "unpublish_arn": f"arn:aws:states:eu-north-1:{ACCOUNT}:stateMachine:rl-data-unpublish",
    "workgroup": "rl-data-ingest",
    "output_location": f"s3://rl-data-athena-results-{ACCOUNT}-eu-north-1/ingest/",
    "write_action_sql_json": json.dumps((STACK / "sql" / "write_action.sql").read_text(encoding="utf-8").strip()),
    "batch_status_sql_json": json.dumps((STACK / "sql" / "batch_status.sql").read_text(encoding="utf-8").strip()),
}
LAKE = {"lake_bucket": f"rl-data-lake-{ACCOUNT}-eu-north-1", "ops_prefix": "tables/rl_ops/"}


def definition() -> dict:
    """As templatefile() renders it in main.tf."""
    text = (STACK / "action.asl.json").read_text(encoding="utf-8")
    return json.loads(re.sub(r"\$\{(\w+)\}", lambda match: VALUES[match.group(1)], text))


def every_state(graph: dict) -> dict[str, dict]:
    """The states of a graph and those inside its Parallel states. AWS wants each name once in a whole definition."""
    found = list(graph["States"].items())
    for state in graph["States"].values():
        for branch in state.get("Branches", []):
            found += every_state(branch).items()
    assert len(dict(found)) == len(found), "a name is used twice"
    return dict(found)


def migrate_tool():
    """tools/migrate.py of Brief 12, by path: standard library only, and its package name is not ours to import."""
    spec = importlib.util.spec_from_file_location("brief_12_migrate", BRIEF_12 / "tools" / "migrate.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@functools.cache
def _tables() -> tuple[str, ...]:
    """The statements of both migrations. Only the storage clauses, which DuckDB does not know, are cut off."""
    tool = migrate_tool()
    return tuple(sql.split("\nLOCATION ")[0] for path in tool.migration_files([BRIEF_12 / "ops" / "migrations", MIGRATIONS])
                 for sql in tool.statements(path.read_text(encoding="utf-8"), LAKE))


def database() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute("SET TimeZone = 'UTC'")
    con.execute("CREATE SCHEMA rl_ops")
    for sql in _tables():
        con.execute(sql)
    return con


class TaskError(Exception):
    def __init__(self, error: str):
        super().__init__(error)
        self.error = error


class Aws:
    """`fail` maps the name of a task to the error it raises, each time. `unpublish` is the list of statuses that
    DescribeExecution gives, the last one for ever. `query` maps WriteStarted, ReadStatus or WriteEnd to such a list for
    each attempt at its query, the last list for every further attempt. Only a query that will succeed changes a table."""

    def __init__(self, con, *, fail: dict[str, str] | None = None, unpublish: tuple[str, ...] = ("SUCCEEDED",),
                 query: dict[str, list[tuple[str, ...]]] | None = None):
        self.con, self.fail, self.unpublish, self.query = con, fail or {}, list(unpublish), query or {}
        self.started: list[dict] = []
        self.queries: list[dict] = []
        self.attempts: list[str] = []
        self.states: dict[str, list[str]] = {}
        self.stopped: list[str] = []
        self.results: dict[str, list] = {}

    def task(self, name: str, resource: str, params: dict) -> dict:
        if name in self.fail:
            raise TaskError(self.fail[name])
        return {
            "arn:aws:states:::athena:startQueryExecution": functools.partial(self._query, name.removesuffix("Start")),
            "arn:aws:states:::athena:getQueryExecution": self._ask,
            "arn:aws:states:::athena:stopQueryExecution": self._stop,
            "arn:aws:states:::athena:getQueryResults": self._results,
            "arn:aws:states:::states:startExecution": self._start,
            "arn:aws:states:::aws-sdk:sfn:describeExecution": self._describe,
        }[resource](params)

    def _query(self, name: str, params: dict) -> dict:
        """Like Athena: the text of each parameter takes the place of its question mark, as it is."""
        self.queries.append(params)
        parts = params["QueryString"].split("?")
        assert len(parts) == len(params["ExecutionParameters"]) + 1, "one value for each question mark"
        sql = parts[0] + "".join(value + part for value, part in zip(params["ExecutionParameters"], parts[1:], strict=True))
        query_id = f"q-{len(self.queries)}"
        plans = self.query.get(name, [("RUNNING", "SUCCEEDED")])
        self.states[query_id] = list(plans[min(self.attempts.count(name), len(plans) - 1)])
        self.attempts.append(name)
        if self.states[query_id][-1] == "SUCCEEDED":
            self.results[query_id] = self.con.execute(sqlglot.transpile(sql, read="trino", write="duckdb")[0]).fetchall()
        return {"QueryExecutionId": query_id}

    def _ask(self, params: dict) -> dict:
        states = self.states[params["QueryExecutionId"]]
        return {"QueryExecution": {**params, "Status": {"State": states.pop(0) if len(states) > 1 else states[0]}}}

    def _stop(self, params: dict) -> dict:
        self.stopped.append(params["QueryExecutionId"])
        return {}

    def _results(self, params: dict) -> dict:
        rows = [{"Data": [{"VarCharValue": str(value)} for value in row]} for row in self.results[params["QueryExecutionId"]]]
        return {"ResultSet": {"Rows": [{"Data": [{"VarCharValue": "header"}]}, *rows][: params["MaxResults"]]}}

    def _start(self, params: dict) -> dict:
        self.started.append(params)
        return {"ExecutionArn": f"{params['StateMachineArn'].replace(':stateMachine:', ':execution:')}:{params['Name']}", "StartDate": 0}

    def _describe(self, params: dict) -> dict:
        assert params["ExecutionArn"].endswith(self.started[-1]["Name"]) and params["IncludedData"] == "METADATA_ONLY"
        return {"Status": self.unpublish.pop(0) if len(self.unpublish) > 1 else self.unpublish[0]}


def _read(path: str, data, context):
    if path.startswith("$$."):
        path, data = path[1:], context
    for name, index in re.findall(r"\.(\w+)|\[(\d+)\]", path):
        data = data[int(index)] if index else data[name]
    return data


def _value(text: str, data, context):
    call = re.fullmatch(r"States\.(\w+)\((.*)\)", text)
    if not call:
        return _read(text, data, context)
    arguments = [item[1:-1] if item.startswith("'") else int(item) if item.isdigit() else _read(item, data, context)
                 for item in call.group(2).split(", ")]
    if call.group(1) == "Format":
        for argument in arguments[1:]:
            assert isinstance(argument, str)
        head, *rest = arguments[0].split("{}")
        return head + "".join(value + part for value, part in zip(arguments[1:], rest, strict=True))
    return {"Array": lambda: arguments, "MathAdd": lambda: sum(arguments), "JsonToString": lambda: json.dumps(*arguments)}[call.group(1)]()


def _fill(template, data, context):
    if isinstance(template, dict):
        return {key.removesuffix(".$"): _value(value, data, context) if key.endswith(".$") else _fill(value, data, context)
                for key, value in template.items()}
    return copy.deepcopy(template)


def _holds(rule: dict, data, context) -> bool:
    if "And" in rule:
        return all(_holds(part, data, context) for part in rule["And"])
    if "Or" in rule:
        return any(_holds(part, data, context) for part in rule["Or"])
    if "Not" in rule:
        return not _holds(rule["Not"], data, context)
    (operator, wanted), = ((key, value) for key, value in rule.items() if key not in ("Variable", "Next"))
    if operator == "IsPresent":
        return (rule["Variable"].removeprefix("$.") in data) is wanted
    value = _read(rule["Variable"], data, context)
    return {
        "IsString": lambda: isinstance(value, str) is wanted,
        "StringEquals": lambda: value == wanted,
        "StringMatches": lambda: fnmatchcase(value, wanted),
        "NumericLessThan": lambda: value < wanted,
    }[operator]()


def _takes(rule: dict, error: str) -> bool:
    """States.TaskFailed stands for every error except States.Timeout."""
    wanted = set(rule["ErrorEquals"])
    return bool(wanted & {error, "States.ALL"}) or ("States.TaskFailed" in wanted and error != "States.Timeout")


class Execution:
    """One run: `status` is SUCCEEDED or FAILED, `error` that of the Fail state, `visited` the states in order, also those
    inside a query. A retry counts as a visit, as on the bill."""

    def __init__(self, aws: Aws, given: dict, name: str):
        self.visited: list[str] = []
        self.error: str | None = None
        try:
            self._graph(aws, definition(), copy.deepcopy(given), {"Execution": {"Name": name}})
        except TaskError as error:
            self.error = error.error
        self.status = "FAILED" if self.error else "SUCCEEDED"

    def _graph(self, aws: Aws, graph: dict, data, context):
        """The output of a machine or of a branch. A Fail state, and an error that no Catch takes, raise."""
        name = graph["StartAt"]
        while name:
            self.visited.append(name)
            data, name = self._step(aws, name, graph["States"][name], data, context)
        return data

    def _step(self, aws: Aws, name: str, state: dict, data, context):
        kind = state["Type"]
        if kind == "Succeed":
            return data, None
        if kind == "Fail":
            assert state["Cause"] if "Cause" in state else _value(state["CausePath"], data, context)
            raise TaskError(state["Error"])
        if kind == "Wait":
            return data, state["Next"]
        if kind == "Choice":
            return data, next((rule["Next"] for rule in state["Choices"] if _holds(rule, data, context)), state["Default"])
        if kind == "Pass":
            result = _fill(state["Parameters"], data, context) if "Parameters" in state else copy.deepcopy(state["Result"])
        else:
            try:
                result = self._work(aws, name, state, data, context)
            except TaskError as error:
                rule = next((rule for rule in state.get("Catch", []) if _takes(rule, error.error)), None)
                if rule is None:
                    raise
                return {**data, rule["ResultPath"][2:]: {"Error": error.error}}, rule["Next"]
        path = state.get("ResultPath", "$")
        return (result if path == "$" else {**data, path[2:]: result}), state["Next"]

    def _work(self, aws: Aws, name: str, state: dict, data, context):
        """The result of a Task or a Parallel state, after the retries that its first fitting rule allows."""
        assert state["Type"] in ("Task", "Parallel"), state["Type"]
        used: list[int] = []
        while True:
            try:
                if state["Type"] == "Task":
                    result = aws.task(name, state["Resource"], _fill(state["Parameters"], data, context))
                else:
                    result = [self._graph(aws, branch, copy.deepcopy(data), context) for branch in state["Branches"]]
                return _fill(state["ResultSelector"], result, context) if "ResultSelector" in state else result
            except TaskError as error:
                number, rule = next(((number, rule) for number, rule in enumerate(state["Retry"]) if _takes(rule, error.error)), (None, None))
                if rule is None or used.count(number) == rule["MaxAttempts"]:
                    raise
                used.append(number)
                self.visited.append(name)


def log_batch(con, batch_id: str, status: str, at: str = "2026-12-23 09:00:00") -> None:
    con.execute("INSERT INTO rl_ops.ops_batches (batch_id, status, recorded_at) VALUES (?, ?, ?)", [batch_id, status, dt.datetime.fromisoformat(at)])


def action_rows(con) -> list[dict]:
    cursor = con.execute("SELECT * FROM rl_ops.ops_actions ORDER BY recorded_at")
    names = [column[0] for column in cursor.description]
    return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]
