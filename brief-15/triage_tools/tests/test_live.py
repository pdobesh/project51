"""The reader of the recorder: a network that breaks, and several columns at a time. The tables are those of test_athena_reader."""

from __future__ import annotations

import threading
import time
import uuid
from functools import partial

import pytest

from triage_tools import live, readers, record_task
from triage_tools.athena_reader import AthenaReader
from triage_tools.live import AT_ONCE, CALL_WAITS, LiveReader, Patient
from triage_tools.readers import ReaderError
from triage_tools.tests.test_athena_reader import BATCH, CONTRACT, FakeAthena, Lake, bid, events, no_sleep, past

ADDRESS = "https://athena.example.com/?account=111122223333"
OPERATIONS = ["start_query_execution", "get_query_execution", "get_query_results"]


class HTTPClientError(Exception):
    """As in botocore, where every error of the connection has this parent or ConnectionError."""


class SSLError(ConnectionError):
    response = None  # it has a parent in requests, too


class ReadTimeoutError(HTTPClientError):
    pass


def answered(code: str, status: int) -> Exception:
    error = type("ClientError", (Exception,), {})("arn:aws:iam::111122223333:user/someone")
    error.response = {"Error": {"Code": code}, "ResponseMetadata": {"HTTPStatusCode": status}}
    return error


class Shaky:
    """Athena with one row. The first `times` calls of the operation fail."""

    def __init__(self, operation: str, error: Exception, times: int):
        self.operation, self.error, self.times, self.calls = operation, error, times, []

    def _call(self, name: str, arguments: dict, answer: dict) -> dict:
        self.calls.append((name, arguments))
        if name == self.operation and self.times:
            self.times -= 1
            raise self.error
        return answer

    def start_query_execution(self, **arguments):
        return self._call("start_query_execution", arguments, {"QueryExecutionId": "q"})

    def get_query_execution(self, **arguments):
        return self._call("get_query_execution", arguments, {"QueryExecution": {"Status": {"State": "SUCCEEDED"}}})

    def get_query_results(self, **arguments):
        return self._call("get_query_results", arguments, {"ResultSet": {"Rows": [{"Data": [{"VarCharValue": text}]} for text in ("n", "1")]}})

    def stop_query_execution(self, **arguments):
        return self._call("stop_query_execution", arguments, {})

    def tokens(self) -> list[str]:
        return [arguments["ClientRequestToken"] for name, arguments in self.calls if name == "start_query_execution"]


@pytest.fixture
def slept(monkeypatch):
    seconds = []
    monkeypatch.setattr(live.time, "sleep", seconds.append)
    return seconds


# --- a network that breaks -----------------------------------------------------------------------------------


@pytest.mark.parametrize("operation", OPERATIONS)
@pytest.mark.parametrize("error", [SSLError(ADDRESS), ReadTimeoutError(ADDRESS), answered("TooManyRequestsException", 400), answered("502", 502)])
def test_a_call_that_breaks_on_the_way_is_made_again(slept, capsys, operation, error):
    athena = Shaky(operation, error, 3)
    assert LiveReader(athena).batch("x").rows == [{"n": "1"}]
    assert sum(slept) == sum(CALL_WAITS[:3]) and list(CALL_WAITS) == sorted(set(CALL_WAITS)), "every pause is longer than the one before"
    assert [name for name, _ in athena.calls] == [name for name in OPERATIONS for _ in range(4 if name == operation else 1)]
    assert len(set(athena.tokens())) == 1 and len(athena.tokens()[0]) >= 32, "with a new token Athena would start a second query"
    err = capsys.readouterr().err
    assert err.count("no answer from AWS") == 3 and "111122223333" not in err


def test_two_queries_have_two_tokens():
    athena = Shaky("", SSLError(), 0)
    reader = LiveReader(athena)
    assert reader.batch("x") == reader.batch("x") and len(set(athena.tokens())) == 2


@pytest.mark.parametrize("error", [answered("AccessDeniedException", 400), answered("ExpiredTokenException", 403), RuntimeError(ADDRESS)])
def test_a_call_that_was_refused_is_not_made_again(slept, error):
    athena = Shaky("start_query_execution", error, 1)
    with pytest.raises(ReaderError, match="^batch: "):
        LiveReader(athena).batch("x")
    assert slept == [] and len(athena.calls) == 1


def test_a_halted_client_only_stops_queries(monkeypatch):
    """Also in the middle of a long pause."""
    athena = Shaky("start_query_execution", SSLError(), 99)
    client, slept = Patient(athena), []
    monkeypatch.setattr(live.time, "sleep", lambda seconds: slept.append(seconds) or (len(slept) == 7 and client.halt()))
    with pytest.raises(live.Halted):
        client.start_query_execution()
    assert len(slept) == 7 and len(athena.calls) == 2, "the fifth second began the second pause"
    with pytest.raises(live.Halted):
        client.get_query_execution(QueryExecutionId="q")
    client.stop_query_execution(QueryExecutionId="q")
    assert [name for name, _ in athena.calls] == ["start_query_execution"] * 2 + ["stop_query_execution"]


# --- several columns at a time -------------------------------------------------------------------------------


def test_the_first_job_runs_alone_and_then_eight_at_a_time():
    lock, eight, seen = threading.Lock(), threading.Barrier(AT_ONCE), {"now": 0, "most": 0, "first": 0}

    def job(n: int) -> int:
        with lock:
            seen["now"] += 1
            seen["most"] = max(seen["most"], seen["now"])
            seen["first"] = seen["most"] if n == 0 else seen["first"]
        if n:
            eight.wait(timeout=30)  # breaks when fewer than eight run together
        time.sleep(0.01 * (n % 3))
        with lock:
            seen["now"] -= 1
        return n

    count = 1 + 2 * AT_ONCE
    assert LiveReader(None).together([partial(job, n) for n in range(count)]) == list(range(count)), "in the order of the jobs"
    assert seen == {"now": 0, "most": AT_ONCE, "first": 1}
    assert LiveReader(None).together([lambda: "only one"]) == ["only one"]


class Shared:
    """The tables of a Lake for several threads. The ID of a query comes from its text, so two ways of asking can be compared.
    Every `busy`-th call is throttled, and a query with `broken` in its text fails."""

    def __init__(self, lake: Lake, busy: int = 0, broken: str = "\0"):
        self.lake, self.busy, self.broken, self.calls, self.lock = lake, busy, broken, 0, threading.Lock()
        self.fake = FakeAthena(self.answer)

    def answer(self, sql, parameters):
        return str(uuid.uuid5(uuid.NAMESPACE_OID, sql + repr(parameters))), self.lake.run(sql, parameters)[1]

    def __getattr__(self, operation):
        def call(**arguments):
            with self.lock:
                self.calls += 1
                if self.busy and self.calls % self.busy == 0:
                    raise answered("TooManyRequestsException", 400)
                answer = getattr(self.fake, operation)(**arguments)
                if operation == "start_query_execution" and self.broken in arguments["QueryString"]:
                    self.fake.results[answer["QueryExecutionId"]] = None
                if operation == "get_query_execution" and self.fake.results[arguments["QueryExecutionId"]] is None:
                    answer["QueryExecution"]["Status"]["State"] = "FAILED"
                return answer
        return call

    def asked(self) -> list[tuple]:
        return sorted((query["sql"], *query["parameters"]) for query in self.fake.started)


@pytest.fixture
def lake():
    lake = Lake()
    past(lake, [50, 10, 40])
    lake.land(bid(1), events(6, recovery_seconds=9000) + events(3, "synthetic_note"), status="quarantined")
    return lake


def test_the_evidence_is_that_of_one_query_after_another(lake, slept):
    """The same bytes, so also the same order, from the same queries. Some calls are throttled on the way."""
    when = {"as_of": "2026-12-22T12:05:00Z", "window_seconds": 480}
    one, many = Shared(lake), Shared(lake, busy=40)
    slowly = record_task.build(AthenaReader(one, sleep=no_sleep), CONTRACT, bid(1), **when)
    quickly = record_task.build(LiveReader(many), CONTRACT, bid(1), **when)
    assert record_task.render_json(quickly) == record_task.render_json(slowly)
    assert list(quickly["columns"]) == list(CONTRACT.columns({"drill_run", "synthetic_note"}))
    assert quickly["columns"]["recovery_seconds"]["history"]["batches"] == 3
    assert many.asked() == one.asked() and len(slept) > 0
    assert sum(sql == readers.PREVIOUS_SQL for sql, *_ in many.asked()) == 1, "looked up once for the whole task"


def test_a_column_that_fails_leaves_no_task(lake, tmp_path):
    root = tmp_path / "tasks"
    root.mkdir()
    athena = Shared(lake, broken="$.recovery_seconds'")
    with pytest.raises(ReaderError, match="^column: query_failed$"):
        record_task.record(LiveReader(athena), CONTRACT, bid(1), root=root, split="dev", as_of="2026-12-22T12:05:00Z", window_seconds=480,
                           recorded_at="2026-12-23T08:00:00Z")
    assert [path.name for path in tmp_path.iterdir()] == ["tasks"] and list(root.iterdir()) == []


class Endless:
    """The column `first` is quick, `bad` fails as soon as eight columns are being read, and every other query runs for ever."""

    def __init__(self):
        self.lock, self.full, self.sql, self.stopped = threading.Lock(), threading.Event(), {}, []

    def start_query_execution(self, *, QueryString, **more):  # noqa: N803
        with self.lock:
            query_id = f"q{len(self.sql)}"
            self.sql[query_id] = QueryString
            if len(self.endless()) == AT_ONCE:
                self.full.set()
        return {"QueryExecutionId": query_id}

    def endless(self) -> list[str]:
        """Every query but those of the first column and the one for the previous batches."""
        return [query_id for query_id, sql in self.sql.items() if "$.first'" not in sql and sql != readers.PREVIOUS_SQL]

    def get_query_execution(self, *, QueryExecutionId):  # noqa: N803
        state = "RUNNING" if QueryExecutionId in self.endless() else "SUCCEEDED"
        if "$.bad'" in self.sql[QueryExecutionId]:
            assert self.full.wait(timeout=30)
            state = "FAILED"
        return {"QueryExecution": {"Status": {"State": state}}}

    def get_query_results(self, *, QueryExecutionId, **more):  # noqa: N803
        rows = [] if self.sql[QueryExecutionId] == readers.PREVIOUS_SQL else [{"Data": [{"VarCharValue": "1"}]}]
        return {"ResultSet": {"Rows": [{"Data": [{"VarCharValue": "n"}]}, *rows]}}

    def stop_query_execution(self, *, QueryExecutionId):  # noqa: N803
        with self.lock:
            self.stopped.append(QueryExecutionId)


def read_together(athena: Endless, names: list[str]) -> None:
    reader = LiveReader(athena)
    reader.together([partial(reader.column, BATCH, name, ["drill_run"]) for name in names])


def test_the_first_error_ends_the_others_and_stops_their_queries():
    athena = Endless()
    with pytest.raises(ReaderError, match="^column: query_failed$"):  # not that of a column which was only halted
        read_together(athena, ["first", *(f"c{n}" for n in range(AT_ONCE - 1)), "bad", *(f"d{n}" for n in range(20))])
    bad = [query_id for query_id, sql in athena.sql.items() if "$.bad'" in sql]
    assert len(athena.endless()) == AT_ONCE and len(bad) == 1, "none of the waiting columns began"
    assert sorted(athena.stopped) == sorted(set(athena.endless()) - set(bad))


def test_ctrl_c_stops_every_running_query(monkeypatch):
    athena = Endless()

    def interrupted(*args, **kwargs):
        assert athena.full.wait(timeout=30)
        raise KeyboardInterrupt

    monkeypatch.setattr(live, "wait", interrupted)
    with pytest.raises(KeyboardInterrupt):
        read_together(athena, ["first", *(f"c{n}" for n in range(20))])
    assert len(athena.endless()) == AT_ONCE and sorted(athena.stopped) == sorted(athena.endless())


@pytest.mark.parametrize("error", [KeyboardInterrupt(), RuntimeError("can't start new thread")])
def test_a_stop_while_the_jobs_are_handed_over_ends_them_too(monkeypatch, error):
    """Else the pool would run every job that it has, for minutes, before the command ends."""
    submit, given = live.ThreadPoolExecutor.submit, []

    def until_the_last(pool, *job):
        given.append(job)
        if len(given) == 20:
            raise error
        return submit(pool, *job)

    monkeypatch.setattr(live.ThreadPoolExecutor, "submit", until_the_last)
    reader, ended = LiveReader(None), []

    def job(n: int) -> None:
        if n:
            reader._client.pause(30)  # as a query that runs
        ended.append(n)

    with pytest.raises(type(error)):
        reader.together([partial(job, n) for n in range(30)])
    assert ended == [0]
