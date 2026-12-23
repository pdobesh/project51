"""Run one compiled query in the workgroup rl-data-agent and read at most 50 typed rows.

    run(client, compiled, workgroup, database, ...) -> Result(query_id, state, scanned_bytes, rows)

The workgroup is enforced and has managed query results, so the call names no output location and the
tool role needs no result bucket (brief). The query text holds `?` only; the values go as
ExecutionParameters (semantic.compile.Compiled.athena_parameters).

Outcomes:
  SUCCEEDED   rows are read with GetQueryResults: the first row is the header, values come as text and are
              typed here from the columns the compiler declared. A value that does not have its declared
              type is a bug and raises.
  FAILED / CANCELLED   Outcome.state says which; `scan_limit` is True when the workgroup's per-query scan
              limit stopped the query. scanned_bytes is what Athena reports, and is billed.
  no final state within the time limit: the query is stopped and state is TIMEOUT.

This module raises for anything unexpected (an AWS error, a malformed response); the handler turns AWS
errors into `unavailable`. It imports nothing from boto3: the client is passed in.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

from semantic.compile import Compiled

FINAL = {"SUCCEEDED", "FAILED", "CANCELLED"}
POLL_SECONDS = (0.2, 0.3, 0.5, 0.5, 1.0)  # then 1.0 for the rest
TIME_LIMIT_SECONDS = 20.0  # the function's timeout is 30 seconds
SCAN_LIMIT_TEXT = "bytes scanned limit"  # in Athena's reason when the workgroup limit cancels a query


@dataclass(frozen=True)
class Result:
    query_id: str
    state: str  # SUCCEEDED, FAILED, CANCELLED or TIMEOUT
    scanned_bytes: int
    scan_limit: bool = False
    rows: tuple[tuple, ...] = ()


def typed(value: str | None, kind: str):
    """One value of a result, from Athena's text form."""
    if value is None:
        return None
    if kind == "integer":
        return int(value)
    if kind == "double":
        return float(value)
    if kind == "number":
        return int(value) if value.lstrip("-").isdigit() else float(value)
    if kind == "boolean":
        if value not in ("true", "false"):
            raise ValueError(f"not a boolean: {value!r}")
        return value == "true"
    if kind in ("string", "date"):
        return value
    raise ValueError(f"no rule for the type {kind!r}")


def run(
    client,
    compiled: Compiled,
    *,
    workgroup: str,
    database: str,
    max_rows: int,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> Result:
    if compiled.dialect != "athena":
        raise ValueError("compile with dialect='athena' to run on Athena")
    arguments = {"QueryString": compiled.sql, "WorkGroup": workgroup, "QueryExecutionContext": {"Database": database}}
    if compiled.parameters:
        arguments["ExecutionParameters"] = compiled.athena_parameters()
    query_id = client.start_query_execution(**arguments)["QueryExecutionId"]

    started, attempt = clock(), 0
    while True:
        execution = client.get_query_execution(QueryExecutionId=query_id)["QueryExecution"]
        state = execution["Status"]["State"]
        if state in FINAL:
            break
        if clock() - started >= TIME_LIMIT_SECONDS:
            client.stop_query_execution(QueryExecutionId=query_id)
            return Result(query_id, "TIMEOUT", int(execution.get("Statistics", {}).get("DataScannedInBytes", 0)))
        sleep(POLL_SECONDS[min(attempt, len(POLL_SECONDS) - 1)])
        attempt += 1

    scanned = int(execution.get("Statistics", {}).get("DataScannedInBytes", 0))
    if state != "SUCCEEDED":
        reason = str(execution["Status"].get("StateChangeReason", "")).lower()
        return Result(query_id, state, scanned, scan_limit=SCAN_LIMIT_TEXT in reason)

    response = client.get_query_results(QueryExecutionId=query_id, MaxResults=max_rows + 1)  # the header and the rows
    raw = response["ResultSet"]["Rows"]
    header = [cell.get("VarCharValue") for cell in raw[0]["Data"]] if raw else []
    names = [name for name, _ in compiled.columns]
    if header != names:
        raise ValueError(f"the result has the columns {header}, the compiler declared {names}")
    rows = tuple(
        tuple(typed(cell.get("VarCharValue"), kind) for cell, (_, kind) in zip(row["Data"], compiled.columns, strict=True))
        for row in raw[1 : max_rows + 1]
    )
    return Result(query_id, state, scanned, rows=rows)
