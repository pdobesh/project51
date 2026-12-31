"""Run a state machine definition without AWS: the real SQL on DuckDB, a lock table in a dict.

Only what the definitions of this stack use is implemented. Two points are stricter than AWS or
simpler on purpose: a JSONPath to a missing value ends the execution past every Catch (AWS does not
document which error it raises in Parameters), and a failing task is not retried.
"""

from __future__ import annotations

import copy
import json
import re
from datetime import datetime, timezone
from pathlib import Path

from lambdas.diagnose.handler import handler as diagnose_handler
from ops.render_sql import render, render_set

INFRA = Path(__file__).resolve().parents[1] / "infra" / "12-ingest"
VALUES = {"validate_fn_arn": "validate", "diagnose_fn_arn": "diagnose", "workgroup": "rl-data-ingest",
          "output_location": "s3://results/ingest/", "locks_table": "rl-data-locks", "stg_db": "rl_stg",
          "stg_table": "stg_events", "raw_bucket": "rl-data-raw"}


def definition(file: str) -> dict:
    return json.loads(re.sub(r"\$\{(\w+)\}", lambda m: VALUES[m.group(1)], (INFRA / file).read_text(encoding="utf-8")))


class PathMissing(Exception):
    pass


class TaskError(Exception):
    def __init__(self, error: str, cause: str = ""):
        super().__init__(error, cause)
        self.error, self.cause = error, cause


def read(path: str, data, context: dict):
    if path.startswith("$$."):
        path, data = path[1:], context
    for dotted, index, quoted in re.findall(r"\.(\w+)|\[(\d+)\]|\['([^']+)'\]", path):
        try:
            data = data[int(index)] if index else data[dotted or quoted]
        except (KeyError, IndexError, TypeError):
            raise PathMissing(path) from None
    return data


def value_of(expression: str, data, context):
    """A path, or the one intrinsic function the definitions use."""
    if call := re.fullmatch(r"States\.MathAdd\((\$[\w.]+), (-?\d+)\)", expression):
        return read(call[1], data, context) + int(call[2])
    return read(expression, data, context)


def fill(template, data, context):
    if isinstance(template, dict):
        return {k.removesuffix(".$"): value_of(v, data, context) if k.endswith(".$") else fill(v, data, context)
                for k, v in template.items()}
    return copy.deepcopy(template)


def holds(rule: dict, data, context) -> bool:
    if "Not" in rule:
        return not holds(rule["Not"], data, context)
    if "IsPresent" in rule:
        try:
            read(rule["Variable"], data, context)
        except PathMissing:
            return not rule["IsPresent"]
        return rule["IsPresent"]
    value = read(rule["Variable"], data, context)
    if "NumericLessThanEquals" in rule:
        return type(value) is int and value <= rule["NumericLessThanEquals"]
    operator, = {"StringEquals", "BooleanEquals"} & set(rule)
    return type(value) is type(rule[operator]) and value == rule[operator]


class Aws:
    """Lambda, Athena, DynamoDB and S3 as the machines see them. ``lake`` is the Lake of
    test_pipeline_sql.py; ``batch`` and ``validation`` are what the validate Lambda answers.
    ``executions`` maps the ARN of an execution to its status, ``before`` a state name to a function that
    runs each time just before that state."""

    def __init__(self, lake, batch: dict | None = None, validation: dict | None = None, fail: dict[str, str] | None = None):
        self.lake, self.batch = lake, batch
        self.validation = validation or {"ok": True, "failures": [], "failure_count": 0}
        self.fail = fail or {}
        self.locks: dict[str, dict] = {}
        self.executions: dict[str, str] = {}
        self.before: dict = {}
        self.waits = 0
        self.running: set[str] = set()
        self.results: dict[str, list] = {}
        self.calls: list[str] = []
        self.copies: list[str] = []
        self.short_checks = False
        lake.con.execute('CREATE TABLE IF NOT EXISTS rl_stg."stg_events$snapshots" (committed_at TIMESTAMPTZ, snapshot_id BIGINT)')

    def task(self, name: str, resource: str, params: dict):
        service = resource.split(":::")[1]
        self.calls.append(service)
        if name in self.fail:
            raise TaskError(self.fail[name], "injected")
        return getattr(self, re.sub(r"\W", "_", service))(params)

    def lambda_invoke(self, params: dict) -> dict:
        payload = json.loads(json.dumps(params["Payload"]))
        if params["FunctionName"] == "diagnose":
            return {"Payload": diagnose_handler(payload, None)}
        if payload["action"] == "register":
            return {"Payload": {"batch": {**self.batch, "execution_name": payload["execution_name"]}}}
        if payload["action"] == "validate":
            return {"Payload": {"validation": self.validation}}
        assert payload["action"] == "render" and ("kind" in payload) != ("set" in payload)
        if "kind" in payload:
            return {"Payload": {"sql": render(payload["kind"], payload)}}
        sql = render_set(payload["set"], payload)
        if self.short_checks:
            sql["checks"] = sql["checks"][:-1]
        return {"Payload": {"sql": sql}}

    def athena_startQueryExecution(self, params: dict) -> dict:
        sql = params["QueryString"]
        rows = self.lake.con.execute(sql).fetchall()
        if sql.startswith(("MERGE", "DELETE")):
            snapshots = 'rl_stg."stg_events$snapshots"'
            self.lake.con.execute(f"INSERT INTO {snapshots} SELECT to_timestamp(count(*)), count(*) + 1 FROM {snapshots}")
        query_id = f"q-{len(self.results) + 1}"
        self.results[query_id] = rows
        self.running.add(query_id)
        return {"QueryExecutionId": query_id}

    def athena_getQueryExecution(self, params: dict) -> dict:
        query_id = params["QueryExecutionId"]
        if query_id in self.running:  # the first question finds it still running, so every query goes round the loop
            self.running.remove(query_id)
            return {"QueryExecution": {"QueryExecutionId": query_id, "Status": {"State": "RUNNING"}}}
        now = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        status = {"State": "SUCCEEDED", "CompletionDateTime": now}
        return {"QueryExecution": {"QueryExecutionId": query_id, "Status": status}}

    def athena_getQueryResults(self, params: dict) -> dict:
        def cell(value):
            return {} if value is None else {"VarCharValue": str(value)}
        rows = [{"Data": [cell(v) for v in row]} for row in self.results[params["QueryExecutionId"]]]
        return {"ResultSet": {"Rows": ([{"Data": []}] + rows)[: params["MaxResults"]]}}

    def dynamodb_putItem(self, params: dict) -> dict:
        assert params["ConditionExpression"] == "attribute_not_exists(pk) OR holder = :me"
        key = params["Item"]["pk"]["S"]
        held = self.locks.get(key)
        if held and held["holder"] != params["ExpressionAttributeValues"][":me"]:
            raise TaskError("DynamoDB.ConditionalCheckFailedException", "held")
        self.locks[key] = params["Item"]
        return {}

    def dynamodb_getItem(self, params: dict) -> dict:
        assert params["ConsistentRead"] is True
        held = self.locks.get(params["Key"]["pk"]["S"])
        return {"Item": copy.deepcopy(held)} if held else {}

    def dynamodb_deleteItem(self, params: dict) -> dict:
        key, given = params["Key"]["pk"]["S"], params["ExpressionAttributeValues"]
        held = self.locks.get(key, {})
        fits = {"holder = :me": lambda: held["holder"] == given[":me"],
                "holder_arn = :dead": lambda: held["holder_arn"] == given[":dead"],
                "holder_arn = :dead AND expires_at < :now": lambda: held["holder_arn"] == given[":dead"]
                and int(held["expires_at"]["N"]) < int(given[":now"]["N"])}[params["ConditionExpression"]]
        if not held or not fits():
            raise TaskError("DynamoDB.ConditionalCheckFailedException", "not this lock")
        del self.locks[key]
        return {}

    def aws_sdk_sfn_describeExecution(self, params: dict) -> dict:
        assert params["IncludedData"] == "METADATA_ONLY", "the holder's input and output must stay out of the state"
        if params["ExecutionArn"] not in self.executions:
            raise TaskError("Sfn.ExecutionDoesNotExistException", "unknown")
        return {"ExecutionArn": params["ExecutionArn"], "Status": self.executions[params["ExecutionArn"]]}

    def aws_sdk_s3_copyObject(self, params: dict) -> dict:
        self.copies.append(params["Key"])
        return {}


def arn_of(name: str) -> str:
    return f"arn:aws:states:eu-north-1:111122223333:execution:rl-data-test:{name}"


class Execution:
    """One run. ``status`` is Succeed, Fail or Died (a missing path); ``end`` is the last state."""

    def __init__(self, asl: dict, aws: Aws, start_input: dict, name: str = "run-1"):
        self.aws, self.name = aws, name
        self.visited: list[str] = []
        self.largest = 0
        self.end = self.error = None
        aws.executions[arn_of(name)] = "RUNNING"
        try:
            self.output = self._graph(asl, copy.deepcopy(start_input), None)
            self.status = "Succeed"
        except TaskError as exc:
            self.status, self.error, self.output = "Fail", exc.error, None
        except PathMissing as exc:
            self.status, self.error, self.output = "Died", str(exc), None
        aws.executions[arn_of(name)] = "SUCCEEDED" if self.status == "Succeed" else "FAILED"

    def _graph(self, graph: dict, data, item):
        name = graph["StartAt"]
        while True:
            state = graph["States"][name]
            polling = state.get("Comment") == "athena poll"  # the states inside a query: not steps of the pipeline
            if not polling:
                self.visited.append(name)
                self.end = name
            self.largest = max(self.largest, len(json.dumps(data)))
            now = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
            if name in self.aws.before:
                self.aws.before[name]()
            context = {"Execution": {"Name": self.name, "Id": arn_of(self.name)}, "State": {"EnteredTime": now}, "Map": {"Item": {"Value": item}}}
            kind = state["Type"]
            if kind == "Succeed":
                return data
            if kind == "Fail":
                raise TaskError(state["Error"], state.get("Cause") or json.dumps(data))
            if kind == "Wait":
                self.aws.waits += not polling
                name = state["Next"]
                continue
            if kind == "Choice":
                name = next((c["Next"] for c in state["Choices"] if holds(c, data, context)), state["Default"])
                continue
            try:
                result = self._work(name, state, data, context, item)
            except TaskError as exc:
                catch = next((c for c in state.get("Catch", []) if {exc.error, "States.ALL"} & set(c["ErrorEquals"])), None)
                if catch is None:
                    raise
                data = self._place(catch["ResultPath"], data, {"Error": exc.error, "Cause": exc.cause})
                name = catch["Next"]
                continue
            data = self._place(state.get("ResultPath", "$"), data, result)
            if state.get("End"):
                return data
            name = state["Next"]

    @staticmethod
    def _place(path: str, data, result):
        return result if path == "$" else {**data, path.removeprefix("$."): result}

    def _work(self, name: str, state: dict, data, context, item):
        if state.get("Comment") == "athena poll":
            name = name.removesuffix("Start").removesuffix("Poll")  # a failure is injected by the outer name
        if state["Type"] == "Pass":
            return fill(state["Parameters"], data, context) if "Parameters" in state else state["Result"]
        if state["Type"] == "Parallel":
            out = [self._graph(branch, copy.deepcopy(data), item) for branch in state["Branches"]]
            return fill(state["ResultSelector"], out, context) if "ResultSelector" in state else out
        if state["Type"] == "Map":
            out = []
            for value in read(state["ItemsPath"], data, context):
                inner = fill(state["ItemSelector"], data, {**context, "Map": {"Item": {"Value": value}}})
                out.append(self._graph(state["ItemProcessor"], inner, value))
            return out
        raw = self.aws.task(name, state["Resource"], fill(state["Parameters"], data, context))
        return fill(state["ResultSelector"], raw, context)
