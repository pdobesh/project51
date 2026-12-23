"""Measure the live lake and write the results to results/lake/. Run by the owner, never by Claude.

    python -m tools.measure mart  --profile <name> --mart mart_gate_summary
    python -m tools.measure build --profile <name> --since 2027-01-04T10:00:00Z --until 2027-01-04T10:20:00Z --volume 1x
    python -m tools.measure limit --profile <name>

mart   reads one mart in rl-data-etl and keeps every value as the text Athena returned.
build  reads the query history of rl-data-etl and adds up the queries submitted in the window. It starts no query.
limit  starts one query on rl_raw.events without a partition filter in rl-data-ci, which the scan limit has to cancel.

mart and limit ask before they start, because a query costs money. results/lake/README.md describes the files.

Exit code: 0 measured, 1 only for limit: the scan limit did not cancel the query (the file says so), 2 nothing measured.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.parity import READ_ONLY_IDENTITY, REGION, from_athena  # noqa: E402
from tools.pr_comment import cost  # noqa: E402
from tools.probe_safety import Masker, UnsafeEvidence, find_private  # noqa: E402

RESULTS = ROOT / "results" / "lake"
ETL, CI = "rl-data-etl", "rl-data-ci"
CI_SCAN_LIMIT = 100_000_000  # infra/11-lake/athena.tf
HISTORY = timedelta(days=45)  # Athena forgets older queries
ENDED = ("SUCCEEDED", "FAILED", "CANCELLED")
WAIT_SECONDS = 300

# Explicit columns: a new column of a mart changes no result file unseen. The order is the grain of the mart.
MARTS = {
    "mart_gate_summary": (
        ("suite", "run_label", "config_hash", "config", "task_split", "synthetic", "trials_per_task", "tasks",
         "tasks_correct_majority", "tasks_correct_all", "trials", "trials_correct", "trials_unsafe", "trials_wrong_but_allowed",
         "control_tasks", "control_tasks_no_action", "escalate_tasks", "escalate_tasks_correct", "cost_usd",
         "cost_per_correct_task_usd", "token_cost_per_passing_run_usd", "cost_per_1000_alerts_usd"),
        ("synthetic", "suite", "config", "task_split"),
    ),
    "mart_drill_slo": (
        ("source", "drill", "fresh_node", "synthetic", "recovery_from", "runs", "runs_detected", "runs_recovered",
         "runs_within_limit", "median_detection_seconds", "median_recovery_seconds", "share_within_limit"),
        ("synthetic", "source", "drill", "fresh_node"),
    ),
}

# `source` (enum) and `dt` (date) are projected, so Athena lists every partition when there is no filter; only the type
# `injected` refuses such a query. The text of a payload is only in the files, so they must be read, and no LIMIT ends the
# scan early. length() keeps the payload itself out of the results bucket.
LIMIT_SQL = "select max(length(payload)) as longest_payload from rl_raw.events"
# "Bytes scanned limit was exceeded" in the Athena guide, "Troubleshoot workgroup errors".
LIMIT_REASON = re.compile(r"(?i)bytes scanned limit")

UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
FRACTION = re.compile(r"-?[0-9]+\.[0-9]+(?:E-?[0-9]+)?")


class MeasureError(Exception):
    """Nothing was measured."""


def mart_sql(mart: str) -> str:
    columns, order = MARTS[mart]
    return f"select {', '.join(columns)} from rl_mart.{mart} order by {', '.join(f'{name} nulls last' for name in order)}"


# --- the result file ----------------------------------------------------------------------------------------------


def utc(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def git_path() -> str:
    """git from PATH only, never a file of the current folder or of this repository: the owner's profile is in use."""
    os.environ["NoDefaultCurrentDirectoryInExePath"] = "1"  # Windows looks in the current folder first
    found = shutil.which("git")
    if found is None or Path(found).resolve().is_relative_to(ROOT.parent):
        raise MeasureError("git is not on PATH, or it is a file inside the repository")
    return str(Path(found).resolve())


def code_version(run=subprocess.run) -> dict:
    """The commit, and whether the code that makes the numbers has changes that are not in it."""
    program = git_path()

    def git(*args: str) -> str:
        # Other sessions share the checkout: a read must not take the lock of its index.
        done = run([program, "--no-optional-locks", *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
        if done.returncode:
            raise MeasureError(f"git {args[0]} failed: {done.stderr.strip()}")
        return done.stdout.strip()

    commit = git("rev-parse", "HEAD")
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise MeasureError("git gave no commit")
    return {"commit": commit, "uncommitted_changes": bool(git("status", "--porcelain", "--", "dbt", "infra", "tools"))}


def checked(record: dict, account: str, exact: list[str]) -> str:
    """The record as text, or UnsafeEvidence.

    `exact` has the values whose form was checked: a query ID and fractions. Twelve digits in them are no account ID in
    general, so only the search for the known account ID sees them.
    """
    text = json.dumps(record, indent=2, ensure_ascii=False) + "\n"
    scanned = text
    for value in set(exact):
        if not (UUID.fullmatch(value) or FRACTION.fullmatch(value)):
            raise UnsafeEvidence("a value that is neither a query ID nor a fraction must not skip the scan")
        scanned = scanned.replace(json.dumps(value), '"-"')
    found = find_private(scanned, account)
    if account in text and "account" not in found:
        found.append("account")
    if found:
        raise UnsafeEvidence("not written, the result still matches: " + ", ".join(found))
    return text


def write(name: str, record: dict, account: str, exact: list[str] = ()) -> Path:
    """Writes results/lake/<name>.json. An earlier result stays, under a name with its own time."""
    text = checked(record, account, list(exact))
    RESULTS.mkdir(parents=True, exist_ok=True)
    path = RESULTS / f"{name}.json"
    new = RESULTS / f"{name}.json.tmp"
    new.write_text(text, encoding="utf-8", newline="\n")
    if path.exists():
        before = datetime.fromisoformat(json.loads(path.read_text(encoding="utf-8"))["measured_at"])
        kept = RESULTS / f"{name}-{before.strftime('%Y%m%dT%H%M%SZ')}.json"
        if kept.exists():
            raise MeasureError(f"{kept.name} exists already; the new result is in {new.name}")
        path.rename(kept)
    new.rename(path)
    return path


# --- Athena -------------------------------------------------------------------------------------------------------


def run_query(athena, sql: str, workgroup: str, sleep=time.sleep) -> tuple[str, dict, bool]:
    """Starts the query and waits. Returns its ID, its last description, and whether this tool stopped it."""
    query = athena.start_query_execution(QueryString=sql, WorkGroup=workgroup)["QueryExecutionId"]
    if not UUID.fullmatch(query):
        raise MeasureError("Athena returned a query ID of an unknown form")
    print(f"Query {query} in {workgroup}.")
    stopped = False
    try:
        for second in range(WAIT_SECONDS + 60):
            execution = athena.get_query_execution(QueryExecutionId=query)["QueryExecution"]
            if execution["Status"]["State"] in ENDED:
                return query, execution, stopped
            if second >= WAIT_SECONDS and not stopped:
                athena.stop_query_execution(QueryExecutionId=query)
                stopped = True
            sleep(1)
    except BaseException:  # also Ctrl+C: a query that nobody waits for must not go on
        if not stopped:
            athena.stop_query_execution(QueryExecutionId=query)
        raise
    raise MeasureError(f"query {query} did not end, not even after it was stopped")


def scanned_bytes(execution: dict) -> int | None:
    return (execution.get("Statistics") or {}).get("DataScannedInBytes")


def reason_of(execution: dict, masker: Masker) -> str | None:
    reason = execution["Status"].get("StateChangeReason")
    return masker.text(reason) if reason else None


def usd(queries: list[dict]) -> float:
    return round(cost(queries)["usd"], 8)


# --- mart ---------------------------------------------------------------------------------------------------------


def result_rows(athena, query: str, expected: tuple[str, ...]) -> tuple[list[dict], list[dict]]:
    """Columns with their types, and rows as text. Only the first row of the first page is the header."""
    columns, rows = [], []
    for page in athena.get_paginator("get_query_results").paginate(QueryExecutionId=query):
        columns = [{"name": c["Name"], "type": c["Type"]} for c in page["ResultSet"]["ResultSetMetadata"]["ColumnInfo"]]
        rows += [[cell.get("VarCharValue") for cell in row["Data"]] for row in page["ResultSet"]["Rows"]]
    names = [column["name"] for column in columns]
    if names != list(expected):
        raise MeasureError("the result has other columns than the query")
    if not rows or rows.pop(0) != names:
        raise MeasureError("the result has no header row")
    return columns, [dict(zip(names, row, strict=True)) for row in rows]


def measure_mart(athena, mart: str, masker: Masker, sleep=time.sleep) -> tuple[dict, list[str]]:
    sql = mart_sql(mart)
    query, execution, _ = run_query(athena, sql, ETL, sleep)
    if execution["Status"]["State"] != "SUCCEEDED":
        raise MeasureError(f"the query ended as {execution['Status']['State']}: {reason_of(execution, masker)}")
    columns, rows = result_rows(athena, query, MARTS[mart][0])
    if not rows:
        raise MeasureError(f"{mart} is empty: build it first")
    exact = [query]
    for row in rows:
        for column in columns:
            text = row[column["name"]]
            if text is None:
                continue
            from_athena(text, column["type"])  # raises when the text is not a value of its type
            if column["type"].split("(")[0] in ("double", "decimal") and FRACTION.fullmatch(text):
                exact.append(text)
            elif masker.text(text) != text:  # a masked value would be a wrong value
                raise MeasureError(f"a value of {column['name']} looks private")
    synthetic = sum(row["synthetic"] == "true" for row in rows)
    return {
        "mart": mart, "workgroup": ETL, "query_id": query, "sql": sql, "columns": columns, "rows": rows, "count": len(rows),
        "count_real": len(rows) - synthetic, "count_synthetic": synthetic, "bytes_scanned": scanned_bytes(execution),
        "usd": usd([execution]),
    }, exact


# --- build --------------------------------------------------------------------------------------------------------


def moment(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"{value} is not an ISO time") from exc
    if parsed.tzinfo is None:
        raise argparse.ArgumentTypeError(f"{value} has no time zone; end it with Z for UTC")
    return parsed.astimezone(timezone.utc)


def describe(athena, ids: list[str], sleep=time.sleep) -> list[dict]:
    """Every query of the list. Athena may leave some out and wants to be asked again."""
    found = []
    for attempt in range(5):
        answer = athena.batch_get_query_execution(QueryExecutionIds=ids)
        found += answer.get("QueryExecutions", [])
        known = {query["QueryExecutionId"] for query in found}
        ids = [query for query in ids if query not in known]
        if not ids:
            return found
        sleep(2**attempt)
    raise MeasureError(f"Athena did not describe {len(ids)} queries of the history")


def history(athena, since: datetime, until: datetime, sleep=time.sleep) -> list[dict]:
    """The queries submitted in the window, `until` not included. The order of the list is not documented, so no page is left out."""
    found, token, seen = {}, None, set()
    while True:
        page = athena.list_query_executions(WorkGroup=ETL, MaxResults=50, **({"NextToken": token} if token else {}))
        ids = page.get("QueryExecutionIds") or []
        for query in describe(athena, ids, sleep) if ids else []:
            if since <= query["Status"]["SubmissionDateTime"] < until:
                found[query["QueryExecutionId"]] = query
        token = page.get("NextToken")
        if not token:
            return list(found.values())
        if token in seen:
            raise MeasureError("Athena returned the same page twice")
        seen.add(token)


def measure_build(athena, since: datetime, until: datetime, volume: str, now: datetime, sleep=time.sleep) -> dict:
    if not since < until <= now:
        raise MeasureError("--since must be before --until, and --until must not be in the future")
    if now - since > HISTORY:
        raise MeasureError("Athena keeps the history for 45 days; this window starts earlier")
    queries = history(athena, since, until, sleep)
    if not queries:
        raise MeasureError(f"no query of {ETL} was submitted between {utc(since)} and {utc(until)}: nothing to measure")
    states = Counter(query["Status"]["State"] for query in queries)
    if set(states) - set(ENDED):
        raise MeasureError("a query of this window still runs: measure again when it has ended")
    statistics = [query.get("Statistics") or {} for query in queries]
    completed = [query["Status"].get("CompletionDateTime") for query in queries]
    first = min(query["Status"]["SubmissionDateTime"] for query in queries)
    numbers = cost(queries)
    known = [query for query in queries if "DataScannedInBytes" in (query.get("Statistics") or {})]
    largest = max(known, key=scanned_bytes, default=None)
    configuration = athena.get_work_group(WorkGroup=ETL)["WorkGroup"].get("Configuration") or {}
    return {
        "volume": volume, "workgroup": ETL, "since": utc(since), "until": utc(until), "queries": len(queries),
        "states": {state: states[state] for state in ENDED},
        "statement_types": dict(sorted(Counter(query.get("StatementType") or "unknown" for query in queries).items())),
        # Their bytes and seconds are not known and are missing from the sums.
        "queries_without_bytes": sum("DataScannedInBytes" not in item for item in statistics),
        "queries_without_engine_time": sum("EngineExecutionTimeInMillis" not in item for item in statistics),
        "bytes_scanned": numbers["scanned"],
        # The limit holds for one query, so the sum does not show how close the build came to it.
        "largest_scan": None if largest is None else {
            "bytes": scanned_bytes(largest), "state": largest["Status"]["State"], "statement_type": largest.get("StatementType") or "unknown",
        },
        "scan_limit_bytes": configuration.get("BytesScannedCutoffPerQuery"),  # as set now; null when there is none
        "engine_seconds": round(sum(item.get("EngineExecutionTimeInMillis", 0) for item in statistics) / 1000, 3),
        # From the first submission to the last end; dbt's own start and end are not in it.
        "wall_seconds": round((max(completed) - first).total_seconds(), 3) if all(completed) else None,
        "billed_mb": numbers["billed_mb"], "usd": round(numbers["usd"], 8),
    }


# --- limit --------------------------------------------------------------------------------------------------------


def check_limit(athena) -> None:
    """Refuses unless the workgroup itself stops the query. Asked right before the query starts."""
    group = athena.get_work_group(WorkGroup=CI)["WorkGroup"]
    configuration = group.get("Configuration") or {}
    if group.get("State") != "ENABLED":
        raise MeasureError(f"{CI} is not enabled")
    if configuration.get("EnforceWorkGroupConfiguration") is not True:
        raise MeasureError(f"{CI} does not enforce its settings, no query was started")
    if configuration.get("BytesScannedCutoffPerQuery") != CI_SCAN_LIMIT:
        raise MeasureError(f"{CI} has not the scan limit of {CI_SCAN_LIMIT} bytes, no query was started")


def measure_limit(athena, masker: Masker, sleep=time.sleep) -> tuple[dict, list[str]]:
    check_limit(athena)
    query, execution, stopped = run_query(athena, LIMIT_SQL, CI, sleep)
    state, reason, scanned = execution["Status"]["State"], reason_of(execution, masker), scanned_bytes(execution)
    by_limit = state == "CANCELLED" and not stopped and bool(LIMIT_REASON.search(reason or ""))
    if by_limit:
        outcome = "cancelled by the scan limit"
    elif state == "SUCCEEDED":
        outcome = "not cancelled"
    elif state == "FAILED":
        outcome = "failed"
    else:
        outcome = "stopped by this tool after waiting too long" if stopped else "cancelled for another reason"
    return {
        "workgroup": CI, "scan_limit_bytes": CI_SCAN_LIMIT, "query_id": query, "sql": LIMIT_SQL, "state": state,
        "reason": reason, "cancelled_by_limit": by_limit, "outcome": outcome, "bytes_scanned": scanned,
        "usd": None if scanned is None else usd([execution]),
    }, [query]


# --- command line -------------------------------------------------------------------------------------------------


def parse(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0], allow_abbrev=False)
    commands = parser.add_subparsers(dest="kind", required=True)
    mart = commands.add_parser("mart", allow_abbrev=False, help="one mart, every row")
    mart.add_argument("--mart", required=True, choices=sorted(MARTS))
    build = commands.add_parser("build", allow_abbrev=False, help=f"the queries of {ETL} in a window")
    build.add_argument("--since", required=True, type=moment, help="ISO time with a zone")
    build.add_argument("--until", required=True, type=moment, help="ISO time with a zone, not included")
    build.add_argument("--volume", required=True, choices=("1x", "100x"))
    limit = commands.add_parser("limit", allow_abbrev=False, help="does the scan limit cancel a query?")
    for command in (mart, build, limit):
        command.add_argument("--profile", required=True, help="AWS profile, no default")
    args = parser.parse_args(argv)
    if not args.profile.strip():
        parser.error("--profile is empty")  # boto3 would take the default profile
    return args


def agreed(question: str) -> bool:
    print(question)
    return input("Type yes to go on: ").strip() == "yes"


def main(argv: list[str] | None = None) -> int:
    args = parse(argv)
    masker = Masker(None)
    try:
        import boto3

        session = boto3.Session(profile_name=args.profile, region_name=REGION)
        identity = session.client("sts").get_caller_identity()
        account = identity["Account"]
        masker = Masker(account)
        if re.search(rf"[/:]{READ_ONLY_IDENTITY}(/|$)", identity["Arn"]):
            raise MeasureError(f"{READ_ONLY_IDENTITY} is Claude's read-only identity and must not run this")
        now = datetime.now(timezone.utc)
        head = {"schema_version": 1, "tool": "measure", "kind": args.kind, "measured_at": utc(now), **code_version()}
        exact: list[str] = []
        if args.kind == "build":
            name = f"build-{args.volume}"
            result = measure_build(session.client("athena"), args.since, args.until, args.volume, now)
        elif args.kind == "mart":
            name = args.mart
            if not agreed(f"Runs one SELECT on rl_mart.{args.mart} in {ETL}. It is billed for at least 10 MB."):
                print("Nothing done.")
                return 2
            result, exact = measure_mart(session.client("athena"), args.mart, masker)
        else:
            name = "scan-limit"
            if not agreed(f"Runs one query on all of rl_raw.events in {CI}, whose limit has to cancel it at "
                          f"{CI_SCAN_LIMIT // 10**6} MB. A cancelled query is billed for what it scanned."):
                print("Nothing done.")
                return 2
            result, exact = measure_limit(session.client("athena"), masker)
        path = write(name, {**head, **result}, account, exact)
    except KeyboardInterrupt:
        print("Interrupted, nothing written.", file=sys.stderr)
        return 2
    except Exception as exc:  # the text can hold the account ID, so no traceback
        print(masker.text(f"{type(exc).__name__}: {exc}"), file=sys.stderr)
        return 2
    print(f"Written: results/lake/{path.name}")
    if args.kind == "build" and result["queries"] != result["states"]["SUCCEEDED"]:
        print(f"Not every query succeeded: {result['states']}")
    if args.kind == "limit":
        print(f"Outcome: {result['outcome']}")
        return 0 if result["cancelled_by_limit"] else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
