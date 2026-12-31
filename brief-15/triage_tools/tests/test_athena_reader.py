"""The live reader. First how it runs a query, against a fake of the four Athena calls. Then the queries themselves:
sqlglot turns them from Trino into DuckDB's SQL and they run over small hand-made tables.

What DuckDB cannot say about Athena: whether the OpenX SerDe gives the payload as JSON text, and with which numbers;
whether the partition projection prunes to the days in the condition; how Athena takes the execution parameters;
approx_percentile, which is an estimate there and exact here; time, queues and bytes scanned.
"""

from __future__ import annotations

import datetime as dt
import json
import random
import re
import statistics

import duckdb
import pytest
import sqlglot

from triage_tools import assemble, leak, readers, record_task, snapshot
from triage_tools.athena_reader import CALL_SECONDS, MAX_ROWS, RESERVE_SECONDS, AthenaReader
from triage_tools.readers import ReaderError

ACCOUNT = "111122223333"
BATCH = {"batch_id": "ab12" * 4, "source": "synthetic_drills", "dt": "2026-12-22", "row_count": 3, "landed_at": "2026-12-22T10:00:00Z"}


class AwsError(Exception):
    """As botocore's ClientError: the code in `response`, and a message that must not get out."""

    def __init__(self, code: object):
        super().__init__(f"User arn:aws:iam::{ACCOUNT}:user/someone is not authorized")
        self.response = {"Error": {"Code": code, "Message": str(self)}}


def cell(value: object) -> dict:
    """A value as Athena returns it: text, or no value at all for a NULL."""
    if value is None:
        return {}
    if isinstance(value, bool):
        return {"VarCharValue": str(value).lower()}
    if isinstance(value, dt.datetime):
        return {"VarCharValue": value.strftime("%Y-%m-%d %H:%M:%S.%f")}
    return {"VarCharValue": str(value)}


class FakeAthena:
    """answer(sql, parameters) -> (query ID or None, rows). `states` is what the polls of every query see, the last
    one for ever; `fail` maps an operation to the exception that it raises."""

    def __init__(self, answer=lambda sql, parameters: (None, [{"n": 1}]), states=("SUCCEEDED",), reason: str = "", fail: dict | None = None):
        self.answer, self.states, self.reason, self.fail = answer, states, reason, fail or {}
        self.started: list[dict] = []
        self.stopped: list[str] = []
        self.polls: dict[str, int] = {}
        self.results: dict[str, list[dict]] = {}

    def _may(self, operation: str) -> None:
        if operation in self.fail:
            raise self.fail[operation]

    def start_query_execution(self, *, QueryString, WorkGroup, ExecutionParameters, ClientRequestToken=None):  # noqa: N803 - no output location, no database
        self._may("start")
        assert QueryString.count("?") == len(ExecutionParameters)
        self.started.append({"sql": QueryString, "workgroup": WorkGroup, "parameters": ExecutionParameters})
        assert all(re.fullmatch(r"'([^']|'')*'", literal) for literal in ExecutionParameters)
        query_id, rows = self.answer(QueryString, [literal[1:-1].replace("''", "'") for literal in ExecutionParameters])
        query_id = query_id or f"{len(self.started):08x}-0000-4000-8000-000000000000"
        self.polls[query_id], self.results[query_id] = 0, rows
        return {"QueryExecutionId": query_id}

    def get_query_execution(self, *, QueryExecutionId):  # noqa: N803
        self._may("poll")
        seen = self.polls[QueryExecutionId]
        self.polls[QueryExecutionId] += 1
        return {"QueryExecution": {"Status": {"State": self.states[min(seen, len(self.states) - 1)], "StateChangeReason": self.reason}}}

    def stop_query_execution(self, *, QueryExecutionId):  # noqa: N803
        self.stopped.append(QueryExecutionId)
        self._may("stop")

    def get_query_results(self, *, QueryExecutionId, MaxResults, NextToken="0"):  # noqa: N803
        self._may("read")
        assert MaxResults <= 1000, "Athena refuses more"
        rows = self.results[QueryExecutionId]
        lines = [{"Data": [{"VarCharValue": name} for name in (rows[0] if rows else ["n"])]}, *({"Data": [cell(v) for v in row.values()]} for row in rows)]
        first, last = int(NextToken), int(NextToken) + MaxResults
        return {"ResultSet": {"Rows": lines[first:last]}, **({"NextToken": str(last)} if last < len(lines) else {})}


def no_sleep(seconds: float) -> None:
    pass


# --- one query -----------------------------------------------------------------------------------------------


def test_a_query_and_its_rows():
    athena = FakeAthena(lambda *_: (None, [{"batch_id": "x", "row_count": 7, "published_at": None, "status": ""}]))
    found = AthenaReader(athena).batch("it's")
    assert found.rows == [{"batch_id": "x", "row_count": "7", "published_at": None, "status": ""}], "text, and None for a NULL only"
    assert found.query_id == "00000001-0000-4000-8000-000000000000"
    assert athena.started == [{"sql": readers.BATCH_SQL, "workgroup": "rl-data-agent", "parameters": ["'it''s'"]}]
    assert AthenaReader(FakeAthena(lambda *_: (None, []))).batch("x").rows == []
    AthenaReader(athena, workgroup="other").batch("x")
    assert athena.started[-1]["workgroup"] == "other"


def test_every_page_is_read_and_only_the_first_has_a_header():
    rows = [{"batch_id": f"{n:016x}", "n": n} for n in range(2500)]
    assert [row["n"] for row in AthenaReader(FakeAthena(lambda *_: (None, rows))).recent(BATCH, "2026-12-23T10:00:00Z", 14).rows] == [str(n) for n in range(2500)]


def test_it_waits_until_the_query_is_done():
    athena, slept = FakeAthena(states=("QUEUED", "RUNNING", "RUNNING", "SUCCEEDED")), []
    assert AthenaReader(athena, sleep=slept.append).batch("x").rows == [{"n": "1"}]
    assert slept == [0.2, 0.3, 0.5] and athena.stopped == []


@pytest.mark.parametrize("states, reason, code", [
    (("RUNNING", "FAILED"), f"HIVE_BAD_DATA: a value of {ACCOUNT}", "query_failed"),
    (("CANCELLED",), "someone stopped it", "query_cancelled"),
    (("CANCELLED",), "Query cancelled! : Bytes scanned limit was exceeded", "scan_limit"),
])
def test_a_query_that_does_not_succeed(states, reason, code):
    athena = FakeAthena(states=states, reason=reason)
    with pytest.raises(ReaderError, match=f"^checks: {code}$"):
        AthenaReader(athena, sleep=no_sleep).checks(BATCH)
    assert athena.stopped == [], "it has ended already"


@pytest.mark.parametrize("operation", ["start", "poll", "read"])
@pytest.mark.parametrize("error, code", [
    (AwsError("ThrottlingException"), "ThrottlingException"), (AwsError("AccessDeniedException"), "AccessDeniedException"),
    (AwsError(f"arn:aws:iam::{ACCOUNT}:user/someone"), "AwsError"), (AwsError(None), "AwsError"), (TimeoutError(f"to {ACCOUNT}"), "TimeoutError")])
def test_a_refused_call_names_the_method_and_a_code_only(operation, error, code):
    athena = FakeAthena(fail={operation: error})
    with pytest.raises(ReaderError) as caught:
        AthenaReader(athena, sleep=no_sleep).fields(BATCH)
    assert str(caught.value) == f"fields: {code}" and caught.value.__suppress_context__, "a traceback would print the message"
    assert len(athena.stopped) == (operation == "poll"), "a query that may still run is stopped"


def test_too_many_rows():
    rows = [{"n": n} for n in range(MAX_ROWS + 1)]
    assert len(AthenaReader(FakeAthena(lambda *_: (None, rows[1:]))).checks(BATCH).rows) == MAX_ROWS
    with pytest.raises(ReaderError, match="^checks: too_many_rows$"):
        AthenaReader(FakeAthena(lambda *_: (None, rows))).checks(BATCH)


# --- the time of the caller ----------------------------------------------------------------------------------


class Caller:
    """A function with so many seconds left. Every sleep takes from them."""

    def __init__(self, seconds: float):
        self.left = seconds

    def remaining(self) -> float:
        return self.left

    def sleep(self, seconds: float) -> None:
        self.left -= seconds


def test_a_query_that_still_runs_when_the_time_is_over_is_stopped():
    athena, caller = FakeAthena(states=("RUNNING",)), Caller(20)
    with pytest.raises(ReaderError, match="^batch: timeout$"):
        AthenaReader(athena, remaining=caller.remaining, sleep=caller.sleep).batch("x")
    assert athena.stopped == list(athena.results) and RESERVE_SECONDS - 1 <= caller.left < RESERVE_SECONDS, "time is left to answer"


@pytest.mark.parametrize("seconds", [15, 15.5, 17, 21, 22, 28, 40, 60])
@pytest.mark.parametrize("states, error", [(("RUNNING",), None), (("RUNNING",), TimeoutError()), (("SUCCEEDED",), None), (("RUNNING",), "throttled")])
def test_slow_calls_never_use_up_the_time_of_the_caller(seconds, states, error):
    """Every call takes as long as the client allows. A function that is killed answers nothing and stops nothing."""
    caller = Caller(seconds)

    class Slow(FakeAthena):
        def _may(self, operation):
            quick = operation == "poll" and error == "throttled"
            caller.sleep(0.1 if quick else CALL_SECONDS)
            assert caller.left > 0, f"killed during {operation}"
            if operation == "poll" and error:
                raise AwsError("ThrottlingException") if quick else error
            super()._may(operation)

    athena = Slow(states=states)
    try:
        AthenaReader(athena, remaining=caller.remaining, sleep=caller.sleep).batch("x")
    except ReaderError:
        pass
    assert caller.left > 0 and (athena.stopped == list(athena.results) or states == ("SUCCEEDED",))


@pytest.mark.parametrize("operation", ["start", "poll", "read"])
def test_a_throttled_call_is_tried_once_more(operation):
    class Busy(FakeAthena):
        times = 1

        def _may(self, name):
            if name == operation and self.times:
                self.times -= 1
                raise AwsError("TooManyRequestsException")

    athena = Busy()
    assert AthenaReader(athena, sleep=no_sleep).batch("x").rows == [{"n": "1"}] and len(athena.started) == 1
    athena.times = 2
    with pytest.raises(ReaderError, match="^batch: TooManyRequestsException$"):
        AthenaReader(athena, sleep=no_sleep).batch("x")


def test_no_query_starts_without_the_time_for_it():
    athena = FakeAthena()
    with pytest.raises(ReaderError, match="^batch: timeout$"):
        AthenaReader(athena, remaining=lambda: RESERVE_SECONDS - 0.1).batch("x")
    assert athena.started == [] == athena.stopped


def test_the_next_page_needs_time_too():
    left = iter([30.0, 30.0, 30.0, 1.0])  # the start, the poll, the first page, the second
    athena = FakeAthena(lambda *_: (None, [{"n": n} for n in range(1500)]))
    with pytest.raises(ReaderError, match="^checks: timeout$"):
        AthenaReader(athena, remaining=lambda: next(left)).checks(BATCH)


def test_without_a_limit_of_the_caller_a_query_has_one_of_its_own():
    athena, slept = FakeAthena(states=("QUEUED",), fail={"stop": AwsError("ThrottlingException")}), []
    with pytest.raises(ReaderError, match="^batch: timeout$"):  # the failed stop does not hide it
        AthenaReader(athena, sleep=slept.append).batch("x")
    assert len(athena.stopped) == 1 and 100 < sum(slept) <= 120


def test_an_interrupted_recording_stops_its_query():
    def interrupt(seconds):
        raise KeyboardInterrupt

    athena = FakeAthena(states=("RUNNING",))
    with pytest.raises(KeyboardInterrupt):
        AthenaReader(athena, sleep=interrupt).batch("x")
    assert len(athena.stopped) == 1


# --- what is asked for ---------------------------------------------------------------------------------------


def test_the_source_of_the_answers_is_never_asked_for():
    athena, batch = FakeAthena(), {**BATCH, "source": "data_drill_results"}
    reader = AthenaReader(athena)
    for call in (lambda: reader.validation(batch), lambda: reader.checks(batch), lambda: reader.fields(batch),
                 lambda: reader.recent(batch, "2026-12-23T10:00:00Z", 14), lambda: reader.column(batch, "run", ["drill_run"])):
        with pytest.raises(ReaderError, match=r"^\w+: answer_source$"):
            call()
    assert athena.started == []


@pytest.mark.parametrize("batch_id", ["%", "ab12ab12ab12ab1_", "", "ab12" * 5])
def test_a_batch_id_with_a_wildcard_reads_nothing(batch_id):
    athena = FakeAthena()
    for call in (lambda r, b: r.fields(b), lambda r, b: r.column(b, "run", ["drill_run"])):
        with pytest.raises(ReaderError, match=r"^\w+: wrong_batch$"):
            call(AthenaReader(athena), {**BATCH, "batch_id": batch_id})
    assert athena.started == []


def test_a_name_that_is_no_column_reads_nothing():
    athena = FakeAthena()
    for name, owners in (("run'", ["drill_run"]), ("run", None)):
        with pytest.raises(ReaderError, match="^column: wrong_name$"):
            AthenaReader(athena).column(BATCH, name, owners)
    assert athena.started == []


def test_a_batch_without_any_raw_row():
    """A day outside the partition projection gives no error and no rows. Every field would look lost."""
    athena = FakeAthena(lambda *_: (None, []))
    with pytest.raises(ReaderError, match="^fields: no_rows$"):
        AthenaReader(athena).fields(BATCH)
    assert AthenaReader(athena).fields({**BATCH, "row_count": 0}).rows == []


def test_the_id_of_a_column_is_that_of_its_statistics_and_the_past_is_looked_up_once():
    def answer(sql, parameters):
        return None, [{"batch_id": "0" * 16, "dt": "2026-12-21"}] if sql == readers.PREVIOUS_SQL else [{"text": sql}]

    athena = FakeAthena(answer)
    reader = AthenaReader(athena)
    first, second = reader.column(BATCH, "run", ["a", "b"]), reader.column(BATCH, "synthetic", None)
    asked = [query["sql"] for query in athena.started]
    assert asked[0] == first.stats["text"] == readers.render(readers.COLUMN_SQL, "run", ["a"])
    assert (first.query_id, second.query_id) == tuple(f"{asked.index(found.stats['text']) + 1:08x}-0000-4000-8000-000000000000" for found in (first, second))
    assert asked.count(readers.PREVIOUS_SQL) == 1
    assert second.values == [] and len(asked) == 6, "a boolean of the table has no text to ask for"
    assert athena.started[0]["parameters"][-1] == "'a,b'"


# --- the queries, on DuckDB ----------------------------------------------------------------------------------

SQL_TYPES = {"string": "VARCHAR", "bigint": "BIGINT", "timestamp": "TIMESTAMP", "double": "DOUBLE"}
# rl_raw.events: ../data-interfaces-v1.md, section 7.
RAW_COLUMNS = {**dict.fromkeys(("event_id", "event_type", "source_repo", "source_commit", "source_path", "content_sha256", "occurred_at", "payload",
                                "source", "dt", "$path"), "VARCHAR"), "schema_version": "INTEGER", "synthetic": "BOOLEAN"}
CONTRACT = assemble.Contract.load(record_task.EVENT_FIELDS)
SOURCE, OTHER = "synthetic_drills", "data_drill_results"
NOON = dt.datetime(2026, 12, 22, 12)
GIVEAWAY = {"reason": "the reason", "stage": "the stage", "label": "the label", "label_table": "the table", "label_column": "the column"}


def bid(n: int) -> str:
    return f"{n:016x}"


def payload(event_type: str, n: int, **changes) -> dict:
    """Every field of the contract with a plain value of its type. A change to `...` takes the field out."""
    values = {"number": 100 + n, "string": f"text-{n:03d}", "boolean": n % 2 == 0, "timestamp": f"2026-12-22T10:00:{n % 60:02d}.000Z", "array": []}
    out = {name: values[kind] for name, kind in CONTRACT.events[event_type]["fields"].items()} | changes
    return {name: value for name, value in out.items() if value is not ...}


def event(event_type: str = "drill_run", n: int = 0, envelope: dict | None = None, **changes) -> dict:
    return {"event_id": f"{n:064x}", "event_type": event_type, "schema_version": 1, "occurred_at": f"2026-12-22T10:{n % 60:02d}:00.000Z", "source_repo": "example/lab",
            "source_commit": "c" * 40, "source_path": f"runs/{n}.json", "content_sha256": f"{n:064x}", "synthetic": True,
            "payload": json.dumps(payload(event_type, n, **changes), sort_keys=True, separators=(",", ":")), **(envelope or {})}


def events(count: int, event_type: str = "drill_run", **changes) -> list[dict]:
    return [event(event_type, n, **changes) for n in range(count)]


class Lake:
    """The tables of Briefs 11 and 12 in DuckDB, and the fake Athena that asks them. The tables of Brief 12 are made
    from its migration, so a renamed column fails here."""

    def __init__(self):
        self.db = duckdb.connect()
        self.db.execute("SET TimeZone = 'UTC'; CREATE SCHEMA rl_raw; CREATE SCHEMA rl_ops")
        self.db.execute(f"CREATE TABLE rl_raw.events ({', '.join(f'\"{name}\" {kind}' for name, kind in RAW_COLUMNS.items())})")
        migration = (snapshot.ROOT.parent / "brief-12" / "ops" / "migrations" / "0001_ops_tables.sql").read_text(encoding="utf-8")
        for name, body in re.findall(r"CREATE TABLE IF NOT EXISTS (\S+) \((.*?)\n\)", migration, re.S):
            self.db.execute(f"CREATE TABLE {name} ({', '.join(f'{column} {SQL_TYPES[kind]}' for column, kind in re.findall(r'^  (\w+) +(\w+)', body, re.M))})")
        self.db.execute(migration[migration.index("CREATE OR REPLACE VIEW"):])
        self.athena = FakeAthena(self.run)

    def run(self, sql: str, parameters: list[str]) -> tuple[None, list[dict]]:
        text = sqlglot.transpile(sql, read="trino", write="duckdb")[0]
        # As ../brief-12/checks/duckdb_compat.sql: exact, so that a test can name the number.
        cursor = self.db.execute(text.replace("APPROX_QUANTILE(", "quantile_cont("), parameters)
        names = [column[0] for column in cursor.description]
        return None, [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]

    def insert(self, table: str, **values) -> None:
        self.db.execute(f"INSERT INTO {table} ({', '.join(f'\"{name}\"' for name in values)}) VALUES ({', '.join('?' * len(values))})", list(values.values()))

    def raw(self, batch_id: str, rows: list[dict], source: str = SOURCE, day: str = "2026-12-22") -> None:
        for row in rows:
            self.insert("rl_raw.events", **row, source=source, dt=day, **{"$path": f"s3://raw/incoming/source={source}/dt={day}/batch={batch_id}/events.ndjson"})

    def land(self, batch_id: str, rows: list[dict], landed: dt.datetime = NOON, status: str = "published", source: str = SOURCE, day: str = "2026-12-22") -> dict:
        """A batch as the pipeline leaves it: the object, the log of its states, the label in the last one."""
        self.raw(batch_id, rows, source, day)
        log = {"batch_id": batch_id, "source": source, "dt": day, "s3_key": "incoming/x", "bytes": 1000, "row_count": len(rows), "landed_at": landed,
               "occurred_min": landed - dt.timedelta(hours=1), "occurred_max": landed}
        self.insert("rl_ops.ops_batches", **log, status="received", recorded_at=landed + dt.timedelta(seconds=2))
        done = landed + dt.timedelta(seconds=70)
        last = {"published_at": done, "rows_inserted": len(rows), "rows_existing": 0} if status == "published" else GIVEAWAY
        self.insert("rl_ops.ops_batches", **log, status=status, recorded_at=done, **last)
        return self.batch(batch_id) if source == SOURCE else {}

    def batch(self, batch_id: str) -> dict:
        return assemble.batch_row(self.reader().batch(batch_id).rows, batch_id)

    def check(self, batch_id: str | None, name: str = "completeness", source: str = SOURCE, **values) -> None:
        row = {"event_type": "drill_run", "column_name": "run", "severity": "pass", "failing_rows": 0, "row_count": 3, "metric_name": "null_rate",
               "metric_value": 0.0, "limit_value": 0.02, "recorded_at": NOON}
        self.insert("rl_ops.ops_dq_results", batch_id=batch_id, source=source, dt="2026-12-22", check_name=name, **{**row, **values})

    def quarantine(self, batch_id: str, failed_checks: list[dict], stage: str = "validate", recorded: dt.datetime = NOON) -> None:
        self.insert("rl_ops.ops_quarantine", batch_id=batch_id, source=SOURCE, dt="2026-12-22", incoming_key="incoming/x", quarantine_key="quarantine/x", stage=stage,
                    failed_checks=json.dumps(failed_checks), recorded_at=recorded)

    def reader(self) -> AthenaReader:
        return AthenaReader(self.athena, sleep=no_sleep)

    def diff(self, batch: dict) -> dict:
        found, _ = assemble.fields_found(self.reader().fields(batch).rows)
        return assemble.schema_diff(CONTRACT, found)

    def column(self, batch: dict, name: str) -> dict:
        """The section of one column, over the event types that the batch really has."""
        reader = self.reader()
        _, rows_of = assemble.fields_found(reader.fields(batch).rows)
        kind, owners = CONTRACT.columns(set(rows_of))[name]
        return assemble.column(reader.column(batch, name, owners), name, kind, owners, rows_of)


@pytest.fixture
def lake():
    return Lake()


NO_HISTORY = {"batches": 0, "null_rate": None, "median": None, "spread": None}


def test_a_healthy_batch_from_the_tables_to_the_snapshot(lake):
    """Every query, every column of the contract, and the checks of the snapshot itself."""
    for n in range(1, 7):
        lake.land(bid(n), events(10), NOON - dt.timedelta(minutes=10 * n))
    batch = lake.land(bid(99), events(10))
    lake.check(bid(99))
    evidence = record_task.build(lake.reader(), CONTRACT, bid(99), as_of="2026-12-22T13:00:00.5Z", window_seconds=480)
    assert evidence["batch"] == batch and batch["status"] == "published" and batch["published_at"] == "2026-12-22T12:01:10Z"
    assert evidence["validation"] == {"ok": True, "failures": []} and [check["check_name"] for check in evidence["checks"]] == ["completeness"]
    assert {key: evidence["schema_diff"][key] for key in ("added", "missing", "retyped")} == {"added": [], "missing": [], "retyped": []}
    assert set(evidence["columns"]) == set(CONTRACT.columns({"drill_run"})) and len(evidence["recent"]["batches"]) == 7
    for name, column in evidence["columns"].items():
        number, text = column["type"] == "number" and name != "schema_version", column["type"] in ("string", "timestamp")
        assert (column["count"], column["null_rate"], column["history"]["batches"], column["history"]["null_rate"]) == (10, 0, 6, 0)
        assert (column["median"], column["spread"], column["history"]["median"]) == ((104.5, 2.5, 104.5) if number else (1, 0, 1) if name == "schema_version" else (None,) * 3)
        assert bool(column["samples"]) is text
    assert evidence["columns"]["run"]["samples"] == ["text-000", "text-001", "text-002"]


def test_a_renamed_field(lake):
    rows = [event(n=n, recovery_seconds=..., recovery_secs=100 + n) for n in range(4)]
    batch = lake.land(bid(1), rows, status="quarantined")
    assert lake.diff(batch) == {"added": [{"event_type": "drill_run", "field": "recovery_secs", "type": "number", "rows": 4}],
                                "missing": [{"event_type": "drill_run", "field": "recovery_seconds", "rows": 4}], "retyped": []}
    column = lake.column(batch, "recovery_seconds")
    assert (column["count"], column["null_rate"], column["median"], column["samples"]) == (4, 1, None, [])


def test_a_renamed_field_of_the_envelope(lake):
    """The table has no place for the new name: that is only in the validator's failures."""
    batch = lake.land(bid(1), [event(n=n, envelope={"source_commit": None if n else "c" * 40}) for n in range(4)], status="quarantined")
    assert lake.diff(batch) == {"added": [], "retyped": [], "missing": [{"event_type": "drill_run", "field": "source_commit", "rows": 3}]}
    assert lake.column(batch, "source_commit")["null_rate"] == 0.75


def test_a_number_sent_as_text(lake):
    batch = lake.land(bid(1), [event(n=n, recovery_seconds=f"{n}5 s" if n else 7.5) for n in range(4)], status="quarantined")
    assert lake.diff(batch) == {"added": [], "missing": [], "retyped": [
        {"event_type": "drill_run", "field": "recovery_seconds", "expected": "number", "found": "string", "rows": 3}]}
    column = lake.column(batch, "recovery_seconds")
    assert (column["null_rate"], column["median"], column["samples"]) == (0, 7.5, ["15 s", "25 s", "35 s"]), "not lost, and the text shows why"


@pytest.mark.parametrize("text", ["NaN", "Infinity", "-1e300"])
def test_a_text_that_only_an_engine_takes_for_a_number(lake, text):
    batch = lake.land(bid(1), [event(n=n, recovery_seconds=text if n else 7.5) for n in range(4)], status="quarantined")
    assert (lake.column(batch, "recovery_seconds")["median"], lake.column(batch, "recovery_seconds")["spread"]) == (7.5, 0)


def test_blank_values(lake):
    """Null, empty and missing count as lost. Only the missing one is a finding of the schema."""
    batch = lake.land(bid(1), [event(n=n, run=[None, "", ..., "null", "a", "b", "c", "d"][n]) for n in range(8)], status="quarantined")
    column = lake.column(batch, "run")
    assert (column["count"], column["null_rate"], column["samples"]) == (8, 0.375, ["a", "b", "null"])
    assert lake.diff(batch) == {"added": [], "retyped": [], "missing": [{"event_type": "drill_run", "field": "run", "rows": 1}]}


def test_a_list_is_its_json_text(lake):
    """Also an empty one is a value. json_extract_scalar alone would show each list as lost."""
    batch = lake.land(bid(1), [event(n=n, alerts=[[], ["a", "b"], None, ...][n]) for n in range(4)], status="quarantined")
    column = lake.column(batch, "alerts")
    assert (column["type"], column["null_rate"], column["samples"]) == ("string", 0.5, ['["a","b"]', "[]"])


@pytest.mark.parametrize("event_type", [None, "drill_run"])
def test_a_line_without_any_field_is_a_finding(lake, event_type):
    """It has no field to count. Without a count of the rows themselves the batch would look healthy."""
    empty = {**dict.fromkeys(event()), "event_type": event_type}
    batch = lake.land(bid(1), [*events(9), empty], status="quarantined")
    missing = {row["field"]: (row["event_type"], row["rows"]) for row in lake.diff(batch)["missing"]}
    assert missing["event_id"] == (event_type, 1) and ("event_type" in missing) == (event_type is None)
    assert (lake.column(batch, "event_id")["count"], lake.column(batch, "event_id")["null_rate"]) == (10, 0.1)
    assert lake.column(batch, "run")["count"] == (10 if event_type else 9)


def test_two_event_types_in_one_batch(lake):
    batch = lake.land(bid(1), events(6) + events(3, "synthetic_note", note_number=2))
    assert lake.diff(batch) == {"added": [], "missing": [], "retyped": []}
    assert [lake.column(batch, name)["count"] for name in ("event_id", "run", "note_text")] == [9, 6, 3]
    assert (lake.column(batch, "note_number")["null_rate"], lake.column(batch, "note_number")["median"]) == (0, 2), "the other type is not lost values"


def test_every_json_type_and_a_payload_that_is_none(lake):
    rows = [event("synthetic_note", n, a=1.5, b=-2, c=True, d=False, e={"x": 1}, f=[1], g=None, h="") for n in range(2)]
    rows += [{**event("synthetic_note", 7), "payload": text} for text in (None, "[1]", '"x"', "{")]
    batch = lake.land(bid(1), rows, status="quarantined")
    found = {row["field"]: (row["type"], row["row_count"], row["event_rows"]) for row in lake.reader().fields(batch).rows}
    assert {name: found[name] for name in "abcdefgh"} == {
        name: (kind, "2", "6") for name, kind in zip("abcdefgh", ("number", "number", "boolean", "boolean", "object", "array", "null", "string"), strict=True)}
    assert found["event_id"] == ("string", "6", "6") and [row["rows"] for row in lake.diff(batch)["missing"]] == [4, 4]


def test_a_payload_field_with_the_name_of_an_envelope_field_is_a_row_of_its_own(lake):
    batch = lake.land(bid(1), [event("synthetic_note", 1, event_id="x", schema_version=2), event("synthetic_note", 2)], status="quarantined")
    rows = [(row["field"], row["type"], row["row_count"]) for row in lake.reader().fields(batch).rows]
    assert sorted(row for row in rows if row[0] in ("event_id", "schema_version")) == [
        ("event_id", "string", "1"), ("event_id", "string", "2"), ("schema_version", "number", "1"), ("schema_version", "number", "2")]


def test_only_the_object_of_the_batch_is_read(lake):
    """The same day has other batches, and another source has the same ID."""
    lake.land(bid(2), events(5, recovery_seconds=9000))
    lake.raw(bid(1), events(5, drill="unit_change"), source=OTHER)
    lake.raw(bid(1), events(5, recovery_seconds=9000), day="2026-12-21")
    batch = lake.land(bid(1), events(3))
    column = lake.column(batch, "recovery_seconds")
    assert (column["count"], column["median"]) == (3, 101) and lake.column(batch, "drill")["samples"] == ["text-000", "text-001", "text-002"]


# --- the past ------------------------------------------------------------------------------------------------


def past(lake: Lake, medians: list[float], **changes) -> None:
    """Published batches before noon, the newest first: three rows each, one below and one above the median."""
    for n, middle in enumerate(medians):
        rows = [event(n=k, recovery_seconds=middle + (k - 1) * (n + 1)) for k in range(3)]
        lake.land(bid(100 + n), rows, NOON - dt.timedelta(minutes=10 * (n + 1)), **changes)


def test_the_history_is_the_middle_of_the_last_batches(lake):
    """As many as Brief 12's check looks back at, in any order. The two before them do not count."""
    medians = [50, 10, 40, 20, 30, *range(60, 60 + 10 * (readers.HISTORY_BATCHES - 5), 10)]
    past(lake, [*medians, 9000, 9000])
    batch = lake.land(bid(1), events(3, recovery_seconds=100000))
    assert lake.column(batch, "recovery_seconds")["history"] == {
        "batches": readers.HISTORY_BATCHES, "null_rate": 0, "median": statistics.median(medians), "spread": statistics.median(range(1, readers.HISTORY_BATCHES + 1))}


def test_what_is_not_history(lake):
    batch = lake.land(bid(1), events(3))
    past(lake, [50, 10])
    wrong = events(30, recovery_seconds=9000)
    lake.land(bid(2), wrong, NOON + dt.timedelta(minutes=5))
    lake.land(bid(3), wrong, NOON - dt.timedelta(minutes=5), status="quarantined")
    lake.land(bid(4), wrong, NOON - dt.timedelta(minutes=5), status="unpublished")
    lake.land(bid(5), wrong, NOON - dt.timedelta(minutes=5), source=OTHER)
    history = lake.column(batch, "recovery_seconds")["history"]
    assert (history["batches"], history["median"]) == (2, 30), "two batches fill all places and count once each"


def test_a_batch_of_another_day_and_one_of_another_type(lake):
    """The batches are those of the source, as in Brief 12's check. Only the ones with this type have a number."""
    past(lake, [50], day="2026-12-19")
    lake.land(bid(2), events(3, "synthetic_note"), NOON - dt.timedelta(minutes=5))
    batch = lake.land(bid(1), events(3))
    assert lake.column(batch, "recovery_seconds")["history"] == {"batches": 1, "null_rate": 0, "median": 50, "spread": 1}
    assert lake.column(batch, "event_id")["history"]["batches"] == 2


def test_a_large_batch_counts_once(lake):
    past(lake, [50, 52])
    lake.land(bid(2), events(200, recovery_seconds=None), NOON - dt.timedelta(minutes=5))
    history = lake.column(lake.land(bid(1), events(3)), "recovery_seconds")["history"]
    assert history == {"batches": 3, "null_rate": 0, "median": 51, "spread": 1.5}


def test_an_empty_history(lake):
    batch = lake.land(bid(1), events(3))
    assert lake.column(batch, "recovery_seconds")["history"] == NO_HISTORY
    lake.land(bid(2), events(3, "synthetic_note"), NOON - dt.timedelta(minutes=5))
    assert lake.column(batch, "recovery_seconds")["history"] == NO_HISTORY


# --- the tables of Brief 12 ----------------------------------------------------------------------------------


def test_the_failures_of_the_validator(lake):
    failure = {"rule": "event_schema", "event_type": "drill_run", "field": "run", "count": 3, "detail": "required", "samples": "[\"line 1\"]"}
    other = {**failure, "rule": "malformed_line", "event_type": None, "field": None, "count": 1}
    batch = lake.land(bid(1), events(3), status="quarantined")
    lake.quarantine(bid(1), [failure], recorded=NOON - dt.timedelta(seconds=1))
    lake.quarantine(bid(1), [failure, other, {"omitted": 12}])  # the INSERT was repeated: the last row counts
    lake.quarantine(bid(2), [{**failure, "rule": "size_limit"}])
    found = assemble.validation(lake.reader().validation(batch).rows)
    assert found == {"ok": False, "failures": [{key: row[key] for key in assemble.FAILURE} for row in (failure, other)]}


def test_a_batch_that_the_audit_stopped_has_no_failure_of_the_validator(lake):
    batch = lake.land(bid(1), events(3), status="quarantined")
    lake.quarantine(bid(1), [{"check_name": "distribution", "severity": "block", "rule": "x"}], stage="audit")
    assert lake.reader().validation(batch).rows == []


def test_the_checks_of_the_batch(lake):
    batch = lake.land(bid(1), events(3))
    for _ in range(2):  # the INSERT was repeated
        lake.check(bid(1), "distribution", metric_name="median", metric_value=12345678.5, limit_value=None, severity="info")
    lake.check(bid(1), "uniqueness", event_type=None, column_name="event_id", metric_name="conflicting_ids")
    lake.check(None, "freshness")
    lake.check(bid(1), "freshness")
    lake.check(bid(2))
    lake.check(bid(1), source=OTHER)
    found = assemble.checks(lake.reader().checks(batch).rows, bid(1))
    assert [(row["check_name"], row["event_type"], row["metric_value"], row["limit_value"]) for row in found] == [
        ("distribution", "drill_run", 12345678.5, None), ("uniqueness", None, 0, 0.02)]


def test_the_last_batches_of_the_source(lake):
    for n, landed in enumerate((NOON, NOON - dt.timedelta(days=14), NOON - dt.timedelta(days=14, seconds=1), NOON + dt.timedelta(seconds=1), NOON - dt.timedelta(hours=1))):
        lake.land(bid(n), [event()], landed, status="quarantined" if n == 4 else "published")
    lake.land(bid(9), [event()], source=OTHER)
    found = lake.reader().recent({"source": SOURCE}, "2026-12-22T12:00:00Z", 14)
    assert [(row["batch_id"], row["status"]) for row in found.rows] == [(bid(0), "published"), (bid(4), "quarantined"), (bid(1), "published")]
    assert [row["lag_seconds"] for row in assemble.recent(found.rows, "2026-12-22T12:00:00Z")] == [70, None, 70], "one row per batch: its last state"


def test_the_batch_row(lake):
    lake.land(bid(1), events(3), status="quarantined")
    assert set(lake.reader().batch(bid(1)).rows[0]) == set(readers.BATCH_COLUMNS) and lake.reader().batch(bid(2)).rows == []


# --- the values ----------------------------------------------------------------------------------------------


def test_the_candidates_lead_to_the_same_samples_as_all_values(lake):
    """The query returns at most six values. assemble.choose() must not notice."""
    rng = random.Random(15)
    for n in range(12):
        texts = [rng.choice("abžc\U0001f600") * rng.randint(1, 3) + rng.choice(["", "x", "zz"]) for _ in range(rng.choice([1, 4, 30]))]
        batch = lake.land(bid(n), [event(n=k, run=text) for k, text in enumerate(texts)])
        everything = [{"value": text, "row_count": texts.count(text)} for text in set(texts)]
        found = lake.reader().column(batch, "run", ["drill_run"]).values
        assert len(found) <= 6 and assemble.choose([{**row, "row_count": int(row["row_count"])} for row in found]) == assemble.choose(everything)


def test_the_longest_text_is_seen_whole(lake):
    """The check for private data looks at the text before it is cut (record_task)."""
    text = "x" * 5000 + " it's the \"end\"\n"
    batch = lake.land(bid(1), [event("synthetic_note", n, note_text=text if n == 5 else f"note {n:04d}") for n in range(20)])
    assert text in [row["value"] for row in lake.reader().column(batch, "note_text", ["synthetic_note"]).values]


def test_the_label_of_a_quarantined_batch_does_not_get_into_a_recording(lake, tmp_path):
    lake.land(bid(1), events(3), status="quarantined")
    assert lake.db.execute("SELECT label FROM rl_ops.v_batch_status").fetchall() == [("the label",)], "it is there to be read"
    folder = record_task.record(lake.reader(), CONTRACT, bid(1), root=tmp_path, split="dev", as_of="2026-12-22T12:10:00Z", window_seconds=480,
                                recorded_at="2026-12-23T08:00:00Z")
    assert leak.folder_leaks(folder) == [] and snapshot.load_task(folder).batch_id == bid(1)
    text = (folder / "evidence.json").read_text(encoding="utf-8")
    assert not any(word in text for word in [*GIVEAWAY.values(), "label_table", "label_column"])
