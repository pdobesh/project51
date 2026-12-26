"""The release record of the serving tables: closed before a dbt build, written after it (Brief 14, PLAN.md D9).
Run by the deploy workflow as the role rl-data-ci-dbt.

    python -m tools.serve_release begin                       before `dbt build`
    python -m tools.serve_release finish --release-id <id>    after a build that succeeded with all its tests

The record is the SSM parameter /rl/data/serve/release. The metric tool returns its release ID with every answer,
and the evaluation compares it with the pinned one. dbt replaces the tables of rl_serve one after the other, so
during a build an answer could name a release that does not match its rows. Therefore:

    begin    writes {"serve_release_id": null, "snapshots": {}}, then waits 70 seconds: the function caches the record
             for 10, and a call that is already running, 60 seconds at most (run_sql), still answers with the old release.
             After that the tool answers release_unknown and runs no query.
    finish   reads the newest Iceberg snapshot of every table of the semantic file and writes the record. If anything
             fails before that, nothing is written and the tool stays closed.

A failed build closes the tool until the next good one. That is on purpose.

The release ID is release_id of rl_ops.ops_releases (Brief 11). dbt-deploy.yml makes it and passes it in. Snapshot IDs
are stored as strings: they exceed 2^53, and many JSON readers would round them.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from collections.abc import Callable
from typing import Any

from agent.gateway_client import REGION
from agent.masking import mask
from gateway.functions.metric.athena import FINAL
from gateway.functions.metric.switch import CACHE_SECONDS, RELEASE_ID, RELEASE_PARAMETER
from semantic import model as semantic_model

WORKGROUP = "rl-data-etl"
COLUMNS = ["table_name", "snapshot_id"]
SNAPSHOT_ID = re.compile(r"[0-9]+")
NO_SNAPSHOT = "none"  # a table that never had a row, see check_snapshots
TIME_LIMIT_SECONDS = 60.0
POLL_SECONDS = 1.0
MAX_BYTES = 4096  # the value of a standard SSM parameter
DRAIN_SECONDS = CACHE_SECONDS + 60.0  # the cache, then the longest timeout of a query function (run_sql, infra/14-serve/gateway.tf)


class ReleaseError(Exception):
    """The record cannot be written. The message says why."""


def put(ssm: Any, release_id: str | None, snapshots: dict[str, str]) -> str:
    """Write the record and return its text."""
    value = json.dumps({"serve_release_id": release_id, "snapshots": snapshots})
    size = len(value.encode("utf-8"))
    if size > MAX_BYTES:
        raise ReleaseError(f"the record has {size} bytes, a standard parameter holds {MAX_BYTES}")
    # No Type: the stack 14-serve creates the parameter. Without the stack this call fails, which is right.
    ssm.put_parameter(Name=RELEASE_PARAMETER, Value=value, Overwrite=True)
    return value


def begin(ssm: Any, sleep: Callable[[float], None] = time.sleep) -> str:
    value = put(ssm, None, {})
    sleep(DRAIN_SECONDS)
    return value


def tables(model: semantic_model.Model) -> list[str]:
    return sorted(dataset.table for dataset in model.datasets.values())


def snapshot_query(model: semantic_model.Model) -> str:
    """One row per table. The names are safe in the text: the schema of the semantic file allows a-z, 0-9 and _ only."""
    return "\nUNION ALL\n".join(
        f"SELECT '{table}' AS table_name, max_by(snapshot_id, committed_at) AS snapshot_id FROM \"{model.database}\".\"{table}$snapshots\""
        for table in tables(model)
    )


def run_query(athena: Any, sql: str, database: str, clock: Callable[[], float], sleep: Callable[[float], None]) -> list[list[str | None]]:
    """The rows as text, without the header. The workgroup is enforced, so the call names no output location."""
    query_id = athena.start_query_execution(QueryString=sql, QueryExecutionContext={"Database": database}, WorkGroup=WORKGROUP)["QueryExecutionId"]
    deadline = clock() + TIME_LIMIT_SECONDS
    while (status := athena.get_query_execution(QueryExecutionId=query_id)["QueryExecution"]["Status"])["State"] not in FINAL:
        if clock() >= deadline:
            athena.stop_query_execution(QueryExecutionId=query_id)
            raise ReleaseError(f"the snapshot query ev:athena:{query_id} was stopped after {TIME_LIMIT_SECONDS:.0f} seconds")
        sleep(POLL_SECONDS)
    if status["State"] != "SUCCEEDED":
        raise ReleaseError(f"the snapshot query ev:athena:{query_id} ended as {status['State']}: {status.get('StateChangeReason', 'no reason given')}")
    raw = athena.get_query_results(QueryExecutionId=query_id, MaxResults=1000)["ResultSet"]["Rows"]
    rows = [[cell.get("VarCharValue") for cell in row["Data"]] for row in raw]
    if not rows or rows[0] != COLUMNS:
        raise ReleaseError(f"the snapshot query gave the columns {rows[0] if rows else None}, expected {COLUMNS}")
    return rows[1:]


def check_snapshots(rows: list[list[str | None]], expected: list[str]) -> dict[str, str]:
    """{table: snapshot ID}, when every expected table is there exactly once and no other table is.

    A table may have no snapshot: srv_data_drills and srv_gate_summary are empty until the first drill and the first live
    evaluation, and nobody has seen yet whether Athena gives an empty new table one. It is recorded as "none". A table
    that does not exist fails the query before this.
    """
    found = {table: [NO_SNAPSHOT if snapshot is None else snapshot for name, snapshot in rows if name == table] for table in expected}
    wrong = [f"{table} has {ids or 'no row'}" for table, ids in found.items() if len(ids) != 1 or ids[0] != NO_SNAPSHOT and not SNAPSHOT_ID.fullmatch(ids[0])]
    wrong += [f"{name} is not in the semantic file" for name, _ in rows if name not in found]
    if wrong:
        raise ReleaseError(f"expected one snapshot ID per table: {'; '.join(wrong)}")
    return {table: ids[0] for table, ids in found.items()}


def finish(ssm: Any, athena: Any, model: semantic_model.Model, release_id: str, *, clock: Callable[[], float] = time.monotonic,
           sleep: Callable[[float], None] = time.sleep) -> str:
    if not RELEASE_ID.fullmatch(release_id):  # the function would refuse the record
        raise ReleaseError(f"the release ID {release_id!r} does not match {RELEASE_ID.pattern}")
    rows = run_query(athena, snapshot_query(model), model.database, clock, sleep)
    return put(ssm, release_id, check_snapshots(rows, tables(model)))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("begin", help="close the metric tool before `dbt build`")
    commands.add_parser("finish", help="write the record after a good build").add_argument(
        "--release-id", required=True, help="release_id of rl_ops.ops_releases")
    args = parser.parse_args(argv)

    import boto3

    try:
        ssm = boto3.client("ssm", region_name=REGION)
        if args.command == "begin":
            value = begin(ssm, time.sleep)
        else:
            value = finish(ssm, boto3.client("athena", region_name=REGION), semantic_model.load(), args.release_id)
    except Exception as exc:  # noqa: BLE001 - the log of the workflow is public, and a traceback would not be masked
        print(f"FAILED: {mask(f'{type(exc).__name__}: {exc}')}", file=sys.stderr)
        return 1
    print(f"wrote {RELEASE_PARAMETER}: {value}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
