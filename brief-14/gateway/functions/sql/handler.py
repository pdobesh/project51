"""Tool function of the data gateway rl-data-tools, target `sql`: arm F of the evaluation (Brief 14, SHOULD).

Lambda handler: gateway.functions.sql.handler.lambda_handler. Role, workgroup, budget table and switch are those of
rl-data-tool-metric, and so is the code for them: this module imports it.

  run_sql(sql, session_id)   check the statement, dry-run it, run it, and return at most 50 rows in the body of
                             query_metric.

NOT CONNECTED: no gateway target, no Cedar policy and no role names this function yet. It is only for the evaluation,
and the function cannot see who called. So whoever connects it has to add the policy that lets only rl-data-eval call
it, and a condition in Terraform that the target exists under ENFORCE only: in LOG_ONLY everybody who may invoke the
gateway could call it.

The controls inside this function, in the order a call passes them:
  1. the switch    as in the metric function
  2. the guard     guard.py: one SELECT over the serving tables, LIMIT forced; else its code
  3. the budget    the session has a query and 100 MB left
  4. EXPLAIN       Athena plans the statement without running it; else explain_failed
  5. Athena        the statement itself, in the same enforced workgroup
The guard is not the boundary: the IAM role and the workgroup's scan limit are (guard.py lists the known gaps).

How EXPLAIN counts: one call of run_sql is one query of the budget, reserved once before the EXPLAIN. The bytes of
both executions are settled together.
  - Not free: a statement that fails its dry run has used a query. Else a model could send broken statements
    without end, each of them an execution on Athena.
  - Not two: the dry run is our control and not the caller's request. If it counted, arm F would have 10 questions to
    the data where the other arms have 20, and the scoreboard would compare budgets and not tools.
So a session can start up to 40 executions here, of which 20 are meant to scan.

Error bodies are {"error", "retryable"} and lists of names. Athena's text never gets into one, because it can hold the
account ID; explain_failed carries the name of Athena's error when it is in REASONS, so that the caller can correct
the statement. A bug raises.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass

from gateway.functions.metric import athena, budget
from gateway.functions.metric import handler as metric
from gateway.functions.metric.errors import DISABLED, ToolError
from gateway.functions.metric.errors import RETRYABLE as METRIC_RETRYABLE
from gateway.functions.metric.handler import _aws_error_code, _unavailable
from gateway.functions.sql import guard

TARGET = "sql"
TOOL = "run_sql"

RETRYABLE = {**METRIC_RETRYABLE, **{code: False for code in guard.CODES}, "explain_failed": False}
DETAIL_KEYS = frozenset({"argument", "arguments", "columns", "functions", "limit", "max_rows", "reason", "tables"})

# Names of Trino errors that say what is wrong with a statement. For any other, the log has the query ID.
REASONS = frozenset({
    "AMBIGUOUS_NAME", "COLUMN_NOT_FOUND", "DUPLICATE_COLUMN_NAME", "EXPRESSION_NOT_AGGREGATE", "EXPRESSION_NOT_IN_DISTINCT",
    "EXPRESSION_NOT_SCALAR", "FUNCTION_NOT_FOUND", "INVALID_ARGUMENTS", "INVALID_CAST_ARGUMENT", "INVALID_COLUMN_REFERENCE",
    "MISSING_GROUP_BY", "MISSING_ORDER_BY", "MISSING_OVER", "NESTED_AGGREGATION", "NESTED_WINDOW", "NOT_SUPPORTED",
    "SYNTAX_ERROR", "TABLE_NOT_FOUND", "TYPE_MISMATCH",
})

# Athena's column types -> the types of athena.typed(). A value of any other type is returned as Athena's text.
KINDS = {"tinyint": "integer", "smallint": "integer", "integer": "integer", "int": "integer", "bigint": "integer",
         "float": "double", "real": "double", "double": "double", "decimal": "number", "boolean": "boolean", "date": "date"}


class SqlToolError(Exception):
    """An error only this function has: a code of the guard, or explain_failed."""

    def __init__(self, code: str, detail: dict | None = None):
        super().__init__(code)
        self.code, self.detail = code, detail or {}

    def body(self) -> dict:
        body = {"error": self.code, "retryable": RETRYABLE[self.code], **self.detail}
        if not is_error(body):
            raise ValueError(f"not an error body: {sorted(body)}")
        return body


def is_error(body: object) -> bool:
    """Whether a body is an expected error of this function (errors.is_error with this function's codes)."""
    return (
        isinstance(body, dict)
        and body.get("error") in RETRYABLE
        and body.get("retryable") is RETRYABLE[body["error"]]
        and set(body) - {"error", "retryable"} <= DETAIL_KEYS
    )


def lambda_handler(event: object, context: object) -> dict:
    return serve(event, context, metric.dependencies())


def serve(event: object, context: object, deps: metric.Dependencies) -> dict:
    """One call: the success body or the error body, and one log line, which never holds the caller's text."""
    log: dict = {"target": TARGET}
    try:
        state = deps.switch.state()
        if not state.enabled:
            raise ToolError(DISABLED)
        custom = getattr(getattr(context, "client_context", None), "custom", None)
        if not isinstance(custom, dict) or custom.get("bedrockAgentCoreToolName") != TARGET + metric.SEPARATOR + TOOL:
            raise ToolError("unknown_tool")
        log["tool"] = TOOL
        body = _run_sql(event, deps, state.release_id, log)
        log["outcome"] = "ok"
    except (ToolError, SqlToolError) as err:
        log["outcome"] = err.code
        body = err.body()
    print(json.dumps(log, sort_keys=True))
    return body


def _run_sql(event: object, deps: metric.Dependencies, release_id: str | None, log: dict) -> dict:
    text, session_id = _arguments(event)
    log["session_id"] = session_id
    try:
        checked = guard.check(deps.model, text)
    except guard.Refused as refused:
        raise SqlToolError(refused.code, refused.detail) from None
    log["tables"] = list(checked.tables)
    if release_id is None:
        raise ToolError("release_unknown")

    try:
        reservation = deps.budget.reserve(session_id)
    except budget.BudgetExhausted as exhausted:
        log["budget"] = f"{exhausted.scope} {exhausted.limit}"
        raise ToolError("budget_exhausted", {"limit": exhausted.limit}) from None
    except Exception as exc:  # noqa: BLE001 - an AWS error becomes `unavailable`; a bug is re-raised
        raise _unavailable(exc, log, "dynamodb") from None

    # From here on the query is counted. An error or a timeout before a final state leaves the reservation charged.
    dry_run = _Execution("EXPLAIN " + checked.sql, deps, read_rows=False)
    try:
        planned = dry_run.run(max_rows=1)
    except Exception as exc:  # noqa: BLE001
        if _aws_error_code(exc) != "InvalidRequestException":
            raise _unavailable(exc, log, "athena") from None
        # Athena refused to start it, so nothing ran and nothing was scanned.
        log["athena_error"] = "InvalidRequestException"
        _settle(deps, reservation, 0, log)
        raise SqlToolError("explain_failed") from None
    log.update(explain_query_id=planned.query_id, explain_state=planned.state, bytes_scanned=planned.scanned_bytes)
    if planned.state == "TIMEOUT":
        raise ToolError("timeout")
    if planned.state != "SUCCEEDED":
        _settle(deps, reservation, planned.scanned_bytes, log)
        if dry_run.reason:
            log["explain_reason"] = dry_run.reason
        raise SqlToolError("explain_failed", {"reason": dry_run.reason} if dry_run.reason else None)

    execution = _Execution(checked.sql, deps, read_rows=True)
    try:
        result = execution.run(max_rows=checked.limit)
    except Exception as exc:  # noqa: BLE001
        raise _unavailable(exc, log, "athena") from None
    scanned = planned.scanned_bytes + result.scanned_bytes
    log.update(query_id=result.query_id, state=result.state, bytes_scanned=scanned)
    if result.state == "TIMEOUT":
        raise ToolError("timeout")
    _settle(deps, reservation, scanned, log)
    if result.state != "SUCCEEDED":
        raise ToolError("scan_limit_exceeded" if result.scan_limit else "query_failed")
    return {
        "columns": [{"name": name, "type": kind} for name, kind in execution.columns],
        "rows": [[_json_value(value) for value in row] for row in result.rows],
        "row_count": len(result.rows),
        "limit_reached": len(result.rows) == checked.limit,
        "serve_release_id": release_id,
        "evidence_id": metric.EVIDENCE_PREFIX + result.query_id,
        "bytes_scanned": scanned,
        "sql": checked.sql,
        "parameters": [],
    }


def _arguments(event: object) -> tuple[str, str]:
    """The statement and the session. The harness writes session_id over whatever a model sent."""
    if not isinstance(event, dict):
        raise ToolError("bad_input")
    session_id = event.get("session_id")
    if not isinstance(session_id, str) or not budget.SESSION_ID.fullmatch(session_id):
        raise ToolError("bad_session")
    unknown = sorted(str(key) for key in set(event) - {"sql", "session_id"})
    if unknown:
        raise ToolError("unknown_argument", {"arguments": unknown})
    if "sql" not in event:
        raise ToolError("missing_argument", {"arguments": ["sql"]})
    if not isinstance(event["sql"], str):
        raise ToolError("bad_input", {"argument": "sql"})
    return event["sql"], session_id


def _settle(deps: metric.Dependencies, reservation: budget.Reservation, scanned: int, log: dict) -> None:
    try:
        deps.budget.settle(reservation, scanned)
    except Exception as exc:  # noqa: BLE001 - the session stays charged with the reservation; the answer stands
        code = _aws_error_code(exc)
        if code is None:
            raise
        log["budget_settle_failed"] = code


def _json_value(value: object) -> object:
    """NaN and the infinities, which a division of doubles by zero gives, are not JSON: they go as text."""
    return str(value) if isinstance(value, float) and not math.isfinite(value) else value


@dataclass
class _Statement:
    """What athena.run() reads of a compiled query."""

    sql: str
    columns: tuple[tuple[str, str], ...] = ()
    parameters: tuple = ()
    dialect: str = "athena"


class _Execution:
    """One statement through athena.run(), which was written for a compiled query whose columns are known. This class
    stands between it and the client and fills in what only Athena knows here: the names and types of the columns, and
    the name of the error. The plan of a dry run is not read: that Athena could make one is the answer."""

    def __init__(self, sql: str, deps: metric.Dependencies, *, read_rows: bool):
        self._statement, self._deps, self._read_rows = _Statement(sql), deps, read_rows
        self._client = None
        self.reason: str | None = None

    @property
    def columns(self) -> tuple[tuple[str, str], ...]:
        return self._statement.columns

    def run(self, max_rows: int) -> athena.Result:
        deps = self._deps
        self._client = deps.athena_client()
        timing = {key: value for key, value in (("clock", deps.clock), ("sleep", deps.sleep)) if value is not None}
        return athena.run(self, self._statement, workgroup=deps.workgroup, database=deps.model.database, max_rows=max_rows, **timing)

    # --- the four calls athena.run() makes ---

    def start_query_execution(self, **arguments) -> dict:
        return self._client.start_query_execution(**arguments)

    def stop_query_execution(self, **arguments) -> dict:
        return self._client.stop_query_execution(**arguments)

    def get_query_execution(self, **arguments) -> dict:
        response = self._client.get_query_execution(**arguments)
        named = re.match(r"([A-Z_]+):", str(response["QueryExecution"]["Status"].get("StateChangeReason", "")))
        self.reason = named.group(1) if named and named.group(1) in REASONS else None
        return response

    def get_query_results(self, **arguments) -> dict:
        if not self._read_rows:
            return {"ResultSet": {"Rows": []}}
        response = self._client.get_query_results(**arguments)
        header = response["ResultSet"]["Rows"][0]["Data"]
        described = response["ResultSet"]["ResultSetMetadata"]["ColumnInfo"]
        self._statement.columns = tuple(
            (cell.get("VarCharValue"), KINDS.get(info["Type"].split("(")[0].lower(), "string"))
            for cell, info in zip(header, described, strict=True)
        )
        return response
