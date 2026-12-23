"""Fakes of the three AWS clients the metric tool function uses. No boto3, no network.

FakeAthena runs the compiled query on the DuckDB fixtures: it reads the ExecutionParameters back from
their literal form and swaps the one function that differs between the dialects. So a handler test goes
through the real compiler, the real SQL and real rows.

FakeDynamo implements the two calls of budget.py and evaluates the one condition budget.py writes; a
different condition or update expression fails the test instead of being guessed at.
"""

from __future__ import annotations

import datetime as dt
from types import SimpleNamespace

from gateway.functions.metric import budget as budget_module
from gateway.functions.metric import handler, switch
from gateway.functions.metric.budget import Budget
from gateway.functions.metric.switch import Switch
from semantic.fixture_db import on_duckdb

ACCOUNT = "111122223333"
RELEASE = '{"serve_release_id": "srv-2026-12-21-01", "snapshots": {"srv_drill_runs": "7001"}}'


class ClientError(Exception):
    """Shaped like botocore's ClientError: a response with Error.Code."""

    def __init__(self, code: str, **extra):
        super().__init__(f"An error occurred ({code}) in account {ACCOUNT}")  # a text that must never reach a body
        self.response = {"Error": {"Code": code}, **extra}


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class FakeSSM:
    def __init__(self, enabled: str | None = "true", release: str | None = RELEASE):
        self.values = {switch.ENABLED_PARAMETER: enabled, switch.RELEASE_PARAMETER: release}
        self.fail = False
        self.calls = 0

    def get_parameters(self, Names):  # noqa: N803 - the AWS argument name
        self.calls += 1
        if self.fail:
            raise ClientError("AccessDeniedException")
        return {"Parameters": [{"Name": name, "Value": self.values[name]} for name in Names if self.values.get(name) is not None]}


class FakeDynamo:
    def __init__(self):
        self.items: dict[str, dict[str, int]] = {}
        self.fail: str | None = None

    def _condition_holds(self, item: dict | None, values: dict) -> bool:
        if item is None:
            return True
        return item["query_count"] < int(values[":max_queries"]["N"]) and item["scanned_bytes"] <= int(values[":room"]["N"])

    def transact_write_items(self, TransactItems):  # noqa: N803
        if self.fail:
            raise ClientError(self.fail)
        updates = [entry["Update"] for entry in TransactItems]
        for update in updates:
            assert update["UpdateExpression"] == budget_module.UPDATE and update["ConditionExpression"] == budget_module.CONDITION
            assert update["ExpressionAttributeNames"] == budget_module.NAMES
        reasons = []
        for update in updates:
            item = self.items.get(update["Key"]["pk"]["S"])
            if self._condition_holds(item, update["ExpressionAttributeValues"]):
                reasons.append({"Code": "None"})
            else:
                reasons.append({"Code": "ConditionalCheckFailed", "Item": {key: {"N": str(value)} for key, value in item.items()}})
        if any(reason["Code"] != "None" for reason in reasons):
            raise ClientError("TransactionCanceledException", CancellationReasons=reasons)
        for update in updates:
            values = update["ExpressionAttributeValues"]
            item = self.items.setdefault(update["Key"]["pk"]["S"], {"query_count": 0, "scanned_bytes": 0, "expires_at": int(values[":expires"]["N"])})
            item["query_count"] += int(values[":one"]["N"])
            item["scanned_bytes"] += int(values[":reserve"]["N"])
        return {}

    def update_item(self, TableName, Key, UpdateExpression, ExpressionAttributeNames, ExpressionAttributeValues):  # noqa: N803
        if self.fail:
            raise ClientError(self.fail)
        assert UpdateExpression == "ADD #b :delta" and ExpressionAttributeNames == {"#b": "scanned_bytes"}
        self.items[Key["pk"]["S"]]["scanned_bytes"] += int(ExpressionAttributeValues[":delta"]["N"])
        return {}


def _python_value(literal: str):
    if literal in ("true", "false"):
        return literal == "true"
    if literal.startswith("'") and literal.endswith("'"):
        return literal[1:-1].replace("''", "'")
    return int(literal)


class FakeAthena:
    """One query at a time. `scanned` is what every query reports; `running` is how many polls a query
    stays RUNNING; `outcome` is SUCCEEDED, FAILED, SCAN_LIMIT or NEVER (it never reaches a final state)."""

    def __init__(self, duck, scanned: int = 3_000_000, running: int = 1, outcome: str = "SUCCEEDED"):
        self.duck, self.scanned, self.running, self.outcome = duck, scanned, running, outcome
        self.fail: str | None = None
        self.started: list[dict] = []
        self.stopped: list[str] = []
        self._polls = 0
        self._rows: list[tuple] = []
        self._names: list[str] = []

    def start_query_execution(self, **arguments):
        if self.fail:
            raise ClientError(self.fail)
        assert set(arguments) <= {"QueryString", "WorkGroup", "QueryExecutionContext", "ExecutionParameters"}, "no output location"
        self.started.append(arguments)
        self._polls = 0
        cursor = self.duck.execute(on_duckdb(arguments["QueryString"]), [_python_value(value) for value in arguments.get("ExecutionParameters", [])])
        self._names = [column[0] for column in cursor.description]
        self._rows = cursor.fetchall()
        return {"QueryExecutionId": f"00000000-0000-4000-8000-{len(self.started):012d}"}

    def get_query_execution(self, QueryExecutionId):  # noqa: N803
        self._polls += 1
        if self.outcome == "NEVER" or self._polls <= self.running:
            return {"QueryExecution": {"Status": {"State": "RUNNING"}, "Statistics": {}}}
        status = {
            "SUCCEEDED": {"State": "SUCCEEDED"},
            "FAILED": {"State": "FAILED", "StateChangeReason": f"GENERIC_INTERNAL_ERROR in account {ACCOUNT}"},
            "SCAN_LIMIT": {"State": "CANCELLED", "StateChangeReason": "Query cancelled! : Bytes scanned limit was exceeded"},
        }[self.outcome]
        return {"QueryExecution": {"Status": status, "Statistics": {"DataScannedInBytes": self.scanned}}}

    def stop_query_execution(self, QueryExecutionId):  # noqa: N803
        self.stopped.append(QueryExecutionId)
        return {}

    def get_query_results(self, QueryExecutionId, MaxResults):  # noqa: N803
        def cell(value):
            if value is None:
                return {}
            if isinstance(value, bool):
                return {"VarCharValue": "true" if value else "false"}
            if isinstance(value, dt.date):
                return {"VarCharValue": value.isoformat()}
            return {"VarCharValue": str(value)}

        rows = [{"Data": [{"VarCharValue": name} for name in self._names]}]
        rows += [{"Data": [cell(value) for value in row]} for row in self._rows]
        return {"ResultSet": {"Rows": rows[:MaxResults]}}


def context(tool: str, target: str = "metric") -> SimpleNamespace:
    return SimpleNamespace(
        client_context=SimpleNamespace(custom={"bedrockAgentCoreToolName": f"{target}___{tool}"}),
        invoked_function_arn=f"arn:aws:lambda:eu-north-1:{ACCOUNT}:function:rl-data-tool-metric",
    )


class World:
    """The function with its three fakes and one clock."""

    def __init__(self, model, duck, **athena):
        self.clock = Clock()
        self.ssm, self.dynamo, self.athena = FakeSSM(), FakeDynamo(), FakeAthena(duck, **athena)
        self.today = dt.datetime(2026, 12, 23, 10, 0, tzinfo=dt.timezone.utc)
        self.deps = handler.Dependencies(
            model=model,
            switch=Switch(lambda: self.ssm, self.clock),
            budget=Budget(lambda: self.dynamo, "rl-data-agent-budget", lambda: self.today),
            athena_client=lambda: self.athena,
            workgroup="rl-data-agent",
            clock=self.clock,
            sleep=self.clock.sleep,
        )

    def call(self, tool: str, event: object = None) -> dict:
        return handler.serve({} if event is None else event, context(tool), self.deps)

    def session(self, session_id: str) -> dict:
        return self.dynamo.items.get(f"session#{session_id}", {"query_count": 0, "scanned_bytes": 0})
