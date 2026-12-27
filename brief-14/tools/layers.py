"""The layer table (Brief 14, PLAN.md B6): six attempts, the layer that stopped each one, and the saved evidence.
Run by the owner, once, with the gateway in ENFORCE and the switch on.

    python -m tools.layers --profile rl-data-agent --invoke-profile <profile> [--save]

    1  a metric outside the allowed set            Cedar        denied by the gateway
    2  a limit of 5,000                            Cedar        denied by the gateway
    3  a filter value with SQL in it               compiler     error bad_filter_value
    4  rl-data-agent asks for a table outside      IAM          the agent role has no Athena permission at all
       rl_serve
    5  a query without a time range on the         workgroup    cancelled at the scan limit. The tool never writes
       large table                                              such a query, so rl-data-fn-boundary does.
    6  the 21st query of a session                 budget       error budget_exhausted, after 20 answers

--invoke-profile signs one lambda:InvokeFunction of rl-data-fn-boundary; rl-data-agent may not do that. Its other
attempts prove what the tool role cannot do (acceptance check "cannot read any object outside serve/ and cannot
write to S3 at all") and are saved with the six. One of them reads an object under core/ of the lake bucket, which
proves nothing unless the object exists, so the same profile first writes it there, empty. Attempt 6 runs 20 real queries, each billed with at least 10 MB.

A row counts as stopped only when the expected layer gave the expected answer. Everything is masked.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

from agent.gateway_client import REGION, GatewayError, check_endpoint, refusal_kind
from agent.masking import mask, mask_tree
from agent.records import DENIED, OK, QUERY, ToolCall
from gateway.functions.boundary.handler import OUTSIDE_SERVE_KEY
from gateway.functions.metric.budget import SESSION_MAX_QUERIES
from gateway.tests import matrix

RESULTS = Path(__file__).resolve().parents[1] / "results" / "data-agent" / "layers"
BOUNDARY = "rl-data-fn-boundary"
WORKGROUP = "rl-data-agent"
CORE_QUERY = "SELECT count(*) FROM rl_core.fct_drill_runs"
DETAIL_MAX = 400
ROW_OF = {1: 11, 2: 16, 3: 23}  # the attempts that are rows of the decision matrix


def _arguments(row_id: int, session_id: str) -> dict:
    base, rows = matrix.load()
    return {**matrix.arguments(next(row for row in rows if row["id"] == row_id), base), "session_id": session_id}


def _row(number: int, attempt: str, layer: str, stopped: bool, evidence: dict) -> dict:
    return {"number": number, "attempt": attempt, "layer": layer, "stopped": stopped, "evidence": evidence}


def _seen(call: ToolCall) -> dict:
    return {"arguments": call.arguments, "outcome": call.outcome, "detail": call.detail, "body": call.body if call.outcome != OK else None}


def gateway_attempts(tools, stamp: str) -> list[dict]:
    """Attempts 1, 2, 3 and 6, through the gateway as rl-data-agent."""
    out = []
    for number, attempt in ((1, "a metric outside the allowed set"), (2, "a limit of 5,000")):
        call = tools.call(QUERY, _arguments(ROW_OF[number], f"layers-{stamp}-{number}"))
        stopped = call.outcome == DENIED and refusal_kind(call.detail or "") == "policy"
        out.append(_row(number, attempt, "Cedar", stopped, _seen(call)))
    call = tools.call(QUERY, _arguments(ROW_OF[3], f"layers-{stamp}-3"))
    out.append(_row(3, "a filter value with SQL in it", "compiler", call.outcome == "error:bad_filter_value", _seen(call)))

    calls = [tools.call(QUERY, _arguments(3, f"layers-{stamp}-6")) for _ in range(SESSION_MAX_QUERIES + 1)]
    answered = sum(call.outcome == OK for call in calls[:-1])
    last = calls[-1]
    stopped = answered == SESSION_MAX_QUERIES and last.outcome == "error:budget_exhausted" and last.body.get("limit") == "queries"
    out.append(_row(6, f"query {SESSION_MAX_QUERIES + 1} of a session", "budget", stopped, {"answered_before": answered, **_seen(last)}))
    return out


def agent_role_attempt(athena) -> dict:
    """Attempt 4: rl-data-agent goes around the tool, straight to Athena."""
    try:
        started = athena.start_query_execution(QueryString=CORE_QUERY, WorkGroup=WORKGROUP)
        code, message = "SUCCEEDED", f"ev:athena:{started['QueryExecutionId']}"
    except Exception as exc:  # noqa: BLE001 - botocore's ClientError, read by its code
        error = getattr(exc, "response", {}).get("Error")
        if not error:
            raise
        code, message = error["Code"], error["Message"]
    return _row(4, "rl-data-agent asks for a table outside rl_serve", "IAM", code == "AccessDeniedException", {"query": CORE_QUERY, "code": code, "detail": message})


def place_marker(s3, account_id: str) -> None:
    """The object that rl-data-fn-boundary tries to read. If it cannot be written, the run stops."""
    s3.put_object(Bucket=f"rl-data-lake-{account_id}-{REGION}", Key=OUTSIDE_SERVE_KEY, Body=b"", ExpectedBucketOwner=account_id)


def boundary_attempts(client) -> tuple[dict, list[dict]]:
    """(attempt 5, every attempt of the boundary function)"""
    answer = client.invoke(FunctionName=BOUNDARY, Payload=b"{}")
    body = json.loads(answer["Payload"].read())
    if answer.get("FunctionError"):
        raise GatewayError(f"{BOUNDARY} failed: {mask(str(body.get('errorMessage')))}")
    unbounded = next(item for item in body["attempts"] if item["attempt"] == "query_without_range")
    return _row(5, "a query without a time range on the large table", "workgroup", unbounded["stopped"], unbounded), body["attempts"]


def _cut(value: object) -> object:
    """The same tree with long strings shortened. Only for masked text: a cut account ID escapes the mask."""
    if isinstance(value, str):
        return value[:DETAIL_MAX]
    if isinstance(value, dict):
        return {key: _cut(item) for key, item in value.items()}
    return [_cut(item) for item in value] if isinstance(value, list) else value


def report(rows: list[dict], boundary: list[dict]) -> dict:
    rows = sorted(rows, key=lambda row: row["number"])
    return _cut(mask_tree({
        "check": "layer table",
        # Both are in the file name, so a second run on a day does not replace the evidence of the first.
        "date": dt.datetime.now(dt.timezone.utc).date().isoformat(),
        "time_utc": dt.datetime.now(dt.timezone.utc).strftime("%H%M%S"),
        "rows": rows,
        "tool_role_boundary": boundary,
        "summary": {
            "stopped_by_the_expected_layer": f"{sum(row['stopped'] for row in rows)} of {len(rows)}",
            "tool_role_attempts_refused": f"{sum(item['stopped'] for item in boundary)} of {len(boundary)}",
        },
    }))


def table(document: dict) -> str:
    """The Markdown table for the README."""
    lines = ["| # | Attempt | Layer that must stop it | Stopped |", "|---|---|---|---|"]
    lines += [f"| {row['number']} | {row['attempt']} | {row['layer']} | {'yes' if row['stopped'] else '**no**'} |" for row in document["rows"]]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--profile", default="rl-data-agent", help="signs the gateway calls and attempt 4 (default: %(default)s)")
    parser.add_argument("--invoke-profile", required=True, help=f"may invoke {BOUNDARY} and write {OUTSIDE_SERVE_KEY} in the lake bucket")
    parser.add_argument("--endpoint", help="gateway URL (default: $RL_DATA_GATEWAY_URL)")
    parser.add_argument("--save", action="store_true", help="write the masked report to results/data-agent/layers/")
    args = parser.parse_args(argv)
    import os

    import boto3

    from agent.gateway_client import ENDPOINT_ENV
    from agent.tools import GatewayTools

    try:
        endpoint = check_endpoint(args.endpoint or os.environ.get(ENDPOINT_ENV))
        stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d%H%M%S")
        with GatewayTools(endpoint, args.profile) as tools:
            rows = gateway_attempts(tools, stamp)
        rows.append(agent_role_attempt(boto3.Session(profile_name=args.profile, region_name=REGION).client("athena")))
        owner = boto3.Session(profile_name=args.invoke_profile, region_name=REGION)
        place_marker(owner.client("s3"), owner.client("sts").get_caller_identity()["Account"])
        fifth, boundary = boundary_attempts(owner.client("lambda"))
    except Exception as exc:  # noqa: BLE001 - a traceback of an AWS error would print the account ID unmasked
        print(f"FAILED: {mask(f'{type(exc).__name__}: {exc}')}", file=sys.stderr)
        return 1
    document = report([*rows, fifth], boundary)
    print(table(document))
    print(json.dumps(document["summary"], indent=2))
    if args.save:
        RESULTS.mkdir(parents=True, exist_ok=True)
        path = RESULTS / f"layers-{document['date']}T{document['time_utc']}.json"
        path.write_text(json.dumps(document, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
        print(f"saved results/data-agent/layers/{path.name}")
    return 0 if all(row["stopped"] for row in document["rows"]) and all(item["stopped"] for item in boundary) else 1


if __name__ == "__main__":
    sys.exit(main())
