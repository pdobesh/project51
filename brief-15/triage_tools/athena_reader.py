"""The live reader: the rows of one batch from Athena (docs/interfaces.md, section 8). The queries are in readers.py.

    AthenaReader(boto3_client, remaining=seconds_left).column(batch, "run", ["drill_run"]) -> ColumnRows

One query runs at a time: start, poll, read all pages. The workgroup is enforced and has managed query results, so
no call names an output location (../brief-14/gateway/functions/metric/athena.py). Every value goes as an execution
parameter, written as an SQL literal.

Every failure of the source is a ReaderError "<method>: <code>". The code is one of these, or the one AWS gave:

    query_failed, query_cancelled   the final state of the query
    scan_limit                      the workgroup stopped it: it read too many bytes
    timeout                         too little time left to start, to go on or to read the next page
    too_many_rows                   more than MAX_ROWS; a part of the rows would look like all of them
    no_rows                         the batch has rows, but the raw table shows none (a day outside its projection
                                    gives no error, and every field would look lost)
    answer_source, wrong_batch,     no query was sent: the source names the classes, or the ID or the column name does
    wrong_name                      not have its form

Athena's own reason is left out, because it can quote a value or a path. The query ID leads to it. A throttled call is
tried once more here, because the client of the function has a single attempt: with more of them one slow call could
take the time that is needed to stop the query.

A reader belongs to one tool call or one recording: it remembers the previous batches, so that they are looked up
once and not once per column. boto3 is not imported: the client is passed in.
"""

from __future__ import annotations

import itertools
import re
import time
from collections.abc import Callable
from datetime import datetime, timedelta

from triage_tools import readers, vocabulary
from triage_tools.readers import ColumnRows, ReaderError, Rows

POLL_SECONDS = (0.2, 0.3, 0.5, 0.5, 1.0)  # then 1.0 for the rest
WAIT_SECONDS = 120.0   # for one query, also when nobody limits the reader
CALL_SECONDS = 6.0     # the longest one AWS call may take when the caller has a limit (the function's client settings)
RESERVE_SECONDS = 2 * CALL_SECONDS + 3.0  # before every call: a call that hangs, the one that stops the query, the answer
THROTTLED = {"ThrottlingException", "TooManyRequestsException", "Throttling"}
PAGE_ROWS = 1000       # the most that GetQueryResults returns, with the header
MAX_ROWS = 5000
BATCH_ID = re.compile(r"[0-9a-f]{16}")
CODE = re.compile(r"[A-Za-z0-9_.]{1,64}")
SCAN_LIMIT_TEXT = "bytes scanned limit"  # in Athena's reason when the workgroup's limit cancels a query


def _literal(value: str) -> str:
    """Athena takes an execution parameter as an SQL literal in text form."""
    return "'" + value.replace("'", "''") + "'"


def _code(error: Exception) -> str:
    """The code of an AWS error, or the class name of any other one. Its message can hold an ARN."""
    response = getattr(error, "response", None)
    code = response.get("Error", {}).get("Code") if isinstance(response, dict) else None
    return code if isinstance(code, str) and CODE.fullmatch(code) else type(error).__name__


class AthenaReader:
    def __init__(self, athena, *, workgroup: str = "rl-data-agent", remaining: Callable[[], float] | None = None,
                 sleep: Callable[[float], None] = time.sleep):
        self._athena, self._workgroup, self._remaining, self._sleep = athena, workgroup, remaining, sleep
        self._previous: dict[str, list[dict]] = {}

    # --- the protocol ---------------------------------------------------------------------------------------

    def batch(self, batch_id: str) -> Rows:
        return self._run("batch", readers.BATCH_SQL, [batch_id])

    def validation(self, batch: dict) -> Rows:
        return self._run("validation", readers.VALIDATION_SQL, self._batch("validation", batch))

    def checks(self, batch: dict) -> Rows:
        return self._run("checks", readers.CHECKS_SQL, self._batch("checks", batch))

    def fields(self, batch: dict) -> Rows:
        found = self._run("fields", readers.FIELDS_SQL, self._raw_rows("fields", batch))
        if not found.rows and batch["row_count"]:
            raise ReaderError("fields: no_rows")
        return found

    def recent(self, batch: dict, as_of: str, days: int) -> Rows:
        first = (datetime.fromisoformat(as_of) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        return self._run("recent", readers.RECENT_SQL, [self._source("recent", batch), first, as_of])

    def column(self, batch: dict, name: str, event_types: list[str] | None) -> ColumnRows:
        """The ID is that of the query over the statistics: the numbers are what an answer is grounded in."""
        rows = self._raw_rows("column", batch)
        types = [] if event_types is None else [",".join(event_types)]
        stats = self._run("column", readers.render(readers.COLUMN_SQL, name, event_types), [*rows, *types])
        values = []
        if readers.has_strings(name, event_types):
            values = self._run("column", readers.render(readers.VALUES_SQL, name, event_types), [*rows, *types]).rows
        return ColumnRows(stats.query_id, stats.rows[0], self._history(batch, name, event_types, types), values)

    def _history(self, batch: dict, name: str, event_types: list[str] | None, types: list[str]) -> dict:
        batch_id = batch["batch_id"]
        if batch_id not in self._previous:
            self._previous[batch_id] = self._run("column", readers.PREVIOUS_SQL, [batch["source"], batch_id, batch["landed_at"]]).rows
        previous = self._previous[batch_id]
        if not previous:
            return {"batches": 0, "null_rate": None, "median": None, "spread": None}
        # The text has a fixed number of places. With fewer batches some are named twice, which reads them once.
        places = list(itertools.islice(itertools.cycle(previous), readers.HISTORY_BATCHES))
        parameters = [batch["source"], *(row["dt"] for row in places), *(row["batch_id"] for row in places), *types]
        return self._run("column", readers.render(readers.HISTORY_SQL, name, event_types), parameters).rows[0]

    # --- parameters -----------------------------------------------------------------------------------------

    def _source(self, method: str, batch: dict) -> str:
        if batch["source"] in vocabulary.ANSWER_SOURCES:
            raise ReaderError(f"{method}: answer_source")
        return batch["source"]

    def _batch(self, method: str, batch: dict) -> list[str]:
        return [self._source(method, batch), batch["dt"], batch["batch_id"]]

    def _raw_rows(self, method: str, batch: dict) -> list[str]:
        """The object of the batch in rl_raw.events. The ID goes into a LIKE pattern: a % would read other batches."""
        source, day, batch_id = self._batch(method, batch)
        if not BATCH_ID.fullmatch(batch_id):
            raise ReaderError(f"{method}: wrong_batch")
        return [source, day, f"%/batch={batch_id}/%"]

    # --- one query ------------------------------------------------------------------------------------------

    def _run(self, method: str, sql: str, parameters: list[str]) -> Rows:
        self._need_time(method)
        started = self._call(method, "start_query_execution", QueryString=sql, WorkGroup=self._workgroup,
                             ExecutionParameters=[_literal(value) for value in parameters])
        query_id = started["QueryExecutionId"]
        self._wait(method, query_id)
        return Rows(query_id, self._read(method, query_id))

    def _wait(self, method: str, query_id: str) -> None:
        """Until the query has succeeded. When this gives up earlier, for whatever reason, the query is stopped:
        nobody would read its result, and it would go on scanning."""
        waited, running = 0.0, True
        try:
            for pause in itertools.chain(POLL_SECONDS, itertools.repeat(POLL_SECONDS[-1])):
                self._need_time(method)
                status = self._call(method, "get_query_execution", QueryExecutionId=query_id)["QueryExecution"]["Status"]
                if status["State"] in ("SUCCEEDED", "FAILED", "CANCELLED"):
                    running = False
                    break
                if waited + pause > WAIT_SECONDS:
                    raise ReaderError(f"{method}: timeout")
                self._sleep(pause)
                waited += pause
        finally:
            if running:
                self._stop(query_id)
        if status["State"] != "SUCCEEDED":
            limit = SCAN_LIMIT_TEXT in str(status.get("StateChangeReason", "")).lower()
            raise ReaderError(f"{method}: {'scan_limit' if limit else 'query_' + status['State'].lower()}")

    def _stop(self, query_id: str) -> None:
        try:
            self._athena.stop_query_execution(QueryExecutionId=query_id)
        except Exception:  # noqa: BLE001 - what led here is the error to report
            pass

    def _read(self, method: str, query_id: str) -> list[dict]:
        header, rows, more = None, [], {}
        while True:
            self._need_time(method)
            page = self._call(method, "get_query_results", QueryExecutionId=query_id, MaxResults=PAGE_ROWS, **more)
            cells = [[cell.get("VarCharValue") for cell in row["Data"]] for row in page["ResultSet"]["Rows"]]
            if header is None:  # the first row of the first page, and of no other
                header = cells.pop(0)
            rows += [dict(zip(header, row, strict=True)) for row in cells]
            if len(rows) > MAX_ROWS:
                raise ReaderError(f"{method}: too_many_rows")
            if not page.get("NextToken"):
                return rows
            more = {"NextToken": page["NextToken"]}

    def _need_time(self, method: str) -> None:
        if self._remaining is not None and self._remaining() < RESERVE_SECONDS:
            raise ReaderError(f"{method}: timeout")

    def _call(self, method: str, operation: str, **arguments) -> dict:
        for last in (False, True):
            try:
                return getattr(self._athena, operation)(**arguments)
            except Exception as error:  # noqa: BLE001 - botocore's classes cannot be named without importing it
                code = _code(error)
            if last or code not in THROTTLED:
                raise ReaderError(f"{method}: {code}") from None
            self._sleep(POLL_SECONDS[-1])
            self._need_time(method)
