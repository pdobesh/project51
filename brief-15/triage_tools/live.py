"""The live reader as the recorder uses it: patient with a network that breaks, and with several columns at a time.

    LiveReader(boto3_client).together([job, job, ...]) -> their results, in the order of the jobs

A usual batch has 95 columns and needs 289 queries (counted offline from the generator's batches). One after another they
take minutes, and 43 tasks take hours. The queries of two columns do not depend on each other, so AT_ONCE columns are read at the
same time, over one client: a boto3 client may be shared by threads.

Only the recorder imports this file. The Lambda function rl-data-tool-evidence has the plain AthenaReader, with one query at a
time and a limit of its own. The queries, the parameters and the checks of the rows are the same for both.
"""

from __future__ import annotations

import sys
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import FIRST_EXCEPTION, ThreadPoolExecutor, wait
from typing import TypeVar

from triage_tools.athena_reader import THROTTLED, AthenaReader

T = TypeVar("T")

AT_ONCE = 8                     # columns; below the 10 connections that one boto3 client keeps
CALL_WAITS = (5, 15, 30, 60)    # seconds before a call that broke on the way or was throttled is made again
LOOK_SECONDS = 0.5              # a wait without a limit would not see Ctrl+C on Windows


class Halted(Exception):
    """Another column has failed, or the owner pressed Ctrl+C. Never the reason that is reported."""


def _passing(error: Exception) -> bool:
    """An error that says nothing about the query: the connection broke or timed out, the call was throttled, or the service or a
    proxy failed. botocore's classes are told by their names, because it is not installed everywhere."""
    response = getattr(error, "response", None)
    if isinstance(response, dict):
        return response.get("Error", {}).get("Code") in THROTTLED or response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0) >= 500
    return not {"ConnectionError", "HTTPClientError"}.isdisjoint(base.__name__ for base in type(error).__mro__)


class Patient:
    """The Athena client on a network that breaks. One lost answer would throw all queries of the batch away. botocore's own
    attempts end within seconds, and they do not cover the call that renews the credentials.

    After halt() every call but the one that stops a query raises Halted, also in the middle of a wait."""

    def __init__(self, athena):
        self._athena, self._halted = athena, threading.Event()

    def halt(self) -> None:
        self._halted.set()

    def pause(self, seconds: float) -> None:
        # In slices of sleep(): Ctrl+C ends a sleep on Windows, but not the wait for an event.
        while seconds > 0 and not self._halted.is_set():
            time.sleep(min(seconds, 1.0))
            seconds -= 1.0
        if self._halted.is_set():
            raise Halted

    def start_query_execution(self, **arguments) -> dict:
        # One token for all attempts: when only the answer was lost, the next one gets the same query and not a second one.
        return self._ask("start_query_execution", ClientRequestToken=str(uuid.uuid4()), **arguments)

    def get_query_execution(self, **arguments) -> dict:
        return self._ask("get_query_execution", **arguments)

    def get_query_results(self, **arguments) -> dict:
        return self._ask("get_query_results", **arguments)

    def stop_query_execution(self, **arguments) -> dict:  # once: the reader has given up already
        return self._athena.stop_query_execution(**arguments)

    def _ask(self, operation: str, **arguments) -> dict:
        for seconds in CALL_WAITS:
            self.pause(0)
            try:
                return getattr(self._athena, operation)(**arguments)
            except Exception as error:  # noqa: BLE001 - see _passing
                if not _passing(error):
                    raise
                what = type(error).__name__  # never its text, which can hold an address or an ARN
            sys.stderr.write(f"  no answer from AWS ({what}), next attempt in {seconds} s\n")  # one write: threads share the line
            self.pause(seconds)
        return getattr(self._athena, operation)(**arguments)


class LiveReader(AthenaReader):
    """For one recording. After a failure in together() it is used up."""

    def __init__(self, athena):
        self._client = Patient(athena)
        super().__init__(self._client, sleep=self._client.pause)

    def together(self, jobs: list[Callable[[], T]]) -> list[T]:
        """The first job runs alone: it looks up the previous batches, and the others find them in the reader.

        The first error is raised. The other jobs end at their next call, and each stops its query, as in a sequential run.
        This returns only when all of them have ended, so nothing goes on in the background."""
        errors: list[BaseException] = []

        def run(job: Callable[[], T]) -> T:
            try:
                return job()
            except BaseException as error:
                errors.append(error)  # before halt(): what the others raise because of it comes later
                self._client.halt()
                raise

        first, *others = jobs
        results = [first()]
        with ThreadPoolExecutor(AT_ONCE) as pool:
            try:  # from the first job on: leaving the pool in any other way would wait until every job has run to its end
                running = [pool.submit(run, job) for job in others]
                while not errors and wait(running, timeout=LOOK_SECONDS, return_when=FIRST_EXCEPTION).not_done:
                    pass
            except BaseException:  # Ctrl+C, or no memory for another thread
                self._client.halt()
                raise
            finally:
                pool.shutdown(wait=True, cancel_futures=True)
        if errors:
            raise errors[0]
        return results + [future.result() for future in running]
