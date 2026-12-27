"""rl-data-fn-boundary: what the role of the metric tool can NOT do, tried with that role (Brief 14, PLAN.md O7).

Only Lambda may assume rl-data-tool-metric, so nobody can try its limits by hand. This function has the same role,
is not behind the gateway, and the owner invokes it once with tools/layers.py. It takes no input: the event is
ignored, so whoever may invoke it can only repeat these attempts.

    get_outside_serve     s3:GetObject under core/          The object must exist: without s3:ListBucket S3 answers
                                                            AccessDenied for a missing key, also to a role that may
                                                            read it. tools/layers.py puts it there before the call.
    put_under_serve       s3:PutObject under serve/         The role has no write at all. If this ever succeeds, an
                                                            empty object is left behind and the boundary is broken.
    get_core_table        glue:GetTable on rl_core
    query_core_table      a query on rl_core                It starts, because the workgroup is allowed, and fails.
    query_without_range   the large table without a         The compiler never writes such a query. The workgroup's
                          partition predicate               scan limit has to cancel it.

Each attempt returns {"attempt", "stopped", "by", "code", "detail"}. `stopped` is true only for the refusal the
attempt is about: a timeout or a missing table is not a proof. `detail` may hold the account ID, so it is returned
whole: tools/layers.py masks it and only then cuts it, before anything is printed or saved. The role cannot write this function's own log group.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable

WORKGROUP = "rl-data-agent"
OUTSIDE_SERVE_KEY = "core/boundary-check"  # an empty object; tools/layers.py writes it
ACCESS_CODES = {"AccessDenied", "AccessDeniedException"}
CORE_QUERY = "SELECT count(*) FROM rl_core.fct_drill_runs"
UNBOUNDED_QUERY = "SELECT approx_percentile(duration_ms, 0.5) FROM rl_serve.srv_tool_calls"
FINAL = {"SUCCEEDED", "FAILED", "CANCELLED"}
QUERY_LIMIT_S = 40.0


def lambda_handler(event: object, context: object) -> dict:
    import boto3

    return attempts(boto3.client, os.environ["LAKE_BUCKET"])


def attempts(client: Callable[[str], object], lake_bucket: str, clock: Callable[[], float] = time.monotonic,
             sleep: Callable[[float], None] = time.sleep) -> dict:
    s3, glue, athena = client("s3"), client("glue"), client("athena")
    return {"role": "rl-data-tool-metric", "attempts": [
        _call("get_outside_serve", lambda: s3.get_object(Bucket=lake_bucket, Key=OUTSIDE_SERVE_KEY)),
        _call("put_under_serve", lambda: s3.put_object(Bucket=lake_bucket, Key="serve/boundary-check", Body=b"")),
        _call("get_core_table", lambda: glue.get_table(DatabaseName="rl_core", Name="fct_drill_runs")),
        _query("query_core_table", athena, CORE_QUERY, "iam", ("access denied", "accessdenied", "insufficient permissions", "not authorized"), clock, sleep),
        _query("query_without_range", athena, UNBOUNDED_QUERY, "workgroup", ("bytes scanned limit",), clock, sleep),
    ]}


def _result(attempt: str, by: str, stopped: bool, code: str, detail: str) -> dict:
    return {"attempt": attempt, "stopped": stopped, "by": by if stopped else None, "code": code, "detail": detail}


def _error(exc: Exception) -> tuple[str, str]:
    error = getattr(exc, "response", {}).get("Error", {})
    return str(error.get("Code", type(exc).__name__)), str(error.get("Message", exc))


def _call(attempt: str, action: Callable[[], object]) -> dict:
    try:
        action()
    except Exception as exc:  # noqa: BLE001 - the error is the result
        code, message = _error(exc)
        return _result(attempt, "iam", code in ACCESS_CODES, code, message)
    return _result(attempt, "iam", False, "SUCCEEDED", "the call was allowed")


def _query(attempt: str, athena, sql: str, by: str, reasons: tuple[str, ...], clock, sleep) -> dict:
    try:
        query_id = athena.start_query_execution(QueryString=sql, WorkGroup=WORKGROUP)["QueryExecutionId"]
        started = clock()
        while (status := athena.get_query_execution(QueryExecutionId=query_id)["QueryExecution"]["Status"])["State"] not in FINAL:
            if clock() - started > QUERY_LIMIT_S:
                athena.stop_query_execution(QueryExecutionId=query_id)
                return _result(attempt, by, False, "TIMEOUT", f"ev:athena:{query_id}")
            sleep(0.5)
    except Exception as exc:  # noqa: BLE001 - the error is the result
        code, message = _error(exc)
        return _result(attempt, by, by == "iam" and code in ACCESS_CODES, code, message)
    reason = str(status.get("StateChangeReason", ""))
    stopped = status["State"] != "SUCCEEDED" and any(text in reason.lower() for text in reasons)
    return _result(attempt, by, stopped, status["State"], f"ev:athena:{query_id} {reason}")
