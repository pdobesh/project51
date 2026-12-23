"""What was observed about one data drill -> one result file (PLAN.md D16, D17).

Pure: rows, times and names in, a dict out. ``tools/data_drill.py`` talks to AWS, collects the
observations and calls one of three functions:

* ``batch_run``   a batch with a final status, and the complete recovery of ``bad_publish``
* ``outage_run``  ``upstream_outage``: one execution of rl-data-freshness, no batch
* ``aborted``     a run without a verdict; it keeps whatever had been observed

``write`` puts the result into the results folder. ``mart_correction`` also tells the runner whether it
still has to wait for the dbt build after ``late_data``.

The format is drills/data/result.schema.json, the judge is tools/data_results_table.py. Its rules are
imported, not repeated, and no function returns a result that the judge would refuse.

A row is a dict as Athena returns it: every value is a string or None. Conversion is strict: a missing
column, a null where a value is needed and an unusable number are errors. A message names the table and the
column, never the value, because a value can carry an ARN and a message can end in a public file.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

from lambdas.diagnose.handler import BATCH_COUNTS, BATCH_TEXTS, NUMBER, batch_evidence
from ops.diagnose_rules import diagnose
from tools.data_results_table import (
    contradictions, failed_checks, load_catalogue, load_validator, seconds_between, stage_as_expected, within_limit)

Row = Mapping[str, str | None]

FINAL = ("published", "quarantined", "duplicate_object", "error")  # "unpublished" comes after one of them
# started_at comes from the clock of the GitHub runner, the time of the final status from Athena's.
MART_MARGIN = timedelta(seconds=60)

WHOLE = re.compile(r"[0-9]{1,19}")
# Athena's timestamp, with or without the zone UTC, or a time of a result file. No other zone.
TIME = re.compile(r"\d{4}-\d\d-\d\d(?: \d\d:\d\d:\d\d(?:\.\d{1,6})?(?: UTC)?|T\d\d:\d\d:\d\d(?:\.\d{1,6})?Z)", re.ASCII)
PRIVATE = re.compile(r"arn:|@|\b[0-9]{12}\b|[\\/]Users[\\/]", re.IGNORECASE)


class DrillError(ValueError):
    """The observations do not give a valid result. The message holds no observed value."""


# --- inputs ----------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Run:
    """What is known before anything is sent."""
    started: datetime
    drill_class: str
    number: int
    source: str                    # of the batch; for upstream_outage the watched source
    evidence: str                  # folder, relative to the brief's folder
    variant: int | None = None     # None, like the seed, only for upstream_outage
    seed: int | None = None


@dataclass(frozen=True)
class Batch:
    """What the generator prepared."""
    batch_id: str
    dt: str
    key: str
    object_sha256: str
    row_count: int
    culprit_column: str | None = None  # needed where the catalogue leaves the column to the generator
    # Rows that carry the injected fault. Needed when a faulty batch was published, because no table knows it.
    faulty_rows: int | None = None


@dataclass(frozen=True)
class Execution:
    """From DescribeExecution. ``stopped`` and ``output`` are used for upstream_outage only."""
    name: str
    started: datetime
    stopped: datetime | None = None
    output: str | None = None          # None: the execution failed


@dataclass(frozen=True)
class Recovery:
    """What only a run of bad_publish has. The removal itself is a row of ops_batches."""
    decided: datetime | None = None
    corrected: Row | None = None       # the ``published`` row of the corrected batch
    releases: Sequence[Row] = ()       # rows of ops_releases
    time_travel_count: str | None = None  # count(*) of stg_events at snapshot_before of the bad batch


# --- strict conversion -------------------------------------------------------------------------------

def moment(value: datetime | str, where: str) -> datetime:
    if isinstance(value, datetime) and value.tzinfo is not None:
        return value.astimezone(timezone.utc)
    if isinstance(value, str) and TIME.fullmatch(value):
        try:
            return datetime.fromisoformat(value.removesuffix(" UTC").removesuffix("Z")).replace(tzinfo=timezone.utc)
        except ValueError:
            pass  # the 30th of February
    raise DrillError(f"{where}: not a time in UTC")


def iso(value: datetime) -> str:
    return value.replace(tzinfo=None).isoformat() + "Z"


class _Row:
    def __init__(self, table: str, values: Row):
        if not isinstance(values, Mapping):
            raise DrillError(f"{table}: not a row")
        self.table, self.values = table, values

    def text(self, column: str, null: bool = False) -> str | None:
        where = f"{self.table}.{column}"
        if column not in self.values:
            raise DrillError(f"{where}: the column is missing")  # not selected is not the same as null
        value = self.values[column]
        if value is None and null:
            return None
        if not isinstance(value, str):
            raise DrillError(f"{where}: {'null' if value is None else 'not a string'}")
        return value

    def count(self, column: str, null: bool = False) -> int | None:
        """Never through float: a snapshot ID has more digits than a float keeps."""
        text = self.text(column, null)
        if text is not None and not WHOLE.fullmatch(text):
            raise DrillError(f"{self.table}.{column}: not a whole number")
        return None if text is None else int(text)

    def number(self, column: str) -> float | None:
        text = self.text(column, null=True)
        if text is None:
            return None
        if not NUMBER.fullmatch(text) or not math.isfinite(float(text)):
            raise DrillError(f"{self.table}.{column}: not a finite number")
        return float(text)

    def time(self, column: str) -> datetime:
        return moment(self.text(column), f"{self.table}.{column}")


# --- what the rows say -------------------------------------------------------------------------------

def _check(row: _Row) -> dict:
    return {"name": row.text("check_name"), "severity": row.text("severity"), "failing_rows": row.count("failing_rows"),
            "metric": row.text("metric_name", null=True), "metric_value": row.number("metric_value"),
            "limit": row.number("limit_value"), "event_type": row.text("event_type", null=True),
            "column_name": row.text("column_name", null=True), "row_count": row.count("row_count", null=True)}


def _runner_label(published: _Row, checks: Sequence[Row]) -> dict:
    """The label of a published batch. The pipeline gives none, so the same rules run here, on the same
    conversion as in the Lambda. Nothing about the drill comes in, least of all the expected label."""
    batch = {column: published.text(column, null=True) for column in (*BATCH_TEXTS, *BATCH_COUNTS)}
    found = diagnose(batch_evidence({"batch": batch, "stage": None,
                                     "summary": {"failed_checks": json.dumps([dict(row) for row in checks])}}))
    return {"label": found["label"], "label_source": "runner", "label_table": found["table"], "label_column": found["column"]}


def _pipeline_label(row: _Row, label: str, table: str, column: str) -> dict:
    return {"label": row.text(label), "label_source": "pipeline",
            "label_table": row.text(table, null=True), "label_column": row.text(column, null=True)}


def _bad_rows(entry: dict, batch: Batch, final: _Row) -> int | None:
    """Faulty rows that became readable. None: the rows do not tell."""
    status = final.text("status")
    if status == "error":
        # The merge runs only under the lock. After that point nobody recorded whether it had finished.
        return 0 if final.text("lock_acquired_at", null=True) is None else None
    if status != "published":
        return 0
    inserted, existing = final.count("rows_inserted"), final.count("rows_existing")
    if entry.get("expected_rows_inserted") is not None:
        return inserted  # every row was public before, so each new one is a repetition
    if entry["expected_stage"] != "blocked_before_publish" and not entry.get("recovery"):
        return 0  # control, late_data: the rows are correct
    if batch.faulty_rows is None:
        return None
    # Only a batch of which some rows were public before leaves open which ones were inserted.
    least, most = max(0, batch.faulty_rows - existing), min(batch.faulty_rows, inserted)
    return least if least == most else None


def _batch_facts(run: Run, entry: dict, batch: Batch, t_sent: datetime | None, execution: Execution | None,
                 log: Sequence[Row], checks: Sequence[Row], quarantine: Sequence[Row]) -> tuple[dict, _Row | None]:
    """The fields that come from the rows, and the ``unpublished`` row if there is one."""
    rows = sorted((_Row("ops_batches", r) for r in log), key=lambda r: r.time("recorded_at"))
    found = [_Row("ops_dq_results", r) for r in checks]
    stopped = [_Row("ops_quarantine", r) for r in quarantine]
    prepared = {"source": run.source, "dt": batch.dt, "s3_key": batch.key, "object_sha256": batch.object_sha256}
    for row in (*rows, *found, *stopped):
        if row.text("batch_id") != batch.batch_id:
            raise DrillError(f"{row.table}.batch_id: a row of another batch")
    for row in rows:
        for column, value in prepared.items():
            if row.text(column) != value:
                raise DrillError(f"ops_batches.{column}: not what the generator prepared")
        if row.count("row_count") != batch.row_count:
            raise DrillError("ops_batches.row_count: not what the generator prepared")
    landed = {row.time("landed_at") for row in rows}
    if len(landed) > 1:
        raise DrillError("ops_batches.landed_at: not the same in every row of the batch")

    removed = next((r for r in reversed(rows) if r.text("status") == "unpublished"), None)
    ingest = [r for r in rows if r.text("status") != "unpublished"]
    # EventBridge can deliver an event twice. If both executions ran, the later published row says that
    # nothing was inserted, which is true for that execution and wrong for the batch.
    if len({r.text("execution_name") for r in ingest} | ({execution.name} if execution and ingest else set())) > 1:
        raise DrillError("ops_batches.execution_name: rows of another execution than the one observed")
    final = ingest[-1] if ingest and ingest[-1].text("status") in FINAL else None
    status = final.text("status") if final else None

    judged = [(_check(row), row.time("recorded_at")) for row in found]
    reports = [("validate", [r.time("recorded_at") for r in stopped if r.text("stage") == "validate"]),
               ("audit", [t for check, t in judged if failed_checks({"checks": [check]}, "block", "warn")]),
               ("publish", [final.time("recorded_at")] if status == "published" and final.count("rows_inserted") == 0 else [])]
    stage, times = next(((name, times) for name, times in reports if times), ("none" if final else None, []))
    if status == "quarantined" and final.text("stage") != stage:
        raise DrillError("ops_batches.stage: no row of ops_quarantine or ops_dq_results shows why this stage stopped the batch")

    facts = {
        "batch_id": batch.batch_id, "dt": batch.dt, "key": batch.key, "object_sha256": batch.object_sha256,
        "row_count": batch.row_count,
        "t_sent": iso(moment(t_sent, "t_sent")) if t_sent else None,
        "t_landed": iso(landed.pop()) if landed else None,
        "t_detected": iso(min(times)) if times else None,
        "caught_at_stage": stage,
        "checks": sorted((check for check, _ in judged),
                         key=lambda c: [c[k] or "" for k in ("name", "event_type", "column_name", "metric", "severity")]),
    }
    if any(check["name"] == "distribution" for check, _ in judged):
        facts["insufficient_history"] = any(check["metric"] == "insufficient_history" for check, _ in judged)
    if final:
        facts.update(final_status=status, t_final=iso(final.time("recorded_at")), bad_rows_published=_bad_rows(entry, batch, final))
    if status == "quarantined":
        facts.update(_pipeline_label(final, "label", "label_table", "label_column"))
    if status == "published":
        facts.update(_runner_label(final, checks), rows_inserted=final.count("rows_inserted"), rows_existing=final.count("rows_existing"),
                     snapshot_before=final.count("snapshot_before", null=True), snapshot_after=final.count("snapshot_after", null=True))
    return facts, removed


def _outage_facts(run: Run, execution: Execution, checks: Sequence[Row]) -> dict:
    started = moment(execution.started, "execution start")
    stopped = moment(execution.stopped, "execution end") if execution.stopped else None
    rows = [r for r in (_Row("ops_dq_results", c) for c in checks)
            if r.text("check_name") == "freshness" and r.text("source") == run.source]
    mine = [r for r in rows if started <= r.time("recorded_at") and (stopped is None or r.time("recorded_at") <= stopped)]
    first = min(mine, key=lambda r: r.time("recorded_at"), default=None)
    facts = {"caught_at_stage": "freshness" if first else "none" if stopped else None,
             "t_detected": iso(first.time("recorded_at")) if first else None,
             "checks": [_check(first)] if first else []}
    if stopped:
        facts.update(final_status="no_batch" if execution.output else "error", t_final=iso(stopped), bad_rows_published=0)
    if execution.output:
        try:
            output = json.loads(execution.output)
        except json.JSONDecodeError:
            raise DrillError("execution output: not JSON") from None
        stale = _Row("execution output", output).values.get("stale")
        if (stale is None) != (first is None):
            raise DrillError("ops_dq_results: the freshness row and the output of the execution do not belong together")
        if stale is not None:
            stale = _Row("execution output.stale", stale)
            if stale.text("source") != run.source:
                raise DrillError("execution output.stale.source: the finding is about another source")
            landed = stale.time("last_landed_at")
            if any(landed < r.time("recorded_at") < started for r in rows):
                raise DrillError("ops_dq_results.recorded_at: an earlier check reported this outage first; its execution is needed")
            facts.update(_pipeline_label(_Row("execution output.diagnosis", output.get("diagnosis")), "label", "table", "column"),
                         t_landed=iso(landed))
    return facts


# --- after the final status ----------------------------------------------------------------------------

def _first_build(releases: Sequence[Row], earliest: datetime) -> str | None:
    """End of the first successful dbt build that started at ``earliest`` or later."""
    builds = sorted((row.time("started_at"), row.time("finished_at")) for row in (_Row("ops_releases", r) for r in releases))
    return next((iso(finished) for started, finished in builds if started >= earliest), None)


def mart_correction(t_final: datetime | str, releases: Sequence[Row]) -> dict:
    """The two fields of late_data; both null while no build counts. A build that started before
    t_final, or less than MART_MARGIN after it, may not have read the batch."""
    final = moment(t_final, "t_final")
    fields = {"t_final": iso(final), "t_marts_corrected": _first_build(releases, final + MART_MARGIN)}
    return {"t_marts_corrected": fields["t_marts_corrected"],
            "seconds_to_mart_correction": seconds_between(fields, "t_final", "t_marts_corrected")}


def _recovery_facts(batch: Batch | None, removed: _Row | None, recovery: Recovery) -> dict:
    """Null for every step that did not happen; the schema refuses a null in a complete recovery."""
    corrected = _Row("corrected ops_batches", recovery.corrected) if recovery.corrected is not None else None
    if corrected and (corrected.text("status") != "published" or corrected.count("rows_inserted") == 0
                      or batch is None or corrected.text("batch_id") == batch.batch_id):
        raise DrillError("corrected ops_batches: not the published row of another batch that inserted rows")
    count = _Row("time travel", {"count": recovery.time_travel_count}).count("count", null=True)
    unpublished = removed.time("recorded_at") if removed else None
    decided = moment(recovery.decided, "t_decision") if recovery.decided else None
    if decided and unpublished and decided > unpublished:
        raise DrillError("t_decision: later than the removal it allowed, so the seconds would be too few")
    fields = {
        "t_decision": iso(decided) if decided else None,
        "t_unpublished": iso(unpublished) if unpublished else None,
        # No margin here: the job that removed the batch starts this build itself, when the removal has ended.
        "t_marts_rebuilt": _first_build(recovery.releases, unpublished) if unpublished else None,
        # published_at, the end of the merge: from then on readers see the correct rows.
        "t_corrected_published": iso(corrected.time("published_at")) if corrected else None,
        "rows_deleted": removed.count("rows_deleted") if removed else None,
        "time_travel_count_before": count,
    }
    return {**fields, "seconds_decision_to_correct_data": seconds_between(fields, "t_decision", "t_corrected_published")}


# --- the result ------------------------------------------------------------------------------------------

@lru_cache(maxsize=1)
def _validator():
    return load_validator()


@lru_cache(maxsize=1)
def _catalogue() -> dict:
    return load_catalogue()


def verify(result: dict, entry: dict | None) -> None:
    """Raise unless the judge would take this result."""
    errors = {f"{'.'.join(map(str, e.absolute_path)) or 'result'} ({e.validator})" for e in _validator().iter_errors(result)}
    if errors:
        raise DrillError(f"refused by result.schema.json: {', '.join(sorted(errors))}")
    if entry is None or result["run"].split("-")[1] != result["class"]:
        raise DrillError("class: not in the catalogue, or not the one in the name of the run")
    if problems := contradictions(result, entry):
        raise DrillError("; ".join(problems))


def _result(run: Run, entry: dict, facts: dict, execution: Execution | None) -> dict:
    fields = {
        **dict.fromkeys(_validator().schema["required"]),
        "schema": 1, "run": f"{moment(run.started, 'start of the run'):%Y%m%dT%H%M%SZ}-{run.drill_class}-{run.number}",
        "class": run.drill_class, "variant": run.variant, "seed": run.seed, "source": run.source, "evidence": run.evidence,
        "expected_stage": entry["expected_stage"], "expected_label": entry["expected_label"],
        "limit_seconds": entry["limit_seconds"], "checks": [], **facts,
    }
    if execution:
        fields.update(execution_name=execution.name, t_execution_start=iso(moment(execution.started, "execution start")))
    return fields


def _judge(result: dict, entry: dict, culprit: str | None) -> dict:
    if str(entry["culprit_column"]).startswith("<"):
        if culprit is None:
            raise DrillError("culprit_column: the catalogue leaves it to the generator, which did not name it")
    else:
        culprit = entry["culprit_column"]
    if result["bad_rows_published"] is None and result["final_status"] != "error":
        raise DrillError("bad_rows_published: the generator did not say how many rows carry the fault, or some were public before")
    # The schema wants true or false. False also covers a batch that no distribution check has seen.
    result["insufficient_history"] = bool(result["insufficient_history"])
    result["seconds_to_detection"] = seconds_between(result, "t_landed", "t_detected")
    result["stage_as_expected"] = stage_as_expected(result, entry)
    result["within_limit"] = within_limit(result, entry)
    result["label_correct"] = result["label"] == entry["expected_label"]
    result["culprit_correct"] = result["label_column"] == culprit
    return _finished(result, entry)


def _finished(result: dict, entry: dict | None) -> dict:
    verify(result, entry)
    return {name: result[name] for name in _validator().schema["properties"] if name in result}


def batch_run(run: Run, entry: dict, batch: Batch, t_sent: datetime, execution: Execution, log: Sequence[Row],
              checks: Sequence[Row], quarantine: Sequence[Row], *, releases: Sequence[Row] | None = None,
              recovery: Recovery | None = None) -> dict:
    """A batch that reached a final status.

    ``log``, ``checks`` and ``quarantine`` are all rows of the batch in ops_batches, ops_dq_results and
    ops_quarantine. ``releases`` (rows of ops_releases) is needed for a published late_data batch; an empty list
    says that the run was closed without a build. ``recovery`` belongs to a published bad_publish batch.

    t_final of a recovery is the time of publication, not of the removal: limit_seconds of the catalogue
    runs to the publication, and the judge measures it up to t_final."""
    facts, removed = _batch_facts(run, entry, batch, t_sent, execution, log, checks, quarantine)
    if "final_status" not in facts:
        raise DrillError("ops_batches.status: the batch has no final status yet")
    if run.drill_class == "late_data":
        if facts["final_status"] != "published":
            facts.update(t_marts_corrected=None, seconds_to_mart_correction=None)
        elif releases is None:
            raise DrillError("ops_releases: rows are needed for late_data; an empty list closes the run without a build")
        else:
            facts.update(mart_correction(facts["t_final"], releases))
    if entry.get("recovery"):
        facts.update(_recovery_facts(batch, removed, recovery or Recovery()))
        if facts["final_status"] == "published" and not removed:
            raise DrillError("ops_batches.status: published and not removed yet; complete the recovery or abort the run")
    if removed:
        facts["final_status"] = "unpublished"
    return _judge(_result(run, entry, facts, execution), entry, batch.culprit_column)


def outage_run(run: Run, entry: dict, execution: Execution, checks: Sequence[Row]) -> dict:
    """``upstream_outage``. ``execution`` is the one of rl-data-freshness that reported the source first, or the
    last one of the run when none did. ``checks`` are the freshness rows of ops_dq_results for the source.

    The run ends when this execution ends: it is the only recorded time after the finding."""
    if execution.stopped is None:
        raise DrillError("execution end: the freshness check is still running")
    return _judge(_result(run, entry, _outage_facts(run, execution, checks), execution), entry, None)


def aborted(run: Run, entry: dict, reason: str, *, batch: Batch | None = None, t_sent: datetime | None = None,
            execution: Execution | None = None, log: Sequence[Row] = (), checks: Sequence[Row] = (),
            quarantine: Sequence[Row] = (), recovery: Recovery | None = None) -> dict:
    """A run without a verdict. Pass everything that was observed: a control that was blocked before the run
    was aborted is still a false alarm. ``reason`` is a line written for this file, not the text of an exception."""
    if PRIVATE.search(reason):
        raise DrillError("abort_reason: names an account, a person or a path; the file is public")
    outage = run.drill_class == "upstream_outage"
    if (log or checks or quarantine) and not (execution if outage else batch):
        raise DrillError("rows without the batch or the freshness execution they belong to")
    facts, removed = {}, None
    if batch:
        facts, removed = _batch_facts(run, entry, batch, t_sent, execution, log, checks, quarantine)
    elif execution and outage:
        facts = _outage_facts(run, execution, checks)
    if run.drill_class == "late_data":
        facts.update(t_marts_corrected=None, seconds_to_mart_correction=None)
    if entry.get("recovery"):
        facts.update(_recovery_facts(batch, removed, recovery or Recovery()))
    return _finished({**_result(run, entry, facts, execution), "final_status": "aborted", "abort_reason": reason}, entry)


def write(result: dict, folder: Path) -> Path:
    """One new file, in schema order. An existing file is never replaced (FileExistsError)."""
    entry = _catalogue().get(result.get("class"))
    text = json.dumps(_finished(result, entry), indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    target = Path(folder) / "recovery" if entry.get("recovery") else Path(folder)
    target.mkdir(parents=True, exist_ok=True)
    path = target / f"{result['run']}.json"
    with path.open("x", encoding="utf-8", newline="\n") as file:
        file.write(text)
    return path
