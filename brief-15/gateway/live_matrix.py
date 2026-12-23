"""The decision matrix of the target `evidence` against the live gateway rl-data-tools (PLAN.md, A1). The owner runs it.

    python -m gateway.live_matrix --dry-run                  every row and what it should give; no AWS
    python -m gateway.live_matrix --profile NAME [--save]    the rows of the principal this profile signs as

The rows are gateway/tests/decision_matrix.yaml, and gateway/tests/matrix.py works out offline what each should give.
Rows of another principal are listed as not run; most of those roles exist only as names, or only a service may assume
them. The pattern is ../brief-14/tools/policy_matrix.py.

    response   ok | error:<code>       the function answered, so the policies let the call through
               denied:<kind>           the gateway refused: policy, schema, iam or other (triage_agent/gateway_client.py)
    decision   ALLOW | DENY            of the policy engine, read from the gateway's application log
               null                    the engine was not asked

The gateway must be in ENFORCE. In any other mode the run stops before the first call and says so: the mode belongs to
the whole gateway, so Brief 14's tools would be open too (PLAN.md, U1). Nothing here changes it.

The batch and the source of the rows need not exist: `unknown_batch` is an answer of the function and proves ALLOW as
well as a result does. So does `agent disabled`; with the switch off the run costs no Athena query.

Calls and log events are matched in time order, so nobody else may use the gateway meanwhile. The gateway and the log are
read as the profile `default` (claude-ro). The report is masked and holds no gateway ID. boto3 and the MCP packages are
imported where they are used: CI has none of them.
"""

from __future__ import annotations

import argparse
import asyncio
import itertools
import json
import re
import sys
import time
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from gateway.tests import matrix
from triage_agent.gateway_client import GATEWAY, POLICY, REGION, SCHEMA, Refused, call_tool, check_endpoint, connect, mask, mask_tree, reason

RESULTS = Path(__file__).resolve().parents[1] / "results" / "gateway"
READ_PROFILE = "default"
MODE = "ENFORCE"
LOG_GROUP = f"/aws/vendedlogs/bedrock-agentcore/gateway/APPLICATION_LOGS/{GATEWAY}"
DECISIONS = {"Policy evaluation completed": "ALLOW", "Policy evaluation denied request": "DENY"}
LOG_WAIT_S = 150
JSON_TYPES = {"string": str, "integer": int}
DENIED_BY_POLICY, DENIED_BY_SCHEMA = f"denied:{POLICY}", f"denied:{SCHEMA}"


class MatrixFailed(Exception):
    """The run could not be completed or compared. A row that differs is not this: that is a report."""


# --- what each row should give ------------------------------------------------------------------------


def never_seen(row: dict) -> bool:
    """A tool the target does not have, or an argument of another type. No gateway of the lab has been sent such a
    call, so it is not known whether the engine is asked or the gateway refuses it on its own."""
    types = matrix.ARGUMENTS.get(row["tool"])
    return types is None or any(type(value) is not JSON_TYPES[types[name]] for name, value in row["input"].items())


def expectation(row: dict) -> dict:
    """The responses and decisions that are right for this row in ENFORCE."""
    allowed, _ = matrix.decide(row)
    if allowed:
        unknown = "error:unknown_source" if "source" in row["input"] else "error:unknown_batch"
        return {"response": ["ok", unknown, "error:agent disabled"], "decision": ["ALLOW"]}
    if never_seen(row):
        return {"response": [DENIED_BY_POLICY, DENIED_BY_SCHEMA], "decision": ["DENY", None]}
    return {"response": [DENIED_BY_POLICY], "decision": ["DENY"]}


def plan_rows(principal: str | None = None) -> list[dict]:
    """Every row in the order of the file, with its expectation, or why it is not run."""
    planned = []
    for row in matrix.load():
        item = {key: row[key] for key in ("id", "principal", "tool", "input")}
        if principal in (None, row["principal"]):
            item["expected"] = expectation(row)
        else:
            item["not_run"] = f"the row is for {row['principal']}"
        planned.append(item)
    return planned


# --- the calls ------------------------------------------------------------------------------------------


async def call(client: Any, item: dict) -> dict:
    try:
        body = await call_tool(client, item["tool"], dict(item["input"]))
    except Refused as refused:
        return {"response": f"denied:{refused.kind}", "detail": str(refused)}
    return {"response": f"error:{body['error']}"} if "error" in body else {"response": "ok", "evidence_id": body["evidence_id"]}


# --- the decisions in the application log -----------------------------------------------------------------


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


def read_events(logs: Any, since: float, wanted: int, wait: float = LOG_WAIT_S, sleep: Callable[[float], None] = time.sleep) -> list[dict]:
    """The policy events since the time, asked for until there are as many as calls or the wait is over."""
    deadline = time.monotonic() + wait
    while True:
        query = logs.start_query(
            logGroupName=LOG_GROUP, startTime=int(since) - 5, endTime=int(time.time()) + 5,
            queryString="fields @timestamp, @message | filter @message like /Policy evaluation/ | sort @timestamp asc | limit 200",
        )
        while (result := logs.get_query_results(queryId=query["queryId"]))["status"] in ("Scheduled", "Running"):
            sleep(2)
        if result["status"] != "Complete":
            raise MatrixFailed(f"the log query ended as {result['status']}")
        events = parse_events([next(cell["value"] for cell in row if cell["field"] == "@message") for row in result["results"]])
        if len(events) >= wanted or time.monotonic() >= deadline:
            return events
        sleep(10)


def match(responses: list[str], events: list[dict]) -> list[dict | None]:
    """The event of each call, in time order.

    An answer of the function and a policy denial each have an event; that has been seen. Whether another refusal has
    one is not known, so for each such kind either every call has an event or none has. The number of events must fit
    exactly one of these readings, or the run fails: a guess could give a call the decision of its neighbour.
    """
    open_kinds = sorted({response for response in responses if response.startswith("denied:")} - {DENIED_BY_POLICY})
    readings = []
    for size in range(len(open_kinds) + 1):
        for silent in itertools.combinations(open_kinds, size):
            if sum(response not in silent for response in responses) == len(events):
                readings.append(silent)
    if len(readings) != 1:
        raise MatrixFailed(f"{len(responses)} calls and {len(events)} policy events in the log cannot be matched; did someone else use the gateway?")
    rest = iter(events)
    return [None if response in readings[0] else next(rest) for response in responses]


# --- the run ------------------------------------------------------------------------------------------------


def verdict(item: dict, observed: dict, event: dict | None) -> dict:
    """The row passes when the response, the decision and the caller are all as expected."""
    decision = event["decision"] if event else None
    role = re.compile(rf"arn:aws:sts::\d{{12}}:assumed-role/{re.escape(item['principal'])}(?:/[^/]+)?")
    caller_ok = event is None or bool(event["principal"] and role.fullmatch(event["principal"]))
    passed = observed["response"] in item["expected"]["response"] and decision in item["expected"]["decision"] and caller_ok
    return {**item, "observed": {**observed, **(event or {}), "decision": decision}, "passed": passed}


async def run(profile: str, planned: list[dict], endpoint: str, logs: Any, *, connection: Callable[..., Any] = connect,
              wait: float = LOG_WAIT_S) -> list[dict]:
    rows = [item for item in planned if "expected" in item]
    if not rows:
        raise MatrixFailed("the matrix has no row for this principal")
    started, observed = time.time(), []
    async with connection(endpoint, profile) as client:
        for item in rows:
            observed.append(await call(client, item))
    events = match([seen["response"] for seen in observed], read_events(logs, started, len(rows), wait))
    judged = {item["id"]: verdict(item, seen, event) for item, seen, event in zip(rows, observed, events, strict=True)}
    return [judged.get(item["id"], item) for item in planned]


def principal_of(arn: str) -> str:
    found = re.fullmatch(r"arn:aws:(?:sts::\d{12}:assumed-role/([\w+=,.@-]+)/.+|iam::\d{12}:user/(?:.+/)?([\w+=,.@-]+))", arn)
    if not found:
        raise MatrixFailed(f"cannot tell the principal from {mask(arn)}")
    return found.group(1) or found.group(2)


def lookup_gateway(control: Any) -> str:
    """The endpoint of the gateway rl-data-tools, or MatrixFailed unless it is in ENFORCE."""
    items, token = [], {}
    while True:
        page = control.list_gateways(**token)
        items += [item for item in page["items"] if item["name"] == GATEWAY]
        if not page.get("nextToken"):
            break
        token = {"nextToken": page["nextToken"]}
    if len(items) != 1:
        raise MatrixFailed(f"{len(items)} gateways are named {GATEWAY}, expected one")
    detail = control.get_gateway(gatewayIdentifier=items[0]["gatewayId"])
    mode = (detail.get("policyEngineConfiguration") or {}).get("mode", "NONE")
    if mode != MODE:
        raise MatrixFailed(f"the gateway {GATEWAY} is in mode {mode}, not {MODE}: the policies of Brief 14 are not enforced either. No call was made")
    return check_endpoint(detail["gatewayUrl"])


def report(principal: str, rows: list[dict], stamp: str) -> dict:
    ran = [row for row in rows if "expected" in row]
    return mask_tree({
        "check": f"decision matrix of the target evidence against the live gateway {GATEWAY}",
        "time": stamp,
        "principal": principal,
        "mode": MODE,
        "rows": rows,
        "summary": {"run": len(ran), "passed": sum(row["passed"] for row in ran), "not_run": len(rows) - len(ran)},
    })


def save(document: dict, results: Path = RESULTS) -> Path:
    """A file of its own per run: a later pass must not replace the record of a failure."""
    results.mkdir(parents=True, exist_ok=True)
    path = results / f"enforce-{document['principal']}-{document['time'].replace(':', '')}.json"
    with path.open("x", encoding="utf-8", newline="\n") as file:
        file.write(json.dumps(document, indent=2, ensure_ascii=False) + "\n")
    return path


def _words(values: list) -> str:
    return " or ".join("none" if value is None else value for value in values)


def live(profile: str) -> dict:
    import boto3

    caller = boto3.Session(profile_name=profile, region_name=REGION).client("sts").get_caller_identity()["Arn"]
    reader = boto3.Session(profile_name=READ_PROFILE, region_name=REGION)
    principal = principal_of(caller)
    endpoint = lookup_gateway(reader.client("bedrock-agentcore-control"))
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return report(principal, asyncio.run(run(profile, plan_rows(principal), endpoint, reader.client("logs"))), stamp)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    how = parser.add_mutually_exclusive_group(required=True)
    how.add_argument("--dry-run", action="store_true", help="print the rows and their expectations; no AWS")
    how.add_argument("--profile", help="the AWS profile that signs the calls; there is no default")
    parser.add_argument("--save", action="store_true", help="write the masked report to results/gateway/")
    args = parser.parse_args(argv)
    if args.dry_run:
        for item in plan_rows():
            expected = item["expected"]
            print(f"row {item['id']:>2}  {item['principal']:<21} {item['tool']:<21} "
                  f"decision {_words(expected['decision'])}, response {_words(expected['response'])}")
        return 0
    try:
        document = live(args.profile)
    except Exception as error:  # noqa: BLE001 - a traceback would print the account ID and the endpoint
        text = mask(str(error)) if isinstance(error, MatrixFailed) else reason(error)
        print(f"FAILED: {text}", file=sys.stderr)
        return 1
    for row in document["rows"]:
        if "expected" in row:
            seen, expected = row["observed"], row["expected"]
            print(f"row {row['id']:>2}  {'PASS' if row['passed'] else 'FAIL'}  observed {_words([seen['decision']])}, {seen['response']}"
                  + ("" if row["passed"] else f"  expected {_words(expected['decision'])}, {_words(expected['response'])}"))
    summary = document["summary"]
    print(f"{summary['passed']} of {summary['run']} rows as expected as {document['principal']}, mode {MODE}; "
          f"{summary['not_run']} rows of other principals not run")
    if args.save:
        print(f"saved results/gateway/{save(document).name}")
    return 0 if summary["passed"] == summary["run"] else 1


if __name__ == "__main__":
    sys.exit(main())
