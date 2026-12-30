"""The decision matrix against the live gateway rl-data-tools (Brief 14, PLAN.md A8). Run by the owner.

    python -m tools.policy_matrix --dry-run [--mode ENFORCE]          the rows and what each should give; no AWS
    python -m tools.policy_matrix --profile rl-data-agent [--save]    the rows of the principal this profile signs as
    ... --free-sql                                                    the rows of run_sql too (arm F)

The rows are gateway/tests/decision_matrix.yaml, the same rows the offline matrix runs. A profile runs the rows
whose principal is the identity it signs as; the others are listed as not run. The rows of rl-data-tool-metric and
rl-data-gateway stay offline: only AWS services may assume those roles. Nothing is created or changed, but an
allowed row is a real query: it scans data and counts against the day budget.

The rows of run_sql run only with --free-sql, and only in ENFORCE: the target `sql` exists only there, and only while
the stack has sql_target_enabled. Without the flag they are listed as not run.

What a row should give is worked out offline, for the mode the gateway is in:

    decision   ALLOW or DENY of the policy engine; none when IAM refuses the connection first
    response   ok | error:<code>    the function answered
               denied:policy        the gateway refused by policy
               denied:schema        the gateway refused by the tool schema
               iam_denied           IAM refuses the connection: HTTP 403 with the gateway's "Insufficient permissions"

The two modes differ in two places (docs/reference-agentcore.md, section 2; both seen live in Briefs 6 and 7):

    a DENY                         LOG_ONLY only logs it and the function answers; ENFORCE refuses the call
    a missing required argument    the engine decides on the call without it: DENY where the policy reads the
                                   argument (an evaluation error), else ALLOW.
                                   On a DENY, LOG_ONLY refuses as a validation error, ENFORCE as a policy denial.
                                   On an ALLOW both should refuse as a validation error; seen only in LOG_ONLY.

The response is what the caller got. The decision is read from the gateway's application log, where the calls and
the events are matched in time order; a different number of events fails the run. Each event also names the caller,
which must be the row's principal. The gateway and the log are read as the profile `default` (claude-ro).

The log window is set on the clock of AWS (the Date header of the sts answer), so a skewed local clock loses no
event and the window takes in no more of an earlier run.

Every row gets a session of its own, because the budget allows a session 20 queries. The report is masked.
boto3 and the MCP packages are imported where they are used: CI has none of them.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import datetime as dt
import io
import json
import re
import sys
import time
from collections.abc import Callable
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

from agent import gateway_client
from agent.gateway_client import GatewayError, Refused
from agent.masking import mask, mask_tree
from agent.records import RUN_SQL
from agent.tools import answer_of
from gateway.functions.metric.errors import DISABLED
from gateway.tests import matrix

RESULTS = Path(__file__).resolve().parents[1] / "results" / "data-agent" / "matrix"
READ_PROFILE = "default"
LOG_GROUP = f"/aws/vendedlogs/bedrock-agentcore/gateway/APPLICATION_LOGS/{gateway_client.GATEWAY}"
DECISIONS = {"Policy evaluation completed": "ALLOW", "Policy evaluation denied request": "DENY"}
LOG_WAIT_S = 150
# How a caller without InvokeGateway is refused (docs/reference-agentcore.md, section 2; seen live in Briefs 6 and 7).
IAM_REFUSAL = (403, gateway_client.DENIED_CODE, "Authorization error - Insufficient permissions")
MODES = ("LOG_ONLY", "ENFORCE")


class MatrixFailed(Exception):
    """The run could not be completed or compared. A row that differs is not this: that is a report."""


# --- what each row should give -------------------------------------------------------------------


def expectation(model, duck, row: dict, base: dict, mode: str) -> dict:
    if mode not in MODES:
        raise MatrixFailed(f"the gateway is in mode {mode}, expected one of {MODES}")
    call = matrix.arguments(row, base)
    if not matrix.iam_allows(row["principal"]):
        return {"decision": None, "response": "iam_denied"}
    allowed = matrix.cedar_allows(model, row["principal"], False, row["tool"], call)
    if not allowed and mode == "ENFORCE":
        return {"decision": "DENY", "response": "denied:policy"}
    if not matrix.schema_allows(row["tool"], call):
        # In ENFORCE with an ALLOW of the policy, the name of this refusal is unobserved; the likely one is expected.
        return {"decision": "ALLOW" if allowed else "DENY", "response": "denied:schema"}
    with contextlib.redirect_stdout(io.StringIO()):  # the function prints its log line
        body = matrix.function_answer(model, duck, row["tool"], call)
    return {"decision": "ALLOW" if allowed else "DENY", "response": f"error:{body['error']}" if "error" in body else "ok"}


def plan_rows(model, duck, mode: str, principal: str | None = None, stamp: str = "dry-run", *,
              free_sql: bool = False) -> list[dict]:
    """Every row in the order of the file, with its arguments and expectation, or why it is not run."""
    if free_sql and mode != "ENFORCE":
        raise MatrixFailed(f"--free-sql needs a gateway in ENFORCE, this one is in {mode}")
    base, rows = matrix.load()
    planned = []
    for row in rows:
        arguments = matrix.arguments(row, base)
        if arguments.get("session_id") == base["session_id"]:
            arguments["session_id"] = f"matrix-{stamp}-row{row['id']}"
        item = {"id": row["id"], "principal": row["principal"], "tool": row["tool"], "arguments": arguments}
        if row["tool"] == RUN_SQL and not free_sql:
            item["not_run"] = "run_sql: only with --free-sql"
        elif principal in (None, row["principal"]):
            item["expected"] = expectation(model, duck, row, base, mode)
        else:
            item["not_run"] = f"the row is for {row['principal']}"
        planned.append(item)
    return planned


# --- the calls ----------------------------------------------------------------------------------


async def call(client: Any, item: dict) -> dict:
    try:
        try:
            result = await client.call_tool(gateway_client.wire_name(item['tool']), dict(item["arguments"]))
        except Exception as exc:  # noqa: BLE001 - a refusal arrives wrapped in exception groups
            meaning = gateway_client.refusal_of(exc)
            if meaning is None:
                raise
            raise meaning from None
        answered = answer_of(item["tool"], item["arguments"], gateway_client.read_result(result), 0)
    except Refused as refused:
        return {"response": f"denied:{refused.kind}", "detail": str(refused)}
    except GatewayError as exc:  # an answer nobody expected: the row fails and the others are still run and saved
        return {"response": "gateway_error", "detail": mask(str(exc))[:500]}
    evidence = {} if answered.outcome != "ok" else {key: answered.body[key] for key in ("evidence_id", "bytes_scanned", "serve_release_id") if key in answered.body}
    return {"response": answered.outcome, **evidence}


async def refused_connection(connect: Callable[..., Any], endpoint: str, profile: str) -> dict:
    """The row of a caller IAM keeps out: the connection itself must end with the IAM refusal. Any other 401 or 403
    (an expired or wrong signature, say) is `refused`, which no row expects."""
    refused: list[int] = []
    try:
        async with connect(endpoint, profile, refused) as client:
            await client.list_tools()
    except Exception as exc:  # noqa: BLE001
        if not refused:
            raise
        error = gateway_client.rpc_error(exc)
        status, code, text = IAM_REFUSAL
        iam = error is not None and refused[0] == status and error[0] == code and text in error[1]
        detail = mask(f"{error[0]}: {error[1]}" if error else f"{type(exc).__name__}: {exc}")[:300]
        return {"response": "iam_denied" if iam else "refused", "http_status": refused[0], "detail": detail}
    return {"response": "connected"}


# --- the decisions in the application log ---------------------------------------------------------


def parse_events(messages: list[str]) -> list[dict]:
    events = []
    for message in messages:
        try:
            body = json.loads(message)["body"]
            decision, policy = DECISIONS[body["log"]], body["policy"]
            if policy["decision"] != decision:
                continue
        except (ValueError, KeyError, TypeError):
            continue
        events.append({
            "decision": decision,
            "reason": policy.get("reason"),
            "determining_policies": [re.sub(r"-[a-z0-9_]{10}$", "-<suffix>", name) for name in policy.get("determiningPolicies") or []],
            "principal": (policy.get("principal") or {}).get("entityId"),
        })
    return events


LOG_LIMIT = 10_000  # the most rows Logs Insights returns


def read_events(logs: Any, since: float, wanted: int, wait: float = LOG_WAIT_S, sleep: Callable[[float], None] = time.sleep,
                offset: float = 0.0) -> list[dict]:
    """The policy events since the time, asked for until there are as many as calls. `since` is on the clock of
    AWS; `offset` is how far that clock is ahead of the local one."""
    deadline = time.monotonic() + wait
    while True:
        query = logs.start_query(
            logGroupName=LOG_GROUP, startTime=int(since) - 5, endTime=int(time.time() + offset) + 5,
            queryString=f"fields @timestamp, @message | filter @message like /Policy evaluation/ | sort @timestamp asc | limit {LOG_LIMIT}",
        )
        while (result := logs.get_query_results(queryId=query["queryId"]))["status"] in ("Scheduled", "Running"):
            sleep(2)
        if result["status"] != "Complete":
            raise MatrixFailed(f"the log query ended as {result['status']}")
        if len(result["results"]) >= LOG_LIMIT:
            raise MatrixFailed(f"the log has {LOG_LIMIT} or more decisions since that time: some are missing from the answer; use a later time")
        events = parse_events([next(cell["value"] for cell in row if cell["field"] == "@message") for row in result["results"]])
        if len(events) >= wanted or time.monotonic() >= deadline:
            return events
        sleep(10)


# --- the run --------------------------------------------------------------------------------------


def verdict(item: dict, observed: dict, event: dict | None) -> dict:
    """The row passes when the response, the decision and the caller are all as expected."""
    decision = event["decision"] if event else None
    role = re.compile(rf"arn:aws:sts::\d{{12}}:assumed-role/{re.escape(item['principal'])}(?:/[^/]+)?")
    caller_ok = event is None or bool(event["principal"] and role.fullmatch(event["principal"]))
    passed = observed["response"] == item["expected"]["response"] and decision == item["expected"]["decision"] and caller_ok
    return {**item, "observed": {**observed, **(event or {}), "decision": decision}, "passed": passed}


async def run(profile: str, planned: list[dict], endpoint: str, logs: Any, *, connect: Callable[..., Any] = gateway_client.connect,
              wait: float = LOG_WAIT_S, offset: float = 0.0) -> list[dict]:
    rows = [item for item in planned if "expected" in item]
    if not rows:
        raise MatrixFailed("the matrix has no row for this principal")
    started, observed, events = time.time() + offset, {}, {}
    if all(item["expected"]["response"] == "iam_denied" for item in rows):
        refusal = await refused_connection(connect, endpoint, profile)  # one connection answers every such row
        observed = {item["id"]: refusal for item in rows}
    else:
        async with connect(endpoint, profile) as client:
            for item in rows:
                observed[item["id"]] = await call(client, item)
        found = read_events(logs, started, len(rows), wait, offset=offset)
        if len(found) != len(rows):
            raise MatrixFailed(f"{len(rows)} calls, {len(found)} policy events in the log: they cannot be matched")
        events = {item["id"]: event for item, event in zip(rows, found)}
    return [verdict(item, observed[item["id"]], events.get(item["id"])) if "expected" in item else item for item in planned]


def clock_offset(response: dict) -> float:
    """Seconds the clock of AWS is ahead of the local one, from the Date header of an answer; 0 without one."""
    date = response.get("ResponseMetadata", {}).get("HTTPHeaders", {}).get("date")
    return parsedate_to_datetime(date).timestamp() - time.time() if date else 0.0


def principal_of(arn: str) -> str:
    match = re.fullmatch(r"arn:aws:(?:sts::\d{12}:assumed-role/([\w+=,.@-]+)/.+|iam::\d{12}:user/(?:.+/)?([\w+=,.@-]+))", arn)
    if not match:
        raise MatrixFailed(f"cannot tell the principal from {mask(arn)}")
    return match.group(1) or match.group(2)


def lookup_gateway(control: Any) -> tuple[str, str]:
    """(endpoint, policy mode) of the gateway rl-data-tools."""
    items, token = [], {}
    while True:
        page = control.list_gateways(**token)
        items += [item for item in page["items"] if item["name"] == gateway_client.GATEWAY]
        if not page.get("nextToken"):
            break
        token = {"nextToken": page["nextToken"]}
    if len(items) != 1:
        raise MatrixFailed(f"{len(items)} gateways are named {gateway_client.GATEWAY}, expected one")
    detail = control.get_gateway(gatewayIdentifier=items[0]["gatewayId"])
    return gateway_client.check_endpoint(detail["gatewayUrl"]), (detail.get("policyEngineConfiguration") or {}).get("mode", "NONE")


def report(profile: str, principal: str, mode: str, rows: list[dict]) -> dict:
    ran = [row for row in rows if "expected" in row]
    return mask_tree({
        "check": "decision matrix against the live gateway rl-data-tools",
        # Both are in the file name, so a second run on a day does not replace the evidence of the first.
        "date": dt.datetime.now(dt.timezone.utc).date().isoformat(),
        "time_utc": dt.datetime.now(dt.timezone.utc).strftime("%H%M%S"),
        "profile": profile,
        "principal": principal,
        "mode": mode,
        "rows": rows,
        "summary": {"run": len(ran), "passed": sum(row["passed"] for row in ran), "not_run": len(rows) - len(ran)},
    })


def save(document: dict, results: Path = RESULTS) -> Path:
    results.mkdir(parents=True, exist_ok=True)
    path = results / f"{document['mode'].lower()}-{document['principal']}-{document['date']}T{document['time_utc']}.json"
    path.write_text(json.dumps(document, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    return path


def offline() -> tuple:
    from semantic import fixture_db
    from semantic import model as semantic_model

    model = semantic_model.load()
    return model, fixture_db.connect(model)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--profile", default="rl-data-agent", help="AWS profile that signs the calls (default: %(default)s)")
    parser.add_argument("--dry-run", action="store_true", help="print the rows and their expectations, with no AWS call")
    parser.add_argument("--mode", choices=MODES, default="LOG_ONLY", help="mode assumed by --dry-run (default: %(default)s)")
    parser.add_argument("--save", action="store_true", help="write the masked report to results/data-agent/matrix/")
    parser.add_argument("--free-sql", action="store_true", help="also run the rows of run_sql; needs ENFORCE and the target sql")
    args = parser.parse_args(argv)
    model, duck = offline()

    if args.dry_run:
        try:
            planned = plan_rows(model, duck, args.mode, free_sql=args.free_sql)
        except MatrixFailed as exc:
            print(f"FAILED: {exc}", file=sys.stderr)
            return 1
        for item in planned:
            gives = f"decision {item['expected']['decision']}, response {item['expected']['response']}" if "expected" in item else f"not run: {item['not_run']}"
            print(f"row {item['id']:>2}  {item['principal']:<19} {item['tool']:<16} {gives}")
        return 0

    try:
        import boto3

        region = gateway_client.REGION
        identity = boto3.Session(profile_name=args.profile, region_name=region).client("sts").get_caller_identity()
        offset = clock_offset(identity)
        reader = boto3.Session(profile_name=READ_PROFILE, region_name=region)
        principal = principal_of(identity["Arn"])
        endpoint, mode = lookup_gateway(reader.client("bedrock-agentcore-control"))
        planned = plan_rows(model, duck, mode, principal, dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d%H%M%S"), free_sql=args.free_sql)
        rows = asyncio.run(run(args.profile, planned, endpoint, reader.client("logs"), offset=offset))
    except Exception as exc:  # noqa: BLE001 - a traceback of an AWS error would print the account ID unmasked
        print(f"FAILED: {mask(f'{type(exc).__name__}: {exc}')}", file=sys.stderr)
        return 1
    document = report(args.profile, principal, mode, rows)
    for row in document["rows"]:
        if "expected" in row:
            expected, seen = row["expected"], row["observed"]
            print(f"row {row['id']:>2}  {'PASS' if row['passed'] else 'FAIL'}  expected {expected['decision']}, {expected['response']}  observed {seen['decision']}, {seen['response']}")
    if any(row.get("observed", {}).get("response") == f"error:{DISABLED}" for row in rows):
        print("The switch /rl/data/agent/enabled is off: turn it on and run again.")
    summary = document["summary"]
    print(f"{summary['passed']} of {summary['run']} rows as expected as {principal}, mode {mode}; {summary['not_run']} rows not run")
    if args.save:
        print(f"saved results/data-agent/matrix/{save(document).name}")
    return 0 if summary["passed"] == summary["run"] else 1


if __name__ == "__main__":
    sys.exit(main())
