"""Tool function of the data gateway rl-data-tools, target `metric` (Brief 14, PLAN.md A6).

Lambda handler: gateway.functions.metric.handler.lambda_handler. Role: rl-data-tool-metric.
Environment: BUDGET_TABLE (the budget table's name), WORKGROUP (default rl-data-agent).

  describe_dataset()   the datasets, the public metrics and their dimensions from the semantic file, as data.
  query_metric(metric, dimensions, filters, start, end, limit, session_id)
                       compile, run in the workgroup, return at most 50 rows of typed values with
                       serve_release_id, evidence_id (ev:athena:<query execution ID>), bytes_scanned and
                       the compiled SQL with its parameters.

The controls inside this function, in the order a call passes them (decision D11):
  1. the switch     /rl/data/agent/enabled is "true", else {"error": "agent disabled"} for every tool
  2. the compiler   the request names only what the semantic file defines, else the compiler's code
  3. the budget     the session has a query and 100 MB left, else budget_exhausted
  4. Athena         the enforced workgroup with its per-query scan limit; the role reads rl_serve only
Before them stand IAM on the gateway, the gateway's schema check and the Cedar policy; after them the
result is cut to 50 rows.

An expected failure returns {"error", "retryable"} and, for some codes, lists of names (errors.py); an
unknown metric returns the defined public metrics. The function raises only on a bug. No body holds an
exception text. Each call prints one JSON log line without rows.

The function cannot see who called: the gateway passes no identity. Which metrics a caller may read
(public or internal) is decided by the Cedar policy alone; the compiler accepts every defined metric.

Third-party code in the zip: sqlglot and PyYAML (pure Python), which semantic/ needs. boto3 comes with
the runtime and is imported on first use. jsonschema is not in the zip: the semantic file is checked in
full when the zip is built.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from dataclasses import dataclass

from gateway.functions.metric import athena
from gateway.functions.metric.budget import SESSION_ID, Budget, BudgetExhausted
from gateway.functions.metric.errors import DISABLED, ToolError
from gateway.functions.metric.switch import Switch
from semantic import model as semantic_model
from semantic.compile import Rejected, compile_request

TARGET = "metric"
SEPARATOR = "___"
EVIDENCE_PREFIX = "ev:athena:"
DEFAULT_WORKGROUP = "rl-data-agent"


@dataclass
class Dependencies:
    """What the function reaches outside itself. Tests pass fakes; the Lambda builds the real ones once."""

    model: semantic_model.Model
    switch: Switch
    budget: Budget
    athena_client: Callable[[], object]
    workgroup: str
    clock: Callable[[], float] | None = None
    sleep: Callable[[float], None] | None = None


_DEPENDENCIES: Dependencies | None = None


def lambda_handler(event: object, context: object) -> dict:
    return serve(event, context, dependencies())


def dependencies() -> Dependencies:
    global _DEPENDENCIES
    if _DEPENDENCIES is None:
        clients: dict[str, object] = {}

        def client(service: str) -> Callable[[], object]:
            def get():
                if service not in clients:
                    import boto3
                    from botocore.config import Config

                    # Short timeouts and few attempts, so a broken dependency ends inside the 30-second function timeout.
                    clients[service] = boto3.client(service, config=Config(connect_timeout=3, read_timeout=5, retries={"mode": "standard", "max_attempts": 2}))
                return clients[service]
            return get

        _DEPENDENCIES = Dependencies(
            model=semantic_model.load(check_shape=False),
            switch=Switch(client("ssm")),
            budget=Budget(client("dynamodb"), os.environ["BUDGET_TABLE"]),
            athena_client=client("athena"),
            workgroup=os.environ.get("WORKGROUP", DEFAULT_WORKGROUP),
        )
    return _DEPENDENCIES


def tool_name(context: object) -> str:
    """The tool the gateway asked for: bedrockAgentCoreToolName is <target>___<tool>."""
    custom = getattr(getattr(context, "client_context", None), "custom", None)
    full = custom.get("bedrockAgentCoreToolName") if isinstance(custom, dict) else None
    if not isinstance(full, str) or not full.startswith(TARGET + SEPARATOR):
        raise ToolError("unknown_tool")
    name = full[len(TARGET + SEPARATOR):]
    if name not in TOOLS:
        raise ToolError("unknown_tool")
    return name


def serve(event: object, context: object, deps: Dependencies) -> dict:
    """One call: the success body or the error body, and one log line."""
    log: dict = {"target": TARGET}
    try:
        state = deps.switch.state()
        if not state.enabled:
            raise ToolError(DISABLED)
        name = tool_name(context)
        log["tool"] = name
        body = TOOLS[name](event, deps, state.release_id, log)
    except ToolError as err:
        log["outcome"] = err.code
        print(json.dumps(log, sort_keys=True))
        return err.body()
    log["outcome"] = "ok"
    print(json.dumps(log, sort_keys=True))
    return body


def _describe_dataset(event: object, deps: Dependencies, release_id: str | None, log: dict) -> dict:
    if event not in ({}, None):
        raise ToolError("unknown_argument")
    return {**semantic_model.describe(deps.model, "public"), "semantic_sha256": deps.model.sha256, "serve_release_id": release_id}


def _query_metric(event: object, deps: Dependencies, release_id: str | None, log: dict) -> dict:
    if not isinstance(event, dict):
        raise ToolError("bad_input")
    request = dict(event)
    session_id = request.pop("session_id", None)
    if not isinstance(session_id, str) or not SESSION_ID.fullmatch(session_id):
        raise ToolError("bad_session")
    log["session_id"] = session_id
    try:
        compiled = compile_request(deps.model, request, "athena")
    except Rejected as rejected:
        raise ToolError(rejected.code, rejected.detail) from None
    log.update(metric=compiled.metric, request=compiled.request)
    if release_id is None:
        raise ToolError("release_unknown")

    try:
        reservation = deps.budget.reserve(session_id)
    except BudgetExhausted as exhausted:
        log["budget"] = f"{exhausted.scope} {exhausted.limit}"
        raise ToolError("budget_exhausted", {"limit": exhausted.limit}) from None
    except Exception as exc:  # noqa: BLE001 - an AWS error becomes `unavailable`; a bug is re-raised
        raise _unavailable(exc, log, "dynamodb") from None

    # From here on the query is counted. Whatever happens, the budget is settled with what was scanned;
    # if nothing is known (an error before a final state), the whole reservation stays charged.
    timing = {key: value for key, value in (("clock", deps.clock), ("sleep", deps.sleep)) if value is not None}
    try:
        result = athena.run(deps.athena_client(), compiled, workgroup=deps.workgroup, database=deps.model.database,
                            max_rows=deps.model.limits.max_rows, **timing)
    except Exception as exc:  # noqa: BLE001
        raise _unavailable(exc, log, "athena") from None
    log.update(query_id=result.query_id, state=result.state, bytes_scanned=result.scanned_bytes)
    if result.state == "TIMEOUT":  # stopped without final statistics: the whole reservation stays charged
        raise ToolError("timeout")
    try:
        deps.budget.settle(reservation, result.scanned_bytes)
    except Exception as exc:  # noqa: BLE001 - the session stays charged with the reservation; the answer stands
        if _aws_error_code(exc) is None:
            raise
        log["budget_settle_failed"] = _aws_error_code(exc)

    if result.state != "SUCCEEDED":
        raise ToolError("scan_limit_exceeded" if result.scan_limit else "query_failed")
    return {
        "columns": [{"name": name, "type": kind} for name, kind in compiled.columns],
        "rows": [list(row) for row in result.rows],
        "row_count": len(result.rows),
        "limit_reached": len(result.rows) == compiled.request["limit"],
        "serve_release_id": release_id,
        "evidence_id": EVIDENCE_PREFIX + result.query_id,
        "bytes_scanned": result.scanned_bytes,
        "sql": compiled.sql,
        "parameters": compiled.athena_parameters(),
    }


TOOLS = {"describe_dataset": _describe_dataset, "query_metric": _query_metric}


def _aws_error_code(exc: Exception) -> str | None:
    """The code of an AWS client error, the class name of a botocore connection or timeout error, and None
    for anything else (a bug, which the caller re-raises)."""
    response = getattr(exc, "response", None)
    if isinstance(response, dict) and isinstance(response.get("Error"), dict):
        return str(response["Error"].get("Code", "Unknown"))
    module = type(exc).__module__ or ""
    if module.startswith(("botocore", "urllib3")):
        return type(exc).__name__
    return None


def _unavailable(exc: Exception, log: dict, service: str) -> ToolError:
    code = _aws_error_code(exc)
    if code is None:
        raise exc
    log[f"{service}_error"] = code
    return ToolError("unavailable")
