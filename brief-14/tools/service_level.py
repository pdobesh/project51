"""The service level page of the data product rl_serve: lag, completeness and the last release (Brief 14, SHOULD).

    python -m tools.service_level live --profile <yours>    one Markdown page from the live tables; for the owner
    python -m tools.service_level offline    the same page from invented fixtures, marked as such
    python -m tools.service_level sql        the queries of the live mode, for review

The page goes to standard output and nowhere else. docs/service-level.md defines each number and says what it cannot see.

Read only: the live mode sends SELECT statements to the workgroup rl-data-etl and reads two SSM parameters. Athena itself
stores the results in the result bucket of that workgroup.

An input that cannot be read, is empty or is stale gives `unknown`, never `ok`. Every number is read on its own, so one
missing table does not hide the others.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from agent.gateway_client import REGION
from agent.masking import mask
from gateway.functions.metric.athena import FINAL
from gateway.functions.metric.switch import ENABLED_PARAMETER, RELEASE_ID, RELEASE_PARAMETER
from semantic import fixture_db
from semantic import model as semantic_model
from tools import serve_release

CONTRACTS = Path(__file__).resolve().parents[1] / "contracts" / "serve"
CLOCK_TOLERANCE = dt.timedelta(minutes=5)  # a log row may be this far in the future before the clocks are not trusted
TIME_LIMIT_SECONDS = 60.0
POLL_SECONDS = 1.0
MAX_REASON = 200  # characters of an error on the page

OK, NOT_OK, UNKNOWN, INFO = "ok", "not ok", "unknown", "info"

Rows = list[list[str | None]]
Query = Callable[[str, list[str]], Rows]  # (sql, expected columns) -> rows as text
Parameters = Callable[[], dict[str, str]]  # the values of the two parameters; a missing one is absent


class PageError(Exception):
    """One input cannot be used. The message says why and goes on the page, masked."""


# ---- the queries: the same text runs on Athena and on DuckDB ----------------------------------------------------------
# $days and $now are the only things filled in: a number from the contracts and the clock of this program.
# All times in rl_ops are UTC timestamps without a zone. Batches of synthetic% are not part of srv_ingest_lag.

# A batch counts as served when the first build that STARTED after its publication had FINISHED. A batch published during a
# build may or may not be in it, so it waits for the next one.
LAG_SQL = """\
WITH log AS (
  SELECT batch_id, status, published_at, row_number() OVER (PARTITION BY batch_id ORDER BY recorded_at DESC) AS rn
  FROM rl_ops.ops_batches
  WHERE source NOT LIKE 'synthetic%'
),
served AS (
  SELECT b.batch_id, b.published_at, min(r.finished_at) AS served_at
  FROM log b
  LEFT JOIN rl_ops.ops_releases r ON r.started_at >= b.published_at
  WHERE b.rn = 1 AND b.status = 'published'
  GROUP BY b.batch_id, b.published_at
)
SELECT
  count(CASE WHEN served_at <= published_at + INTERVAL '$days' DAY THEN 1 END) AS in_time,
  count(CASE WHEN served_at > published_at + INTERVAL '$days' DAY THEN 1 END) AS late,
  count(CASE WHEN served_at IS NULL AND published_at < TIMESTAMP '$now' - INTERVAL '$days' DAY THEN 1 END) AS overdue,
  count(CASE WHEN served_at IS NULL AND published_at >= TIMESTAMP '$now' - INTERVAL '$days' DAY THEN 1 END) AS waiting,
  count(CASE WHEN published_at IS NULL THEN 1 END) AS undated,
  CAST(min(CASE WHEN served_at IS NULL THEN published_at END) AS varchar) AS oldest_unserved
FROM served"""
LAG_COLUMNS = ["in_time", "late", "overdue", "waiting", "undated", "oldest_unserved"]

# The unit is the delivered object, by the hash of its bytes: the same bytes can come again under another batch ID, as
# a duplicate, or as a new try after an error.
LANDED_SQL = """\
WITH log AS (
  SELECT batch_id, coalesce(object_sha256, batch_id) AS object_key, status,
    row_number() OVER (PARTITION BY batch_id ORDER BY recorded_at DESC) AS rn
  FROM rl_ops.ops_batches
  WHERE source NOT LIKE 'synthetic%'
),
objects AS (
  SELECT object_key,
    max(CASE WHEN status = 'published' THEN 1 ELSE 0 END) AS published,
    max(CASE WHEN status IN ('received', 'validated', 'audited') THEN 1 ELSE 0 END) AS in_flight,
    max(CASE WHEN status = 'quarantined' THEN 1 ELSE 0 END) AS quarantined,
    max(CASE WHEN status = 'error' THEN 1 ELSE 0 END) AS failed,
    max(CASE WHEN status = 'unpublished' THEN 1 ELSE 0 END) AS removed
  FROM log
  WHERE rn = 1
  GROUP BY object_key
)
SELECT
  count(*) AS objects,
  count(CASE WHEN published = 1 THEN 1 END) AS published,
  count(CASE WHEN published = 0 AND in_flight = 1 THEN 1 END) AS in_flight,
  count(CASE WHEN published = 0 AND in_flight = 0 AND quarantined = 1 THEN 1 END) AS quarantined,
  count(CASE WHEN published = 0 AND in_flight = 0 AND quarantined = 0 AND failed = 1 THEN 1 END) AS failed,
  count(CASE WHEN published = 0 AND in_flight = 0 AND quarantined = 0 AND failed = 0 AND removed = 1 THEN 1 END) AS removed
FROM objects"""
LANDED_COLUMNS = ["objects", "published", "in_flight", "quarantined", "failed", "removed"]

# The status log as it was when the newest build started, against the rows that build left in srv_ingest_lag. The table
# has no batch ID, so only the two numbers can be compared.
SERVED_SQL = """\
WITH log AS (
  SELECT batch_id, status, row_number() OVER (PARTITION BY batch_id ORDER BY recorded_at DESC) AS rn
  FROM rl_ops.ops_batches
  WHERE source NOT LIKE 'synthetic%'
    AND recorded_at <= (SELECT max(started_at) FROM rl_ops.ops_releases)
)
SELECT
  (SELECT count(*) FROM log WHERE rn = 1 AND status = 'published') AS expected,
  (SELECT count(*) FROM rl_serve.srv_ingest_lag) AS served"""
SERVED_COLUMNS = ["expected", "served"]

PIPELINE_SQL = """\
SELECT count(*) AS batches, CAST(max(lag_seconds) AS varchar) AS slowest_seconds
FROM rl_serve.srv_ingest_lag"""
PIPELINE_COLUMNS = ["batches", "slowest_seconds"]

LOG_SQL = """\
SELECT CAST(max(recorded_at) AS varchar) AS newest
FROM rl_ops.ops_batches"""
LOG_COLUMNS = ["newest"]

RELEASES_SQL = """\
SELECT release_id, CAST(finished_at AS varchar) AS finished_at
FROM rl_ops.ops_releases
ORDER BY finished_at DESC
LIMIT 50"""
RELEASES_COLUMNS = ["release_id", "finished_at"]

TABLES_COLUMNS = ["table_name", "table_rows", "newest_day"]


def tables_sql(model: semantic_model.Model) -> str:
    """One row per serving table. The names come from the semantic file, whose schema allows a-z, 0-9 and _ only."""
    return "\nUNION ALL\n".join(
        f"SELECT '{d.table}' AS table_name, count(*) AS table_rows, CAST(max({d.time_column}) AS varchar) AS newest_day FROM {model.database}.{d.table}"
        for d in sorted(model.datasets.values(), key=lambda d: d.table)
    )


def fill(sql: str, days: int, now: dt.datetime) -> str:
    return sql.replace("$days", str(int(days))).replace("$now", now.strftime("%Y-%m-%d %H:%M:%S"))


def queries(model: semantic_model.Model, days: int, now: dt.datetime) -> dict[str, str]:
    """Every query of the live mode by name."""
    return {
        "log": LOG_SQL,
        "lag": fill(LAG_SQL, days, now),
        "pipeline": PIPELINE_SQL,
        "landed": LANDED_SQL,
        "served": SERVED_SQL,
        "tables": tables_sql(model),
        "releases": RELEASES_SQL,
        "snapshots": serve_release.snapshot_query(model),
    }


# ---- the promise ------------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Promise:
    days: int
    approved: bool  # every contract is active; a draft is only a proposal


def promise(model: semantic_model.Model, folder: Path = CONTRACTS) -> Promise:
    """The one latency that the contracts of all serving tables name. One build makes all tables, so it must be one."""
    days, statuses = set(), set()
    for table in serve_release.tables(model):
        contract = yaml.safe_load((folder / f"{table}.odcs.yaml").read_text(encoding="utf-8"))
        latency = [item for item in contract.get("slaProperties") or [] if item.get("property") == "latency"]
        if len(latency) != 1 or latency[0].get("unit") != "d" or type(latency[0].get("value")) is not int or latency[0]["value"] < 1:
            raise PageError(f"the contract of {table} does not name one latency in whole days")
        days.add(latency[0]["value"])
        statuses.add(contract.get("status"))
    if len(days) != 1:
        raise PageError(f"the contracts name different latencies: {sorted(days)} days")
    return Promise(days.pop(), statuses == {"active"})


# ---- reading ----------------------------------------------------------------------------------------------------------

def athena_query(athena: Any, clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep) -> Query:
    """Queries in the workgroup rl-data-etl. The workgroup is enforced, so the call names no output location."""

    def run(sql: str, columns: list[str]) -> Rows:
        query_id = athena.start_query_execution(QueryString=sql, WorkGroup=serve_release.WORKGROUP)["QueryExecutionId"]
        deadline = clock() + TIME_LIMIT_SECONDS
        while (status := athena.get_query_execution(QueryExecutionId=query_id)["QueryExecution"]["Status"])["State"] not in FINAL:
            if clock() >= deadline:
                athena.stop_query_execution(QueryExecutionId=query_id)
                raise PageError(f"ev:athena:{query_id} was stopped after {TIME_LIMIT_SECONDS:.0f} seconds")
            sleep(POLL_SECONDS)
        if status["State"] != "SUCCEEDED":
            raise PageError(f"ev:athena:{query_id} ended as {status['State']}: {status.get('StateChangeReason', 'no reason given')}")
        raw = athena.get_query_results(QueryExecutionId=query_id, MaxResults=1000)["ResultSet"]["Rows"]
        rows = [[cell.get("VarCharValue") for cell in row["Data"]] for row in raw]
        if not rows or rows[0] != columns:
            raise PageError(f"ev:athena:{query_id} gave the columns {rows[0] if rows else None}, expected {columns}")
        return rows[1:]

    return run


def ssm_parameters(ssm: Any) -> Parameters:
    def read() -> dict[str, str]:
        response = ssm.get_parameters(Names=[ENABLED_PARAMETER, RELEASE_PARAMETER])
        return {item["Name"]: item["Value"] for item in response["Parameters"]}

    return read


def duck_query(connection: Any) -> Query:
    def run(sql: str, columns: list[str]) -> Rows:
        cursor = connection.execute(sql)
        names = [column[0] for column in cursor.description]
        if names != columns:
            raise PageError(f"the query gave the columns {names}, expected {columns}")
        return [[None if value is None else str(value) for value in row] for row in cursor.fetchall()]

    return run


# ---- the numbers ------------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Line:
    name: str
    value: str
    status: str
    note: str = ""


def moment(text: str | None) -> dt.datetime | None:
    return dt.datetime.fromisoformat(text).replace(tzinfo=dt.timezone.utc) if text else None


def shown(value: dt.datetime) -> str:
    return value.strftime("%Y-%m-%d %H:%M UTC")


def age(delta: dt.timedelta) -> str:
    minutes = max(0, int(delta.total_seconds() // 60))
    return f"{minutes // 1440} d {minutes % 1440 // 60} h {minutes % 60} min"


def plural(days: int) -> str:
    return f"{days} day" if days == 1 else f"{days} days"


def reason(exc: Exception) -> str:
    """The error as one table cell. Masked before it is cut: half an account ID no longer looks like one."""
    text = str(exc) if isinstance(exc, PageError) else f"{type(exc).__name__}: {exc}"
    return " ".join(mask(text).split()).replace("|", "/")[:MAX_REASON]


def one(rows: Rows) -> list[str | None]:
    if len(rows) != 1:
        raise PageError(f"the query gave {len(rows)} rows, expected 1")
    return rows[0]


def numbers(rows: Rows) -> list[int]:
    return [int(value) for value in one(rows)]  # a null is an error, not a zero


def guarded(names: list[str], build: Callable[[], list[Line]]) -> list[Line]:
    """The lines, or `unknown` for each of them when anything goes wrong."""
    try:
        return build()
    except Exception as exc:  # noqa: BLE001 - whatever is missing, the page says so and goes on with the next number
        return [Line(name, UNKNOWN, UNKNOWN, reason(exc)) for name in names]


def log_problem(newest: dt.datetime | None, now: dt.datetime, days: int) -> str:
    """Why the status log cannot support an `ok`, or an empty text."""
    if newest is None:
        return "the status log is empty"
    if newest > now + CLOCK_TOLERANCE:
        return f"the newest row of the status log is in the future ({shown(newest)})"
    if now - newest > dt.timedelta(days=days):
        return f"the status log is stale: its newest row is from {shown(newest)}"
    return ""


def supported(line: Line, problem: str) -> Line:
    """An `ok` that rests on an input with a problem becomes `unknown`. A `not ok` stays: old evidence of a fault is one."""
    if line.status != OK or not problem:
        return line
    return Line(line.name, line.value, UNKNOWN, "; ".join(filter(None, [line.note, problem])))


LAG_HISTORY, LAG_NOW, PIPELINE = "Served within the promise", "Waiting now", "Slowest batch in the pipeline"
LANDED, SERVED, FILLED = "Delivered objects that are published", "Published batches that are served", "Serving tables with rows"
RELEASE, RELEASE_TIME, TOOL, SNAPSHOTS = "Release ID", "Build finished", "Metric tool", "Snapshots that match the record"


def lag_lines(rows: Rows, now: dt.datetime, days: int) -> list[Line]:
    row = one(rows)
    in_time, late, overdue, waiting, undated = numbers([row[:5]])
    oldest = moment(row[5])
    decided = in_time + late + overdue
    if decided + waiting + undated == 0:
        return [Line(name, UNKNOWN, UNKNOWN, "no published batch") for name in (LAG_HISTORY, LAG_NOW)]
    lost = f"{undated} more without a time of publication" if undated else ""
    if decided:
        note = "; ".join(filter(None, [f"{late} served late, {overdue} overdue", lost]))
        history = Line(LAG_HISTORY, f"{in_time} of {decided} batches", NOT_OK if late + overdue else UNKNOWN if undated else OK, note)
    else:
        history = Line(LAG_HISTORY, UNKNOWN, UNKNOWN, "; ".join(filter(None, ["no batch is old enough to judge", lost])))
    note = f"oldest published {age(now - oldest)} ago, {overdue} longer than {plural(days)}" if oldest else ""
    current = Line(LAG_NOW, f"{waiting + overdue} {'batch' if waiting + overdue == 1 else 'batches'}", NOT_OK if overdue else UNKNOWN if undated else OK,
                   "; ".join(filter(None, [note, lost])))
    return [history, current]


def pipeline_line(rows: Rows) -> Line:
    batches, slowest = one(rows)
    if not int(batches or 0) or slowest is None:
        return Line(PIPELINE, UNKNOWN, UNKNOWN, "srv_ingest_lag has no rows")
    return Line(PIPELINE, f"{float(slowest):.1f} s", INFO, f"landing to publication, the longest of {batches} batches; nothing is promised for it")


def landed_line(rows: Rows) -> Line:
    objects, published, in_flight, quarantined, failed, removed = numbers(rows)
    if objects == 0:
        return Line(LANDED, UNKNOWN, UNKNOWN, "the status log names no object")
    other = objects - published - in_flight - quarantined - failed - removed
    note = f"{quarantined} in quarantine, {failed} failed, {removed} removed after publication, {in_flight} in flight"
    if other:
        note += f", {other} with a status this page does not know"
    lost = quarantined + failed + removed
    return Line(LANDED, f"{published} of {objects} objects", NOT_OK if lost else UNKNOWN if in_flight + other else OK, note)


def served_line(rows: Rows) -> Line:
    expected, served = numbers(rows)
    if expected == 0:
        return Line(SERVED, UNKNOWN, UNKNOWN, f"no batch was published before a recorded build; srv_ingest_lag has {served} rows")
    if served > expected:
        return Line(SERVED, UNKNOWN, UNKNOWN, f"srv_ingest_lag has {served} rows, the status log explains {expected}")
    return Line(SERVED, f"{served} of {expected} batches", OK if served == expected else NOT_OK, "as of the start of the newest build; numbers compared, not batch IDs")


def filled_line(rows: Rows, expected: list[str]) -> Line:
    if sorted(row[0] or "" for row in rows) != expected:
        raise PageError("the query did not give one row per serving table")
    filled = [row for row in rows if int(row[1] or 0) > 0]
    note = ", ".join(f"{table}: {f'newest day {day}' if int(count or 0) else 'empty'}" for table, count, day in sorted(rows, key=lambda r: r[0] or ""))
    return Line(FILLED, f"{len(filled)} of {len(expected)} tables", OK if len(filled) == len(expected) else NOT_OK, note)


@dataclass(frozen=True)
class Record:
    """The two parameters as the metric tool understands them (gateway/functions/metric/switch.py)."""

    release_id: str | None
    snapshots: dict[str, str]
    enabled: bool


def record(values: dict[str, str]) -> Record:
    try:
        parsed = json.loads(values.get(RELEASE_PARAMETER) or "null")
    except ValueError:
        parsed = None
    parsed = parsed if isinstance(parsed, dict) else {}
    release_id, snapshots = parsed.get("serve_release_id"), parsed.get("snapshots")
    return Record(
        release_id if isinstance(release_id, str) and RELEASE_ID.fullmatch(release_id) else None,
        snapshots if isinstance(snapshots, dict) else {},
        values.get(ENABLED_PARAMETER) == "true",
    )


def tool_line(state: Record) -> Line:
    closed = []
    if not state.enabled:
        closed.append("the switch is not true")
    if state.release_id is None:
        closed.append("the release record names no release: a build is running, or the last one failed")
    return Line(TOOL, "closed" if closed else "open", NOT_OK if closed else OK, "; ".join(closed))


def release_lines(state: Record, releases: Rows) -> list[Line]:
    if state.release_id is None:
        raise PageError("the release record names no release")
    if not releases:
        raise PageError("rl_ops.ops_releases is empty")
    finished = {release_id: moment(time_text) for release_id, time_text in reversed(releases)}
    at = finished.get(state.release_id)
    if at is None:
        return [Line(RELEASE_TIME, UNKNOWN, UNKNOWN, "rl_ops.ops_releases has no time for this release")]
    newest = releases[0][0]
    if newest != state.release_id:
        return [Line(RELEASE_TIME, shown(at), NOT_OK, f"a newer build is recorded: {newest}")]
    return [Line(RELEASE_TIME, shown(at), OK, "the newest build that is recorded")]


def snapshot_line(state: Record, rows: Rows, expected: list[str]) -> Line:
    if state.release_id is None:
        raise PageError("the release record names no release, so there is nothing to compare")
    live = serve_release.check_snapshots(rows, expected)
    equal = [table for table in expected if state.snapshots.get(table) == live[table]]
    different = [table for table in expected if table not in equal]
    return Line(SNAPSHOTS, f"{len(equal)} of {len(expected)} tables", NOT_OK if different else OK,
                f"different or not in the record: {', '.join(different)}" if different else "")


# ---- the page ---------------------------------------------------------------------------------------------------------

def table(lines: list[Line]) -> list[str]:
    return ["| Number | Value | Status | Note |", "|---|---|---|---|", *(f"| {x.name} | {x.value} | {x.status} | {x.note} |" for x in lines), ""]


def build(query: Query, parameters: Parameters, model: semantic_model.Model, now: dt.datetime, *, fixtures: bool, contracts: Path = CONTRACTS) -> str:
    """The whole page. `now` is in UTC."""
    expected = serve_release.tables(model)
    try:
        promised, promise_problem = promise(model, contracts), ""
    except Exception as exc:  # noqa: BLE001
        promised, promise_problem = None, reason(exc)
    text = queries(model, promised.days if promised else 1, now)

    def with_promise(action: Callable[[int], list[Line]]) -> Callable[[], list[Line]]:
        def run() -> list[Line]:
            if promised is None:
                raise PageError(promise_problem)
            return action(promised.days)
        return run

    before: Record | None = None
    try:
        before = record(parameters())
        parameter_problem = ""
    except Exception as exc:  # noqa: BLE001
        parameter_problem = reason(exc)

    newest: dt.datetime | None = None
    try:
        newest = moment(one(query(text["log"], LOG_COLUMNS))[0])
        problem = log_problem(newest, now, promised.days) if promised else promise_problem
    except Exception as exc:  # noqa: BLE001
        problem = f"the status log cannot be read: {reason(exc)}"

    lag = guarded([LAG_HISTORY, LAG_NOW], with_promise(lambda days: lag_lines(query(text["lag"], LAG_COLUMNS), now, days)))
    lag = [supported(line, problem) for line in lag]
    lag += guarded([PIPELINE], lambda: [pipeline_line(query(text["pipeline"], PIPELINE_COLUMNS))])

    landed = guarded([LANDED], lambda: [landed_line(query(text["landed"], LANDED_COLUMNS))])
    served = guarded([SERVED], lambda: [served_line(query(text["served"], SERVED_COLUMNS))])
    filled = guarded([FILLED], lambda: [filled_line(query(text["tables"], TABLES_COLUMNS), expected)])

    def state() -> Record:
        if before is None:
            raise PageError(f"the parameters cannot be read: {parameter_problem}")
        return before

    built = guarded([RELEASE_TIME], lambda: release_lines(state(), query(text["releases"], RELEASES_COLUMNS)))
    snapshots = guarded([SNAPSHOTS], lambda: [snapshot_line(state(), query(text["snapshots"], serve_release.COLUMNS), expected)])
    tool = guarded([TOOL], lambda: [tool_line(state())])

    # A build that starts or ends while the page is being made would mix two releases.
    moved = ""
    if before is not None:
        try:
            moved = "" if record(parameters()) == before else "the release record or the switch changed while the page was made; run it again"
        except Exception as exc:  # noqa: BLE001
            moved = f"the parameters cannot be read again: {reason(exc)}"
    built, snapshots, tool, filled = ([supported(line, moved) for line in lines] for lines in (built, snapshots, tool, filled))

    not_this_release = moved or ("" if snapshots[0].status == OK else "the tables are not proven to be those of the recorded release")
    served = [supported(line, problem or not_this_release) for line in served]
    landed = [supported(line, problem) for line in landed]
    known = before is not None and before.release_id is not None
    release = [Line(RELEASE, before.release_id if known else UNKNOWN, INFO if known else UNKNOWN, "from the release record" if known else parameter_problem)]

    page = ["# Service level of the data product rl_serve" + (" (MADE FROM FIXTURES)" if fixtures else ""), ""]
    if fixtures:
        page += ["> **Every number on this page is invented.** It was made from fixtures, to show the format. It says nothing about the real data product.", ""]
    page += [f"State at {shown(now)}. The definitions and their limits are in `docs/service-level.md`.", "", "## Lag", ""]
    if promised:
        page += [f"Promise: a published batch is served within {plural(promised.days)}, while the lab runs. "
                 + ("The contracts are active." if promised.approved else "**This is a proposal:** the contracts are not approved yet."), ""]
    else:
        page += [f"Promise: unknown. {promise_problem}", ""]
    page += [f"Newest row of the status log: {shown(newest) if newest else UNKNOWN}.", ""]
    page += table(lag) + ["## Completeness", ""] + table([*landed, *served, *filled])
    page += ["Not visible here: a delivery that never landed, and events that are missing inside a published batch.", ""]
    page += ["## Last release", ""] + table([*release, *built, *tool, *snapshots])
    page += ["`unknown` means that an input is missing, empty or stale. It is not a good result."]
    return mask("\n".join(page)) + "\n"


# ---- the offline mode -------------------------------------------------------------------------------------------------

FIXTURE_NOW = dt.datetime(2026, 12, 23, 12, 0, tzinfo=dt.timezone.utc)
FIXTURE_RELEASE = "fixture-release-2"

# The status log is derived from the fixture of srv_ingest_lag, one published batch per row, so the two agree by
# construction. Then come one batch in quarantine and one that waits for the next build. The first build comes too late for
# the older batches. The snapshot of one table differs from the record.
FIXTURE_SQL = """\
CREATE SCHEMA rl_ops;
CREATE TABLE rl_ops.ops_batches (batch_id VARCHAR, source VARCHAR, object_sha256 VARCHAR, status VARCHAR, published_at TIMESTAMP, recorded_at TIMESTAMP);
INSERT INTO rl_ops.ops_batches
  SELECT 'fixture-' || row_number() OVER (), source, NULL, 'published', published_date + INTERVAL '6' HOUR, published_date + INTERVAL '6' HOUR
  FROM rl_serve.srv_ingest_lag;
INSERT INTO rl_ops.ops_batches VALUES
  ('fixture-quarantined', 'drills_b03', NULL, 'quarantined', NULL, '2026-12-23 08:00:00'),
  ('fixture-waiting', 'evals_b10', NULL, 'published', '2026-12-23 10:00:00', '2026-12-23 10:00:00');
CREATE TABLE rl_ops.ops_releases (release_id VARCHAR, started_at TIMESTAMP, finished_at TIMESTAMP);
INSERT INTO rl_ops.ops_releases
  SELECT 'fixture-release-1', min(published_at) + INTERVAL '30' DAY, min(published_at) + INTERVAL '30' DAY + INTERVAL '10' MINUTE FROM rl_ops.ops_batches;
INSERT INTO rl_ops.ops_releases VALUES ('fixture-release-2', '2026-12-23 09:00:00', '2026-12-23 09:10:00');
"""


def fixture_world(model: semantic_model.Model) -> tuple[Any, dict[str, str]]:
    """A DuckDB connection with the tables of all queries, and the two parameters."""
    connection = fixture_db.connect(model)
    connection.execute(FIXTURE_SQL)
    snapshots = {}
    for number, name in enumerate(serve_release.tables(model), start=1):
        connection.execute(f'CREATE TABLE {model.database}."{name}$snapshots" AS SELECT {number} AS snapshot_id, TIMESTAMP \'2026-12-23 09:05:00\' AS committed_at')
        snapshots[name] = str(number)
    snapshots[name] = "999"
    return connection, {ENABLED_PARAMETER: "true", RELEASE_PARAMETER: json.dumps({"serve_release_id": FIXTURE_RELEASE, "snapshots": snapshots})}


def offline() -> str:
    model = semantic_model.load()
    connection, values = fixture_world(model)
    try:
        return build(duck_query(connection), lambda: values, model, FIXTURE_NOW, fixtures=True)
    finally:
        connection.close()


def live(athena: Any, ssm: Any, now: dt.datetime, *, clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep,
         answered: list[str] | None = None) -> str:
    """The page. Every query that gave a result is added to `answered`."""
    run = athena_query(athena, clock, sleep)

    def query(sql: str, columns: list[str]) -> Rows:
        rows = run(sql, columns)
        if answered is not None:
            answered.append(sql)
        return rows

    return build(query, ssm_parameters(ssm), semantic_model.load(), now, fixtures=False)


def sql_text(now: dt.datetime) -> str:
    model = semantic_model.load()
    return "\n\n".join(f"-- {name}\n{sql};" for name, sql in queries(model, promise(model).days, now).items()) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("mode", choices=["live", "offline", "sql"])
    parser.add_argument("--profile", help="for live, required: your profile that may query rl_serve and rl_ops and read the release record")
    args = parser.parse_args(argv)
    mode = args.mode
    if mode == "live" and not args.profile:
        parser.error("live needs --profile: the default profile is read-only and may not start a query")
    now = dt.datetime.now(dt.timezone.utc)
    try:
        if mode == "live":
            import boto3

            session = boto3.Session(profile_name=args.profile, region_name=REGION)
            answered: list[str] = []
            page = live(session.client("athena"), session.client("ssm"), now, answered=answered)
            if not answered:  # a page of nothing but "unknown" would look like a measurement
                print(page, file=sys.stderr)
                raise PageError("no query on Athena gave a result, so this is not a page to keep; its notes above say why")
        else:
            page = offline() if mode == "offline" else sql_text(now)
    except Exception as exc:  # noqa: BLE001 - a traceback would not be masked
        print(f"FAILED: {reason(exc)}", file=sys.stderr)
        return 1
    sys.stdout.reconfigure(newline="\n")  # LF on Windows too
    sys.stdout.write(page)
    return 0


if __name__ == "__main__":
    sys.exit(main())
