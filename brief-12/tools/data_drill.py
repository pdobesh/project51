#!/usr/bin/env python3
"""Run data drills: build a batch, send it, wait for the verdict, write one result file per run (PLAN.md D16, D17).

    python tools/data_drill.py --class <class> --runs <n>                                # dry run
    python tools/data_drill.py --class <class> --runs <n> --operator-profile <profile>   # live, the owner only
    python tools/data_drill.py recover --runs <n> [--operator-profile <profile>]         # the class bad_publish

Without --operator-profile the tool builds the batches, prints what it would do and creates no AWS client.
With it, every session uses that profile and never AWS_PROFILE.

A run ends in exactly one file under results/data-drills/, written once, when everything is known. What gave
no verdict (a time limit, Ctrl+C, an answer that cannot be read) is written as aborted, and the tool then
stops; so it does after a pipeline error. Repeat that run with the same number (--first-run): the variant follows
the number. The repeat writes files of its own; nothing is ever deleted or overwritten.
If a batch cannot be built or AWS cannot be reached before anything was sent, no run began and no file is written.

Classes with a course of their own:

* duplicate_batch   the runner first publishes the batch that the drill repeats, for variant 4 two
* late_data         all runs are sent first; then the tool waits for one dbt build that started after the last
                    publication. Ctrl+C closes them without a build
* upstream_outage   alone and last. Each run lands one valid batch, then sends nothing until the freshness
                    check reports that landing as too old. The check repeats a finding every five minutes, so
                    without a new landing the second run would only see the outage of the first
* bad_publish       ``recover``: the owner decides, starts the job ``unpublish`` and the dbt build; the runner
                    sends the corrected batch and reads the state before the bad one by time travel
* poisoned_record   belongs to Brief 15: no result file, only a small record under results/run-records/
* column_injection  the same, with its records under results/column-injection/

Exit code: 0 every run has a verdict or dry run, 1 stopped earlier, 2 wrong command line.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import signal
import sys
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ops import drill_result  # noqa: E402
from ops.drill_result import DrillError, Execution, Recovery, Run, iso, moment  # noqa: E402
from ops.render_check import load_limits  # noqa: E402
from tools import redact, send_batch  # noqa: E402

RESULTS = ROOT / "results" / "data-drills"
RECORDS = ROOT / "results" / "run-records"
WORK = ROOT / "build" / "drills"             # gitignored: the folders say which fault a batch carries
EVIDENCE = "results/data-drills/evidence"    # as the result file names it, relative to the brief's folder

WORKGROUP = "rl-data-ingest"
INGEST, FRESHNESS, UNPUBLISH = "rl-data-ingest", "rl-data-freshness", "rl-data-unpublish"
OUTAGE, RECOVERY, LATE, REPEATED = "upstream_outage", "bad_publish", "late_data", "duplicate_batch"

POLL = 15                 # seconds between two looks at Step Functions
QUERY_POLL = 1
QUERY_LIMIT = 300
START_LIMIT = 300         # a landed object starts its execution within seconds
BATCH_LIMIT = 1200        # a batch may wait 15 minutes for the lock
OWNER_LIMIT = 3600        # for the owner to start and approve the removal, and for the build after it
BUILD_LIMIT = 7200        # late_data: until the owner's build has finished
BUILD_POLL = 60           # the time comes from the row, so looking rarely loses nothing
CHECK_EVERY = 300         # the schedule of rl-data-freshness
TRIES = 3                 # of a read, before a run is given up
SKEW = timedelta(seconds=120)  # between this machine's clock and the one of AWS

PLAIN = "none"            # the generator's batch without anything unusual
TWO_EARLIER = 4           # the variant of duplicate_batch that joins two batches


class Refused(Exception):
    """Nothing was sent for this run, so it did not begin and has no result file."""


class ReadError(Exception):
    """AWS did not answer, or not in a readable way. The text is masked and meant for the terminal."""


class Stop(Exception):
    """The run gives no verdict. The text is written for the result file: no value, no name of a person."""


# --- AWS -------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Clients:
    s3: object
    athena: object
    states: object
    account: str  # part of the bucket name and of the ARNs; never printed or written


def connect(profile: str) -> Clients:
    """The only place that opens sessions. S3 comes from send_batch.py."""
    s3 = send_batch.make_client(profile)
    try:
        import boto3
        session = boto3.Session(profile_name=profile, region_name=send_batch.REGION)
        # Needs no permission. The owner need not type the account ID, and it stays out of the shell history.
        account = session.client("sts").get_caller_identity()["Account"]
        return Clients(s3, session.client("athena"), session.client("stepfunctions"), account)
    except Exception as err:
        raise ReadError(f"{type(err).__name__}: {send_batch.mask(str(err))}") from None


class Aws:
    """Every call the runner makes. bootstrap/policies/rl-data-operator.json.tftpl allows exactly these."""

    def __init__(self, clients: Clients, clock: Callable[[], datetime], sleep: Callable[[float], None]):
        self.clients, self.clock, self.sleep = clients, clock, sleep
        self.bucket = f"rl-data-raw-{clients.account}-{send_batch.REGION}"
        self.queries: list[dict] = []
        self._inputs: dict[str, dict] = {}

    def _call(self, operation, **arguments) -> dict:
        try:
            return operation(**arguments)
        except Exception as err:
            raise ReadError(f"{type(err).__name__}: {send_batch.mask(str(err))}") from None

    def patiently(self, read: Callable):
        """One lost answer must not end a run of ten minutes."""
        for left in reversed(range(TRIES)):
            try:
                return read()
            except ReadError:
                if not left:
                    raise
                self.sleep(POLL)

    def executions(self, machine: str, since: datetime, running: bool = False) -> list[dict]:
        """Executions started at ``since`` or later, oldest first."""
        arn = f"arn:aws:states:{send_batch.REGION}:{self.clients.account}:stateMachine:{machine}"
        arguments = {"stateMachineArn": arn, "maxResults": 100, **({"statusFilter": "RUNNING"} if running else {})}
        out: list[dict] = []
        while True:
            page = self._call(self.clients.states.list_executions, **arguments)
            try:
                found = [e for e in page["executions"] if e["startDate"] >= since]
                older = len(found) < len(page["executions"])
            except (KeyError, TypeError):
                raise ReadError(f"the list of executions of {machine} cannot be read") from None
            out += found
            if older or not page.get("nextToken"):
                return sorted(out, key=lambda e: e["startDate"])
            arguments["nextToken"] = page["nextToken"]

    def describe(self, arn: str) -> dict:
        return self._call(self.clients.states.describe_execution, executionArn=arn)

    def matching(self, machine: str, since: datetime, wanted: Callable[[dict], bool]) -> list[dict]:
        """Executions whose input is the wanted one. EventBridge can start two for one object."""
        out = []
        for execution in self.executions(machine, since):
            arn = execution["executionArn"]
            if arn not in self._inputs:
                try:
                    given = json.loads(self.describe(arn).get("input") or "{}")
                except (TypeError, ValueError):
                    given = None
                self._inputs[arn] = given if isinstance(given, dict) else {}
            if wanted(self._inputs[arn]):
                out.append(execution)
        return out

    def history(self, arn: str) -> list[dict]:
        events, arguments = [], {"executionArn": arn, "maxResults": 1000}
        while True:
            page = self._call(self.clients.states.get_execution_history, **arguments)
            events += page["events"]
            if not page.get("nextToken"):
                return events
            arguments["nextToken"] = page["nextToken"]

    def rows(self, sql: str) -> list[dict[str, str | None]]:
        """The answer of one query, every value a string or None. The workgroup sets the output location."""
        athena = self.clients.athena
        try:
            query = self._call(athena.start_query_execution, QueryString=sql, WorkGroup=WORKGROUP)["QueryExecutionId"]
            self.queries.append({"query_id": query, "sql": sql})
            deadline = self.clock() + timedelta(seconds=QUERY_LIMIT)
            while True:
                status = self._call(athena.get_query_execution, QueryExecutionId=query)["QueryExecution"]["Status"]
                if status["State"] == "SUCCEEDED":
                    break
                if status["State"] in ("FAILED", "CANCELLED"):
                    raise ReadError(f"query {query}: {status['State']}: {send_batch.mask(status.get('StateChangeReason') or '')}")
                if self.clock() > deadline:
                    raise ReadError(f"query {query}: not finished after {QUERY_LIMIT} s")
                self.sleep(QUERY_POLL)
            lines, arguments = [], {"QueryExecutionId": query}
            while True:
                page = self._call(athena.get_query_results, **arguments)
                lines += [[cell.get("VarCharValue") for cell in row["Data"]] for row in page["ResultSet"]["Rows"]]
                if not page.get("NextToken"):
                    break
                arguments["NextToken"] = page["NextToken"]
            header, *data = lines
            return [dict(zip(header, line, strict=True)) for line in data]
        except (KeyError, TypeError, AttributeError, ValueError) as err:
            raise ReadError(f"the answer of a query cannot be read ({type(err).__name__})") from None


# --- one run -----------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Prepared:
    """A batch on this machine, checked by send_batch.py."""
    batch: send_batch.Batch
    drill: dict      # class, variant, seed, faulty_rows, culprit_column: never leaves the machine
    folder: Path


@dataclass
class Track:
    """One batch on its way, and what has been seen of it."""
    prepared: Prepared
    role: str                       # in the evidence: drill, earlier-<n>, landing, corrected
    t_sent: str | None = None
    tried: bool = False             # the upload was started, so the object may be there
    executions: list[dict] = field(default_factory=list)
    log: list[dict] = field(default_factory=list)

    @property
    def batch(self) -> send_batch.Batch:
        return self.prepared.batch

    def final(self) -> dict | None:
        """The last row the ingest machine wrote, if it is a final one."""
        rows = sorted((r for r in self.log if r["status"] != "unpublished"), key=lambda r: moment(r["recorded_at"], "recorded_at"))
        return rows[-1] if rows and rows[-1]["status"] in drill_result.FINAL else None

    def execution(self) -> Execution | None:
        """The one that wrote the rows; before there are rows, the first one."""
        names = {r["execution_name"] for r in self.log}
        chosen = next((e for e in self.executions if e["name"] in names), next(iter(self.executions), None))
        return Execution(chosen["name"], chosen["startDate"]) if chosen else None


@dataclass
class Seen:
    """Everything observed in one run. An aborted run is written from whatever is here."""
    run: Run | None
    entry: dict
    main: Track | None              # None for upstream_outage
    others: list[Track] = field(default_factory=list)
    checks: list[dict] = field(default_factory=list)
    quarantine: list[dict] = field(default_factory=list)
    execution: Execution | None = None   # upstream_outage: of rl-data-freshness
    recovery: Recovery | None = None
    arns: list[str] = field(default_factory=list)  # executions that belong to no batch
    first_query: int = 0
    notes: dict = field(default_factory=dict)      # for the evidence

    def generated(self) -> drill_result.Batch | None:
        if self.main is None:
            return None
        b, drill = self.main.batch, self.main.prepared.drill
        return drill_result.Batch(b.batch_id, b.dt, b.key, b.object_sha256, b.row_count, drill.get("culprit_column"), drill.get("faulty_rows"))


def _sql_time(when: datetime) -> str:
    return f"TIMESTAMP '{when.astimezone(timezone.utc).replace(tzinfo=None).isoformat(sep=' ', timespec='microseconds')}'"


def _event_ids(track: Track) -> set[str]:
    return {json.loads(line)["event_id"] for line in track.batch.body.splitlines()}


def _object_key(given: dict) -> str | None:
    detail = given.get("detail")
    target = detail.get("object") if isinstance(detail, dict) else None
    return target.get("key") if isinstance(target, dict) else None


@contextmanager
def _uninterrupted() -> Iterator[None]:
    """A second Ctrl+C must not leave half a file."""
    try:
        before = signal.signal(signal.SIGINT, signal.SIG_IGN)
    except ValueError:  # not the main thread, which gets no Ctrl+C
        yield
        return
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, before)


def _generate(*arguments, **options) -> Path:
    from tools.make_batch import build
    return build(*arguments, **options)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _discard_typed() -> bool:
    """Throws away what was typed and not read yet. False: stdin is nothing that can be emptied."""
    try:
        stdin = sys.stdin.fileno()
        if os.name != "nt":
            import termios
            termios.tcflush(stdin, termios.TCIFLUSH)
            return True
        import ctypes
        import msvcrt
        kernel32, handle = ctypes.windll.kernel32, ctypes.c_void_p(msvcrt.get_osfhandle(stdin))
        if kernel32.FlushConsoleInputBuffer(handle):
            return True
        # No console but a pipe: what python.exe started from WSL or Git Bash can get.
        waiting = ctypes.c_ulong()
        while kernel32.PeekNamedPipe(handle, None, 0, None, ctypes.byref(waiting), None):
            if not waiting.value:
                return True
            os.read(stdin, waiting.value)
        return False
    except Exception:  # termios.error is not an OSError
        return False


def _ask(prompt: str) -> str:
    """input(), which an Enter typed before the question does not answer."""
    if not _discard_typed():
        print("  note: earlier input cannot be discarded here; an Enter typed before this question counts")
    if sys.stdin is None or sys.stdin.isatty():
        return input(prompt)
    # Byte by byte: a line that sys.stdin held back could not be discarded before the next question.
    print(prompt, end="", flush=True)
    line = b""
    while not line.endswith(b"\n"):
        got = os.read(sys.stdin.fileno(), 1)
        if not got:
            raise EOFError
        line += got
    return line.decode(errors="replace").rstrip("\r\n")


def _say(line: str) -> None:
    print(line, flush=True)  # through a pipe (python.exe from WSL) it would otherwise wait in a buffer


class Runner:
    def __init__(self, aws: Aws | None, *, clock=_now, sleep=time.sleep, say=_say, ask=_ask, build=_generate,
                 results: Path = RESULTS, records: Path = RECORDS, work: Path = WORK):
        self.aws, self.clock, self.sleep, self.say, self.ask, self.build = aws, clock, sleep, say, ask, build
        self.results, self.records, self.work = results, records, work
        self.limits = load_limits()
        catalogue = yaml.safe_load(send_batch.CATALOGUE.read_text(encoding="utf-8"))
        self.classes, self.foreign, self.source = catalogue["classes"], catalogue["foreign_classes"], catalogue["source"]

    # --- building ---

    def _batch(self, role: str, folder: Path, fault: str, variant: int, seed: int, now: datetime, **more) -> Track:
        try:
            path = Path(self.build(fault, variant, seed, folder / role, now=now, **more))
            batch = send_batch.check(path, self.limits)
            drill = json.loads((path / send_batch.MANIFEST).read_text(encoding="utf-8"))["drill"]
            if batch.source != self.source:
                raise ValueError("the batch has another source than the catalogue")
        except send_batch.BatchError as err:
            raise Refused(f"the generated batch must not be sent: {'; '.join(err.reasons)}") from None
        except Exception as err:  # the generator's own errors included
            raise Refused(f"the batch could not be built: {type(err).__name__}: {err}") from None
        return Track(Prepared(batch, drill, path), role)

    def prepare(self, cls: str, number: int, seed: int, dry: bool = False) -> Seen:
        """Every batch of one run, before anything is sent."""
        started = self.clock()
        name = f"{started:%Y%m%dT%H%M%SZ}-{cls}-{number}"
        folder = self.work / (f"dry-{name}" if dry else name)
        entry = self.classes.get(cls) or self.foreign[cls]
        if cls == OUTAGE:
            return Seen(Run(started, cls, number, self.source, f"{EVIDENCE}/{name}"), entry, None,
                        [self._batch("landing", folder, PLAIN, 1, seed, started)])
        variant = (number - 1) % len(entry["variants"]) + 1
        others = []
        if cls == REPEATED:
            others = [self._batch(f"earlier-{n}", folder, PLAIN, 1, seed + n, started) for n in range(2 if variant == TWO_EARLIER else 1)]
            main = self._batch("drill", folder, cls, variant, seed, started, previous=[o.prepared.folder for o in others])
            if not _event_ids(main) <= set().union(*map(_event_ids, others)):  # such an event would be new, and inserting it right
                raise Refused(f"variant {variant}: the batch holds events that no earlier batch of this run holds")
        else:
            main = self._batch("drill", folder, cls, variant, seed, started)
        if cls == RECOVERY:
            others = [self._batch("corrected", folder, cls, variant, seed, started, corrected=True)]
        run = None if cls in self.foreign else Run(started, cls, number, self.source, f"{EVIDENCE}/{name}", variant, seed)
        return Seen(run, entry, main, others)

    def dry_run(self, cls: str, numbers: Sequence[int], seed_base: int) -> None:
        for number in numbers:
            seen = self.prepare(cls, number, seed_base + number - 1, dry=True)
            self.say(f"{cls} run {number}: would send")
            for track in sorted([*seen.others, *([seen.main] if seen.main else [])], key=lambda t: t.role == "corrected"):
                b = track.batch
                self.say(f"  {track.role:<11}{b.key}  rows {b.row_count}  sha256 {b.object_sha256}")
        after = {OUTAGE: "send nothing and wait for the freshness check to report it",
                 LATE: "after the last run wait for a dbt build",
                 RECOVERY: "ask for the decision after the first batch, wait for the removal, then send the corrected one"}
        self.say(f"then: {after.get(cls, 'wait for the final status')}")
        self.say("dry run, nothing was sent; --operator-profile <profile> would send. A live run builds its batches anew.")

    # --- sending and waiting ---

    def _put(self, track: Track) -> None:
        track.tried = True
        try:
            track.t_sent = send_batch.send(self.aws.clients.s3, self.aws.bucket, track.batch).t_sent
        except send_batch.SendError as err:
            self.say(f"not sent: {err}")
            raise Stop("the upload failed; the object may or may not have landed") from None
        self.say(f"  sent {track.batch.key} at {track.t_sent}")

    def _read_log(self, track: Track) -> None:
        track.log = self.aws.patiently(lambda: self.aws.rows(f"SELECT * FROM rl_ops.ops_batches WHERE batch_id = '{track.batch.batch_id}'"))

    def _follow(self, track: Track, patient: bool = False) -> dict:
        """Wait until the batch has a final status; returns that row.

        Step Functions is asked, not Athena: the calls are free, and an execution that ended has written its rows.
        ``patient``: read errors do not end the wait, only the limit does."""
        since = moment(track.t_sent, "t_sent")
        begun = self.clock()
        while True:
            try:
                track.executions = self.aws.patiently(lambda: self.aws.matching(INGEST, since - SKEW, lambda i: _object_key(i) == track.batch.key))
                waited = (self.clock() - begun).total_seconds()
                if track.executions and all(e["status"] != "RUNNING" for e in track.executions):
                    self._read_log(track)
                    if final := track.final():
                        self.say(f"  {track.batch.batch_id}: {final['status']}")
                        return final
                    # A second delivery of the event ends at once and says nothing about the first one.
                    if {r["execution_name"] for r in track.log} <= {e["name"] for e in track.executions}:
                        raise Stop("the execution ended and left no final status of the batch")
                if not track.executions and waited >= START_LIMIT:
                    raise Stop(f"no execution started within {START_LIMIT} s after the upload")
                if waited >= BATCH_LIMIT:
                    self._read_log(track)
                    raise Stop(f"no final status within {BATCH_LIMIT} s")
            except ReadError as err:
                if not patient:
                    raise
                self.say(f"  {err}; still waiting for the batch")
                if (self.clock() - begun).total_seconds() >= BATCH_LIMIT:
                    raise Stop(f"AWS could not be read at the end of the {BATCH_LIMIT} s after the upload; the final status of the batch is not known") from None
            self.sleep(POLL)

    def _publish_first(self, track: Track, patient: bool = False) -> dict:
        self._put(track)
        final = self._follow(track, patient)
        if final["status"] != "published" or final["rows_inserted"] in (None, "0"):
            raise Stop("a valid batch that this run builds on was not published")
        return final

    def _read_findings(self, seen: Seen) -> None:
        batch_id = seen.main.batch.batch_id
        seen.checks = self.aws.patiently(lambda: self.aws.rows(f"SELECT * FROM rl_ops.ops_dq_results WHERE batch_id = '{batch_id}'"))
        seen.quarantine = self.aws.patiently(lambda: self.aws.rows(f"SELECT * FROM rl_ops.ops_quarantine WHERE batch_id = '{batch_id}'"))

    def _releases(self, since: datetime) -> list[dict]:
        return self.aws.rows(f"SELECT started_at, finished_at FROM rl_ops.ops_releases WHERE started_at >= {_sql_time(since)}")

    # --- the courses ---

    def _judged(self, seen: Seen, releases: Sequence[dict] | None = None) -> dict:
        return drill_result.batch_run(seen.run, seen.entry, seen.generated(), seen.main.t_sent, seen.main.execution(), seen.main.log,
                                      seen.checks, seen.quarantine, releases=releases, recovery=seen.recovery)

    def _batch_course(self, seen: Seen) -> dict:
        for earlier in seen.others:
            self._publish_first(earlier)
        self._put(seen.main)
        self._follow(seen.main)
        self._read_findings(seen)
        # Without a build for now: a result that cannot be written should be known before the wait.
        return self._judged(seen, releases=[] if seen.run.drill_class == LATE else None)

    def _outage_course(self, seen: Seen) -> dict:
        landing, source = seen.others[0], seen.run.source
        self._publish_first(landing)
        landed = moment(landing.log[0]["landed_at"], "landed_at")
        deadline = landed + timedelta(seconds=2 * seen.entry["limit_seconds"])
        self.say(f"  nothing is sent from here on; waiting for the freshness check until {deadline:%H:%M:%S} UTC at the latest")

        def findings() -> list[dict]:
            """Rows about this landing. A check that ran while the batch was being registered still
            reported the outage before it: its age is then more than the time since this landing."""
            rows = self.aws.patiently(lambda: self.aws.rows(
                f"SELECT * FROM rl_ops.ops_dq_results WHERE check_name = 'freshness' AND source = '{source}' AND recorded_at >= {_sql_time(landed)}"))
            return [r for r in rows if float(r["metric_value"]) <= (moment(r["recorded_at"], "recorded_at") - landed).total_seconds() + 2]

        read: set[str] = set()
        while True:
            for listed in self.aws.patiently(lambda: self.aws.executions(FRESHNESS, landed)):
                if listed["status"] == "RUNNING":
                    break  # in their order: the first report counts
                arn = listed["executionArn"]
                if arn in read:
                    continue
                told = self.aws.patiently(lambda: self.aws.describe(arn))
                read.add(arn)
                output = told.get("output") if told["status"] == "SUCCEEDED" else None
                stale = json.loads(output).get("stale") if output else None
                about = moment(stale["last_landed_at"], "last_landed_at") if stale else None
                if about and about < landed.replace(microsecond=0):
                    continue  # still the outage before this landing
                seen.execution = Execution(told["name"], told["startDate"], told["stopDate"], output)
                seen.arns = [arn]
                if about and about > landed:
                    raise Stop("another batch of the source landed during the run")
                if stale or output is None:
                    # A check can fail after it has written its finding. Then that was the first report.
                    seen.checks = [r for r in findings() if moment(r["recorded_at"], "recorded_at") <= moment(told["stopDate"], "stopDate")]
                    if stale or seen.checks:
                        return drill_result.outage_run(seen.run, seen.entry, seen.execution, seen.checks)
            strangers = self.aws.patiently(lambda: self.aws.matching(INGEST, landing.execution().started, lambda i: _object_key(i) != landing.batch.key))
            if strangers:
                raise Stop("another batch was sent during the run")
            if self.clock() >= deadline:
                if seen.execution is None:
                    raise Stop("no freshness check finished during the run")
                return drill_result.outage_run(seen.run, seen.entry, seen.execution, seen.checks)
            self.sleep(POLL)

    def _recovery_course(self, seen: Seen) -> dict:
        bad, corrected = seen.main, seen.others[0]
        batch_id = bad.batch.batch_id
        seen.recovery = Recovery()
        self._put(bad)
        final = self._follow(bad)
        self._read_findings(seen)
        if final["status"] != "published":
            return self._judged(seen)
        if final["rows_inserted"] in (None, "0"):
            raise Stop("the batch was published without a new row, so there is nothing to remove")
        if final["snapshot_before"] is None:
            raise Stop("the table has no snapshot before this batch, so its earlier state cannot be read")

        self.say(f"  The wrong batch {batch_id} is public. Removing it is your decision.")
        try:
            self.ask("  Press Enter at the moment you decide, and only then start the job: ")
        except EOFError:
            raise Stop("nobody was there to decide on the removal") from None
        seen.recovery = replace(seen.recovery, decided=self.clock())
        self.say(f"  Now run the job `unpublish` of dbt-deploy.yml with batch_id {batch_id} and approve it. Waiting for the removal.")
        removed = self._wait_for_removal(seen)
        self._publish_first(corrected, patient=True)
        seen.recovery = replace(seen.recovery, corrected=corrected.final())
        self._time_travel(seen, final, removed)

        gone, begun = moment(removed["recorded_at"], "recorded_at"), self.clock()
        self.say("  The corrected batch is published. Waiting for the dbt build of the job.")
        while True:
            unseen = False
            try:
                releases = self.aws.patiently(lambda: self._releases(gone))
                seen.recovery = replace(seen.recovery, releases=releases)
                if releases:
                    return self._judged(seen)
            except ReadError as err:
                unseen = True
                self.say(f"  {err}; still waiting for the build")
            if (self.clock() - begun).total_seconds() >= OWNER_LIMIT:
                if unseen:
                    raise Stop(f"AWS could not be read at the end of the {OWNER_LIMIT} s wait for the dbt build; whether one ran after the removal is not known")
                raise Stop(f"no dbt build after the removal within {OWNER_LIMIT} s")
            self.sleep(BUILD_POLL)

    def _wait_for_removal(self, seen: Seen) -> dict:
        """The owner is removing a public batch, so a lost connection does not end the wait; only the limit does."""
        decided, batch_id, read = seen.recovery.decided, seen.main.batch.batch_id, set()
        while True:
            unseen = False
            try:
                for execution in self.aws.patiently(lambda: self.aws.matching(UNPUBLISH, decided - SKEW, lambda i: i.get("batch_id") == batch_id)):
                    arn = execution["executionArn"]
                    if execution["status"] == "RUNNING" or arn in read:
                        continue
                    self._read_log(seen.main)
                    read.add(arn)  # only now: an execution whose rows could not be read is looked at again
                    seen.arns.append(arn)
                    if removed := next((r for r in seen.main.log if r["status"] == "unpublished"), None):
                        return removed
                    self.say(f"  the removal ended as {execution['status']} and removed nothing; see section 7 of docs/runbooks/data-quarantine.md")
            except ReadError as err:
                unseen = True
                self.say(f"  {err}; still waiting for the removal")
            if (self.clock() - decided).total_seconds() >= OWNER_LIMIT:
                if unseen:
                    raise Stop(f"AWS could not be read at the end of the {OWNER_LIMIT} s after the decision; whether the batch was removed is not known")
                raise Stop(f"the batch was not removed within {OWNER_LIMIT} s after the decision")
            self.sleep(POLL)

    def _time_travel(self, seen: Seen, published: dict, removed: dict) -> None:
        """The proof of D17. By snapshot and not on the current table, which already holds the corrected batch."""
        proof, begun = {}, self.clock()
        for name, snapshot in (("before_the_batch", published["snapshot_before"]), ("with_the_batch", published["snapshot_after"]),
                               ("after_the_removal", removed["snapshot_after"])):
            if snapshot is None:
                continue
            sql = (f"SELECT count(*) AS all_rows, count_if(batch_id = '{seen.main.batch.batch_id}') AS batch_rows "
                   f"FROM rl_stg.stg_events FOR VERSION AS OF {int(snapshot)}")
            while True:
                try:
                    [row] = self.aws.patiently(lambda: self.aws.rows(sql))
                    break
                except ReadError as err:  # one limit for the three reads together
                    self.say(f"  {err}; still trying to read the earlier state")
                    if (self.clock() - begun).total_seconds() >= OWNER_LIMIT:
                        raise Stop(f"the earlier state of the table could not be read within {OWNER_LIMIT} s") from None
                    self.sleep(BUILD_POLL)
            proof[name] = {"snapshot": int(snapshot), "all_rows": int(row["all_rows"]), "batch_rows": int(row["batch_rows"])}
        seen.notes["time_travel"] = proof
        before, after = proof["before_the_batch"], proof.get("after_the_removal")
        if before["batch_rows"]:
            raise Stop("the snapshot before the batch already holds rows of it")
        seen.recovery = replace(seen.recovery, time_travel_count=str(before["all_rows"]))
        if after and after["all_rows"] != before["all_rows"]:
            self.say(f"  note: {before['all_rows']} rows before the batch, {after['all_rows']} after its removal")

    # --- writing ---

    def _public(self, value) -> str:
        """JSON for the repository: no ARN, no bucket, no account ID, and what tools/redact.py knows."""
        account = re.escape(self.aws.clients.account)

        def clean(v):
            if isinstance(v, dict):
                return {k: clean(x) for k, x in v.items()}
            if isinstance(v, (list, tuple)):
                return [clean(x) for x in v]
            if isinstance(v, datetime):
                return iso(moment(v, "time"))
            if not isinstance(v, str):
                return v
            v = re.sub(r"arn:aws[^\s\"'<>\\,]*", "<arn>", v)
            return re.sub(rf"[a-z0-9.-]*{account}[a-z0-9.-]*", "<bucket>", v)

        text, _ = redact.mask(json.dumps(clean(value), indent=1, ensure_ascii=False, default=str) + "\n")
        if redact.mask(text)[1]:
            raise ValueError("the masked text would not pass tools/redact.py --check")
        return text

    def _evidence(self, seen: Seen, reason: str | None) -> None:
        folder = self.results / "evidence" / seen.run.evidence.rsplit("/", 1)[1]
        tracks = [t for t in (*seen.others, seen.main) if t and t.tried]
        arns = [*(e["executionArn"] for t in tracks for e in t.executions), *seen.arns]
        contents = {"run.json": {
            "batches": [{"role": t.role, "batch_id": t.batch.batch_id, "key": t.batch.key, "t_sent": t.t_sent,
                         "status": (t.log and (t.final() or {}).get("status")) or None} for t in tracks],
            "executions": [arn.rsplit(":", 1)[1] for arn in arns],
            "queries": self.aws.queries[seen.first_query:], "abort_reason": reason, **seen.notes}}
        try:
            for number, arn in enumerate(arns, 1):
                contents[f"history-{number}.json"] = self.aws.history(arn)
        except (ReadError, KeyError, TypeError, KeyboardInterrupt) as err:
            contents["run.json"]["history"] = "incomplete"
            self.say(f"  the execution history is incomplete ({type(err).__name__})")
        with _uninterrupted():
            folder.mkdir(parents=True)  # a folder that exists belongs to another run
            for name, content in contents.items():
                with (folder / name).open("x", encoding="utf-8", newline="\n") as file:
                    file.write(self._public(content))

    def _write(self, seen: Seen, result: dict) -> dict:
        try:
            self._evidence(seen, result.get("abort_reason"))
        except (OSError, ValueError) as err:
            self.say(f"  the evidence was not written ({type(err).__name__})")
        with _uninterrupted():
            path = drill_result.write(result, self.results)
        self.say(f"  {result['final_status']}, caught at {result['caught_at_stage']}, label {result['label']}: {path.name}")
        return result

    def _record(self, seen: Seen, final_status: str) -> None:
        """For Brief 15. It names neither the class nor the label, because its reader must not know them."""
        track = seen.main
        final = track.final() if track.log else None
        record = {"batch_id": track.batch.batch_id, "key": track.batch.key, "t_sent": track.t_sent,
                  "t_final": iso(moment(final["recorded_at"], "recorded_at")) if final else None, "final_status": final_status}
        folder = self.records.parent / seen.entry["records"] if "records" in seen.entry else self.records
        with _uninterrupted():
            folder.mkdir(parents=True, exist_ok=True)
            with (folder / f"{track.batch.batch_id}.json").open("x", encoding="utf-8", newline="\n") as file:
                file.write(json.dumps(record, indent=2) + "\n")
        self.say(f"  {final_status}: record {folder.name}/{track.batch.batch_id}.json")
        if "records" in seen.entry:  # whoever labels the task needs the old name, and the record must not hold it
            self.say(f"  renamed field: {track.prepared.drill['culprit_column']}")

    def _aborted(self, seen: Seen, reason: str) -> dict:
        """With as many of the observations as give a valid file: rows can be the reason for the abort."""
        track, known = seen.main, {}
        if track is None:
            known = {"execution": seen.execution, "checks": seen.checks if seen.execution else ()}
        else:
            known = {"batch": seen.generated(), "t_sent": track.t_sent, "execution": track.execution()}
        rows = {} if track is None else {"log": track.log, "checks": seen.checks, "quarantine": seen.quarantine}
        for facts in ({**known, **rows, "recovery": seen.recovery}, known, {k: known[k] for k in ("batch", "t_sent") if k in known}):
            try:
                return drill_result.aborted(seen.run, seen.entry, reason, **facts)
            except (DrillError, KeyError, TypeError, ValueError):
                continue
        return drill_result.aborted(seen.run, seen.entry, reason)

    # --- a series ---

    def _may_begin(self, cls: str) -> None:
        """Everything that can be known before the first byte is sent."""
        now = self.clock()
        if cls != OUTAGE:
            self.aws.executions(INGEST, now)  # an expired login ends here, not after the upload
        else:
            for machine in (INGEST, UNPUBLISH):
                if self.aws.executions(machine, datetime.min.replace(tzinfo=timezone.utc), running=True):
                    raise Refused(f"an execution of {machine} is running; this class runs alone")
            if not self.aws.executions(FRESHNESS, now - timedelta(seconds=2 * CHECK_EVERY)):
                raise Refused(f"no freshness check started in the last {2 * CHECK_EVERY} s: is the schedule on?")
        if cls in (LATE, RECOVERY):
            self._releases(now)  # the table belongs to Brief 11 and must exist

    def _one(self, cls: str, number: int, seed: int) -> tuple[Seen, dict | None]:
        """One run from its first batch to its result. Writes nothing; Refused means that nothing was sent."""
        try:
            self._may_begin(cls)
        except ReadError as err:
            raise Refused(f"AWS cannot be read, so nothing was sent: {err}") from None
        seen = self.prepare(cls, number, seed)
        seen.first_query = len(self.aws.queries)
        self.say(f"{cls} run {number}")
        try:
            if cls in self.foreign:
                self._put(seen.main)
                self._follow(seen.main)
                return seen, None
            course = {OUTAGE: self._outage_course, RECOVERY: self._recovery_course}.get(cls, self._batch_course)
            return seen, course(seen)
        except KeyboardInterrupt:
            reason = "interrupted by the owner"
        except Stop as err:
            reason = str(err)
        except ReadError as err:
            self.say(f"  {err}")
            reason = "AWS did not give a readable answer"
        except DrillError as err:  # its text names tables and columns, never a value
            self.say(f"  {err}")
            seen.notes["problem"] = str(err)
            reason = "the observed rows do not give a valid result; the evidence says why"
        except Exception as err:  # something was sent, so whatever happened needs a file
            self.say(f"  {type(err).__name__}: {send_batch.mask(str(err))}")
            reason = f"the runner stopped on an unexpected error ({type(err).__name__})"
        self.say(f"  aborted: {reason}")
        if cls == RECOVERY and seen.main.tried and not any(r["status"] == "unpublished" for r in seen.main.log):
            self.say(f"  The wrong batch {seen.main.batch.batch_id} may be public: section 7 of docs/runbooks/data-quarantine.md")
        return seen, ({"final_status": "aborted"} if cls in self.foreign else self._aborted(seen, reason))

    def _close_late(self, waiting: list[tuple[Seen, dict]]) -> None:
        """One build that started after the last publication corrects the marts for all runs before it."""
        finals = [moment(result["t_final"], "t_final") for _, result in waiting]
        first, last, begun, releases = min(finals), max(finals), self.clock(), []
        self.say(f"Start dbt-deploy.yml now, not before {last + drill_result.MART_MARGIN:%H:%M:%S} UTC. Waiting for the build; Ctrl+C closes the runs without one.")
        try:
            while True:
                try:
                    releases = self.aws.patiently(lambda: self._releases(first))
                    if drill_result.mart_correction(last, releases)["t_marts_corrected"]:
                        break
                except ReadError as err:  # the results exist only in memory, so a lost connection must not close them
                    self.say(f"  {err}; still waiting for the build")
                if (self.clock() - begun).total_seconds() >= BUILD_LIMIT:
                    self.say(f"no build seen within {BUILD_LIMIT} s; the runs are closed without one")
                    break
                self.sleep(BUILD_POLL)
        except (KeyboardInterrupt, DrillError) as err:
            self.say(f"the runs are closed with the builds known so far ({type(err).__name__})")
        for seen, result in waiting:
            try:
                result = self._judged(seen, releases=releases)
            except DrillError:
                pass  # a build row that cannot be read: the result without a build is valid already
            self._write(seen, result)

    def series(self, cls: str, numbers: Sequence[int], seed_base: int) -> int:
        """Exit code. Stops after the first run without a verdict: the next one would most likely end the same way."""
        waiting: list[tuple[Seen, dict]] = []
        code = 0
        for done, number in enumerate(numbers):
            # the variant follows the run number, so a run without a verdict is repeated under the same one
            again = f"--first-run {number} --runs {len(numbers) - done}"
            try:
                seen, result = self._one(cls, number, seed_base + number - 1)
            except (Refused, KeyboardInterrupt) as err:
                self.say(f"run {number} did not begin: {err or 'interrupted'}")
                self.say(f"when that is solved, continue with {again}")
                code = 1
                break
            if cls in self.foreign:
                status = result["final_status"] if result else seen.main.final()["status"]
                self._record(seen, status)
            elif cls == LATE and result["final_status"] == "published":
                waiting.append((seen, result))
                continue
            else:
                status = self._write(seen, result)["final_status"]
            if status in ("aborted", "error"):
                self.say(f"stopped after run {number}; look at it, then repeat it and do the rest with {again}")
                code = 1
                break
        if waiting:
            self._close_late(waiting)
        return code


def main(argv: list[str] | None = None) -> int:
    catalogue = yaml.safe_load(send_batch.CATALOGUE.read_text(encoding="utf-8"))
    classes = [*catalogue["classes"], *catalogue["foreign_classes"]]
    ap = argparse.ArgumentParser(allow_abbrev=False, description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("mode", nargs="?", choices=["recover"], help=f"the recovery drill, class {RECOVERY}")
    ap.add_argument("--class", dest="cls", choices=classes, help="class of drills/data/catalogue.yaml")
    ap.add_argument("--runs", type=int, required=True, help="number of runs; the variants take turns")
    ap.add_argument("--first-run", type=int, default=1, help="number of the first run, to continue a series (default 1)")
    ap.add_argument("--seed-base", type=int, default=None, help="seed of run 1 (default: from the clock, so that no batch ID comes twice)")
    ap.add_argument("--operator-profile", default=None, help="AWS profile of the operator role; without it nothing is sent")
    args = ap.parse_args(argv)
    if args.mode == "recover":
        if args.cls not in (None, RECOVERY):
            ap.error(f"recover is only for {RECOVERY}")
        args.cls = RECOVERY
    elif args.cls is None:
        ap.error("--class is required")
    elif args.cls == RECOVERY:
        ap.error(f"{RECOVERY} needs its recovery: use the mode recover")
    if args.runs < 1 or args.first_run < 1 or (args.seed_base is not None and args.seed_base < 0):
        ap.error("--runs and --first-run start at 1, --seed-base at 0")
    if args.operator_profile is not None and not args.operator_profile.strip():
        ap.error("--operator-profile is empty")  # boto3 could fall back to another profile

    numbers = range(args.first_run, args.first_run + args.runs)
    seed_base = int(_now().timestamp()) if args.seed_base is None else args.seed_base
    print(f"seed base {seed_base}")
    try:
        if args.operator_profile is None:
            Runner(None).dry_run(args.cls, numbers, seed_base)
            return 0
        aws = Aws(connect(args.operator_profile), _now, time.sleep)
    except (Refused, ReadError, send_batch.SendError) as err:
        print(f"nothing was sent: {err}", file=sys.stderr)
        return 1
    return Runner(aws).series(args.cls, numbers, seed_base)


if __name__ == "__main__":
    sys.exit(main())
