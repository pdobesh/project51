"""A small AWS for tests/test_data_drill.py: a clock, S3, Step Functions and Athena in memory.

Time moves only when the runner sleeps. A landed object starts an execution; what the pipeline makes of it is
the test's choice (``World.outcome``). Every call outside bootstrap/policies/rl-data-operator.json.tftpl
is refused here too, because the fake has no such method. Nothing here is a measurement.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from test_pipeline_sql import table_columns

ACCOUNT = "111122223333"
BUCKET = f"rl-data-raw-{ACCOUNT}-eu-north-1"
SOURCE = "synthetic_drills"
START = datetime(2000, 1, 1, 12, tzinfo=timezone.utc)
COLUMNS = {**table_columns(), "ops_releases": ["started_at", "finished_at"]}
RUNS_FOR, REGISTERED_AFTER, WINDOW = 100, 10, 480  # seconds
CULPRIT = {"schema_drift": "detection_seconds", "null_explosion": "run", "unit_change": "detection_seconds"}


def arn(machine: str, name: str) -> str:
    return f"arn:aws:states:eu-north-1:{ACCOUNT}:execution:{machine}:{name}"


def ts(when: datetime) -> str:
    return when.replace(tzinfo=None).isoformat(sep=" ", timespec="microseconds")


def generator(calls: list | None = None):
    """Stands in for tools/make_batch.py: the same signature and the same two files."""
    def build(fault, variant, seed, out, *, source=SOURCE, now, base=None, revision=0, previous=None, corrected=False) -> Path:
        assert fault != "upstream_outage"
        if calls is not None:
            calls.append((fault, variant, seed, corrected))
        batch_id = hashlib.sha256(f"{fault} {variant} {seed} {now} {corrected}".encode()).hexdigest()[:16]
        ids = [f"{fault}-{variant}-{seed}-{now:%H%M%S}-{n}" for n in range(4)]
        assert len(previous or []) == (0 if fault != "duplicate_batch" else 2 if variant == 4 else 1)
        if previous:
            ids = [json.loads(line)["event_id"] for p in previous for line in (p / "events.ndjson").read_text(encoding="utf-8").splitlines()]
        body = "".join(json.dumps({"event_id": i, "batch_id": batch_id}) + "\n" for i in ids).encode()
        dt = f"{now:%Y-%m-%d}"
        out.mkdir(parents=True)
        (out / "events.ndjson").write_bytes(body)
        (out / "batch.json").write_text(json.dumps({
            "schema": 1, "source": source, "dt": dt, "batch_id": batch_id, "row_count": len(ids), "bytes": len(body),
            "key": f"incoming/source={source}/dt={dt}/batch={batch_id}/events.ndjson", "object_sha256": hashlib.sha256(body).hexdigest(),
            "drill": {"class": fault, "variant": variant, "seed": seed, "culprit_column": CULPRIT.get(fault),
                      "faulty_rows": 0 if corrected or fault in ("none", "control", "late_data") else 3}}), encoding="utf-8")
        return out
    return build


class World:
    def __init__(self):
        self.now = START
        self.outcome = lambda body, number: "published"  # or validate, audit, warn, repeated, missed, error, lost, hang, none
        self.events: list[tuple[datetime, object]] = []  # things that happen later
        self.executions: dict[str, dict] = {}            # by ARN
        self.tables: dict[str, list[dict]] = {name: [] for name in COLUMNS}
        self.puts: list[dict] = []
        self.landings: list[datetime] = []
        self.sql: list[str] = []
        self.answers: dict[str, list[list]] = {}
        self.interrupt_at: datetime | None = None
        self.broken = lambda sql: False                  # queries whose answer cannot be read
        self.page = 3
        self.upload_error: Exception | None = None

    # --- time ---

    def clock(self) -> datetime:
        return self.now

    def later(self, seconds: float, action) -> None:
        self.events.append((self.now + timedelta(seconds=seconds), action))

    def sleep(self, seconds: float) -> None:
        until = self.now + timedelta(seconds=seconds)
        while due := sorted((e for e in self.events if e[0] <= until), key=lambda e: e[0]):
            self.events.remove(due[0])
            self.now = max(self.now, due[0][0])
            due[0][1]()
        self.now = until
        if self.interrupt_at and self.now >= self.interrupt_at:
            self.interrupt_at = None
            raise KeyboardInterrupt

    # --- the pipeline ---

    def row(self, table: str, **values) -> None:
        self.tables[table].append({**dict.fromkeys(COLUMNS[table]), **{k: None if v is None else str(v) for k, v in values.items()}})

    def begin(self, machine: str, given: dict, name: str | None = None) -> str:
        name = name or f"{machine[-4:]}-{len(self.executions) + 1}"
        self.executions[arn(machine, name)] = {"executionArn": arn(machine, name), "name": name, "status": "RUNNING", "machine": machine,
                                               "startDate": self.now, "input": json.dumps(given)}
        return arn(machine, name)

    def end(self, which: str, status: str = "SUCCEEDED", output: dict | None = None) -> None:
        self.executions[which].update(status=status, stopDate=self.now, **({"output": json.dumps(output or {})} if status == "SUCCEEDED" else {}))

    def put_object(self, Bucket, Key, Body, IfNoneMatch, ChecksumSHA256):
        assert (Bucket, IfNoneMatch) == (BUCKET, "*") and Key not in {p["Key"] for p in self.puts}
        if self.upload_error:
            raise self.upload_error
        self.puts.append({"Key": Key, "Body": Body})
        what = self.outcome(Body.decode(), len(self.puts))
        if what != "none":
            self.landings.append(self.now)
            self.later(2, lambda landed=self.now: self.ingest(Key, Body, what, landed))
        return {"VersionId": "v"}

    def ingest(self, key: str, body: bytes, what: str, landed: datetime) -> None:
        which = self.begin("rl-data-ingest", {"detail": {"bucket": {"name": BUCKET}, "object": {"key": key}, "requester": ACCOUNT}})
        batch_id = re.search("batch=(\\w+)", key)[1]
        rows = body.count(b"\n")
        known = {"batch_id": batch_id, "source": SOURCE, "dt": re.search("dt=([0-9-]+)", key)[1]}

        def log(status: str, **values) -> None:
            self.row("ops_batches", **{**known, "s3_key": key, "object_sha256": hashlib.sha256(body).hexdigest(), "row_count": rows, "status": status,
                     "execution_name": self.executions[which]["name"], "landed_at": ts(landed), "recorded_at": ts(self.now), **values})

        def check(name: str, severity: str, failing: int, column: str | None, metric: str = "test_metric") -> None:
            self.row("ops_dq_results", **known, check_name=name, severity=severity, failing_rows=failing, row_count=rows, event_type="drill_run",
                     column_name=column, metric_name=metric, metric_value="1.0E-9", limit_value="0.02", recorded_at=ts(self.now))

        def judge() -> None:
            if what in ("validate", "audit"):
                self.row("ops_quarantine", **known, stage=what, failed_checks="[]", recorded_at=ts(self.now))
            if what != "validate":
                check("schema", "pass", 0, None)
            fault = next((f for f in ("null_explosion", "unit_change") if f in body.decode()), None)
            if what == "audit":
                check({"null_explosion": "completeness"}.get(fault, "distribution"), "block", 3, CULPRIT.get(fault, "run"))
            if what == "warn":
                check("timeliness", "warn", rows, "occurred_at", "late_rows")
            if what == "missed":
                check("distribution", "warn", 0, "detection_seconds", "insufficient_history")

        def finish() -> None:
            if what in ("validate", "audit"):
                label = next((f for f in CULPRIT if f in body.decode()), "unknown")
                log("quarantined", stage=what, label=label, label_table="rl_raw.events", label_column=CULPRIT.get(label))
            elif what == "error":
                log("error")
            elif what != "lost":
                inserted = 0 if what == "repeated" else rows
                n = len(self.puts)
                log("published", rows_inserted=inserted, rows_existing=rows - inserted, published_at=ts(self.now), occurred_min=ts(landed), occurred_max=ts(landed),
                    lock_acquired_at=ts(self.now), snapshot_before=5512345678901234000 + n, snapshot_after=5512345678901234001 + n)
            self.end(which, "FAILED" if what in ("error", "lost") else "SUCCEEDED")

        if what == "lost":
            return self.later(20, finish)
        self.later(REGISTERED_AFTER, lambda: log("received"))
        self.later(40, judge)
        if what != "hang":
            self.later(RUNS_FOR, finish)

    def freshness_schedule(self, first: float = -300, fail: tuple = (), runs: int = 60) -> None:
        """rate(5 minutes). ``fail`` numbers the checks that write their finding and then fail."""
        def tick(number: int) -> None:
            which, started = self.begin("rl-data-freshness", {}), self.now
            registered = [t for t in self.landings if t + timedelta(seconds=2 + REGISTERED_AFTER) <= started]
            age = int((started - max(registered)).total_seconds()) if registered else 9000
            last = max(registered) if registered else started - timedelta(seconds=9000)
            stale = age > WINDOW

            def write() -> None:
                if stale:
                    self.row("ops_dq_results", source=SOURCE, dt="2000-01-01", check_name="freshness", column_name=SOURCE, severity="warn", failing_rows=0,
                             row_count=0, metric_name="age_seconds", metric_value=float(age), limit_value=float(WINDOW), recorded_at=ts(self.now))

            def finish() -> None:
                if number in fail:
                    return self.end(which, "FAILED")
                self.end(which, output={"now": "x", **({"stale": {"source": SOURCE, "last_landed_at": f"{last:%Y-%m-%dT%H:%M:%SZ}", "age_seconds": str(age)},
                         "diagnosis": {"label": "upstream_outage", "table": "rl_ops.ops_batches", "column": "landed_at", "rule": "freshness"}} if stale else {})})
            self.later(20, write)
            self.later(40, finish)
        for number in range(runs):
            self.events.append((self.now + timedelta(seconds=first + 300 * number), lambda n=number: tick(n)))
        self.sleep(0)

    def unpublish(self, batch_id: str, after: float = 60, status: str = "SUCCEEDED", build: bool = True) -> None:
        def run() -> None:
            which = self.begin("rl-data-unpublish", {"batch_id": batch_id, "reason": "test"})

            def finish() -> None:
                if status == "SUCCEEDED":
                    old = next(r for r in self.tables["ops_batches"] if r["batch_id"] == batch_id and r["status"] == "published")
                    self.row("ops_batches", **{**old, "status": "unpublished", "rows_deleted": 4, "snapshot_before": 8, "snapshot_after": 9,
                             "execution_name": self.executions[which]["name"], "recorded_at": ts(self.now)})
                    if build:
                        self.build(10)
                self.end(which, status)
            self.later(50, finish)
        self.later(after, run)

    def build(self, after: float, takes: float = 200) -> None:
        """A dbt build. Its row appears a little after its end."""
        started = self.now + timedelta(seconds=after)
        self.later(after + takes + 5, lambda: self.row("ops_releases", started_at=ts(started), finished_at=ts(started + timedelta(seconds=takes))))

    # --- Step Functions ---

    def list_executions(self, stateMachineArn, maxResults, statusFilter=None, nextToken="0"):
        machine = stateMachineArn.removeprefix(f"arn:aws:states:eu-north-1:{ACCOUNT}:stateMachine:")
        found = [e for e in self.executions.values() if e["machine"] == machine and statusFilter in (None, e["status"])]
        found.sort(key=lambda e: e["startDate"], reverse=True)
        at = int(nextToken)
        return {"executions": [{k: v for k, v in e.items() if k not in ("input", "output", "machine")} for e in found[at:at + self.page]],
                **({"nextToken": str(at + self.page)} if len(found) > at + self.page else {})}

    def describe_execution(self, executionArn):
        return dict(self.executions[executionArn])

    def get_execution_history(self, executionArn, maxResults, nextToken=None):
        e = self.executions[executionArn]
        if nextToken is None:
            return {"events": [{"id": 1, "timestamp": e["startDate"], "type": "ExecutionStarted",
                    "executionStartedEventDetails": {"input": e["input"], "roleArn": f"arn:aws:iam::{ACCOUNT}:role/rl/data/rl-data-sfn-ingest"}}], "nextToken": "x"}
        return {"events": [{"id": 2, "type": "TaskSucceeded", "output": json.dumps({"OutputLocation": f"s3://rl-data-athena-results-{ACCOUNT}-eu-north-1/ingest/q.csv",
                "mail": "owner@example.com"})}]}

    # --- Athena ---

    def start_query_execution(self, QueryString, WorkGroup):
        assert WorkGroup == "rl-data-ingest"
        self.sql.append(QueryString)
        query = f"query-{len(self.sql)}"
        self.answers[query] = [["x"], ["1", "2"]] if self.broken(QueryString) else self.select(QueryString)
        return {"QueryExecutionId": query}

    def get_query_execution(self, QueryExecutionId):
        return {"QueryExecution": {"Status": {"State": "SUCCEEDED"}}}

    def get_query_results(self, QueryExecutionId, NextToken="0"):
        lines, at = self.answers[QueryExecutionId], int(NextToken)
        return {"ResultSet": {"Rows": [{"Data": [{} if v is None else {"VarCharValue": v} for v in line]} for line in lines[at:at + self.page]]},
                **({"NextToken": str(at + self.page)} if len(lines) > at + self.page else {})}

    def select(self, sql: str) -> list[list]:
        if "FOR VERSION AS OF" in sql:
            snapshot = int(sql.rsplit(" ", 1)[1])
            return [["all_rows", "batch_rows"], ["904", "4"] if snapshot % 1000 == 2 else ["900", "0"]]
        table = re.search(r"FROM rl_ops\.(\w+)", sql)[1]
        rows = self.tables[table]
        for column, value in re.findall(r"(\w+) = '([^']*)'", sql):
            rows = [r for r in rows if r[column] == value]
        for column, value in re.findall(r"(\w+) >= TIMESTAMP '([^']*)'", sql):
            rows = [r for r in rows if r[column] >= value]
        return [list(COLUMNS[table]), *([r[c] for c in COLUMNS[table]] for r in reversed(rows))]
