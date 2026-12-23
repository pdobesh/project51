"""ops/drill_result.py: observations of one drill -> one result file.

No drill has been run for these tests. The rows are built here or come from a simulated execution
(asl_run.py), are dated in the year 2000 and have the source "synthetic_test_data"; results are written
to tmp_path only.
"""

from __future__ import annotations

import json
import re
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

import test_freshness_graph as freshness
from asl_run import Aws
from ops import drill_result
from ops.drill_result import Batch, DrillError, Execution, Recovery, Run, aborted, batch_run, mart_correction, outage_run, write
from test_machine_runs import FIRST, SECOND, ingest, unpublish
from test_pipeline_sql import FAILURE, Lake, table_columns
from test_results_table import CLASS_FIELDS, GOOD, SOURCE, make_run
from tools.data_results_table import contradictions, load_catalogue, load_runs, load_validator

CATALOGUE = load_catalogue()
VALIDATOR = load_validator()
COLUMNS = table_columns()
START = datetime(2000, 1, 1, tzinfo=timezone.utc)
EXECUTION = Execution("test-execution", START + timedelta(seconds=1))
BATCH_CLASSES = [name for name in GOOD if name != "upstream_outage"]
CULPRIT = {"schema_drift": "detection_seconds", "null_explosion": "run", "unit_change": "detection_seconds"}
SNAPSHOT = 5512345678901234567  # more digits than a float keeps


def at(seconds: float) -> datetime:
    return START + timedelta(seconds=seconds)


def ts(seconds: float) -> str:
    """As Athena prints a timestamp(6)."""
    return at(seconds).replace(tzinfo=None).isoformat(sep=" ", timespec="microseconds")


def run_of(cls: str, n: int = 1) -> Run:
    known = {} if cls == "upstream_outage" else {"variant": 1, "seed": n}
    return Run(START, cls, n, SOURCE, "test-data/not-a-measurement", **known)


def batch_of(cls: str, n: int = 1, **changes) -> Batch:
    batch_id = f"{list(GOOD).index(cls):08x}{n:08x}"
    return Batch(**{"batch_id": batch_id, "dt": "2000-01-01", "object_sha256": batch_id * 4, "row_count": 100,
                    "key": f"incoming/source={SOURCE}/dt=2000-01-01/batch={batch_id}/events.ndjson",
                    "culprit_column": CULPRIT.get(cls), "faulty_rows": 60, **changes})


def row(table: str, batch: Batch | None, seconds: float, **values) -> dict:
    """Every column of the migration, null unless given."""
    known = {"batch_id": batch.batch_id, "dt": batch.dt} if batch else {}
    return {**dict.fromkeys(COLUMNS[table]), "source": SOURCE, "recorded_at": ts(seconds), **known, **values}


def log_row(batch: Batch, status: str, seconds: float, **values) -> dict:
    return row("ops_batches", batch, seconds, **{
        "status": status, "s3_key": batch.key, "object_sha256": batch.object_sha256, "row_count": str(batch.row_count),
        "execution_name": EXECUTION.name, "landed_at": ts(0), **values})


def dq(batch: Batch | None, name: str, severity: str, failing: int, seconds: float = 40, **values) -> dict:
    return row("ops_dq_results", batch, seconds, **{
        "check_name": name, "severity": severity, "failing_rows": str(failing), "row_count": "100",
        "event_type": "drill_run", "column_name": "run", "metric_name": "test_metric", "metric_value": "1.0E-9",
        "limit_value": "0.02", **values})


def published(batch: Batch, inserted: int = 100, seconds: float = 100, **values) -> dict:
    return log_row(batch, "published", seconds, **{
        "rows_inserted": str(inserted), "rows_existing": str(batch.row_count - inserted), "published_at": ts(seconds - 15),
        "lock_acquired_at": ts(60), "snapshot_before": str(SNAPSHOT - 1), "snapshot_after": str(SNAPSHOT), **values})


def quarantined(batch: Batch, stage: str, label: str, column: str | None, seconds: float = 100) -> dict:
    return log_row(batch, "quarantined", seconds, stage=stage, label=label, label_table="rl_raw.events", label_column=column)


def error(batch: Batch, **values) -> dict:
    return log_row(batch, "error", 100, **values)


def release(started: float, finished: float) -> dict:
    return {"release_id": "test", "started_at": ts(started), "finished_at": ts(finished)}


def seen(cls: str, n: int = 1, *, final: dict | None = None, checks=None, quarantine=None, **more) -> dict:
    """Arguments of batch_run for a run as the catalogue expects it; every part can be replaced."""
    batch = more.pop("batch", batch_of(cls, n))
    _, stage, failed, label, column = GOOD[cls]
    if final is None:
        blocked = GOOD[cls][0] == "quarantined"
        final = quarantined(batch, stage, label, column) if blocked else published(batch, 0 if cls == "duplicate_batch" else 100)
    if checks is None:
        checks = [dq(batch, "completeness", "pass", 0, 30), *([dq(batch, *failed, 60)] if failed else [])] if stage != "validate" else []
    if quarantine is None:
        quarantine = [row("ops_quarantine", batch, 45, stage=stage, failed_checks="[]")] if final["status"] == "quarantined" else []
    log = [final, log_row(batch, "received", 10)]  # Athena promises no order
    if cls == "bad_publish" and final["status"] == "published" and "recovery" not in more:
        log.append(removal(batch))
        more["recovery"] = recovered()
    if cls == "late_data":
        more.setdefault("releases", [release(500, 1000)])
    return {"run": run_of(cls, n), "entry": CATALOGUE[cls], "batch": batch, "t_sent": at(-1), "execution": EXECUTION,
            "log": log, "checks": checks, "quarantine": quarantine, **more}


def removal(batch: Batch, seconds: float = 260, **values) -> dict:
    return {**published(batch, seconds=seconds), "status": "unpublished", "execution_name": "test-unpublish", "rows_deleted": "100",
            "snapshot_before": "11", "snapshot_after": "12", **values}


def recovered(**changes) -> Recovery:
    return Recovery(**{"decided": at(200), "corrected": published(batch_of("bad_publish", 77), seconds=515),
                       "releases": [release(150, 250), release(265, 400), release(600, 700)], "time_travel_count": "900", **changes})


# --- the freshness machine ---------------------------------------------------------------------------

FRESHNESS = json.loads(re.sub(r"\$\{(\w+)\}", lambda m: freshness.PLACEHOLDERS[m.group(1)], freshness.TEMPLATE.read_text(encoding="utf-8")))
STALE = ["1", SOURCE, "1999-12-31T23:51:00Z", "540"]


def check_run(answer=STALE, fail: str | None = None) -> Execution:
    """The execution as DescribeExecution shows it; the output is the one the definition produces."""
    walked = freshness.Run(FRESHNESS, answer, fail=fail)
    return Execution("test-freshness", at(1), at(30), json.dumps(walked.output) if walked.status == "Succeed" else None)


def finding(seconds: float = 12, **values) -> dict:
    return dq(None, "freshness", "warn", 0, seconds, **{"event_type": None, "column_name": SOURCE, "row_count": "0",
              "metric_name": "age_seconds", "metric_value": "540.0", "limit_value": "480.0", **values})


def outage(execution: Execution | None = None, checks=None, n: int = 1) -> dict:
    return outage_run(run_of("upstream_outage", n), CATALOGUE["upstream_outage"], execution or check_run(), [finding()] if checks is None else checks)


def as_expected(cls: str, n: int = 1) -> dict:
    return outage(n=n) if cls == "upstream_outage" else batch_run(**seen(cls, n))


def valid(result: dict) -> dict:
    """The final assertion of the module, made again from outside."""
    assert not list(VALIDATOR.iter_errors(result)) and contradictions(result, CATALOGUE[result["class"]]) == []
    return result


# --- every class ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("cls", GOOD)
def test_a_run_as_expected_has_the_verdicts_of_the_table_tests(cls):
    result, model = valid(as_expected(cls)), make_run(cls)
    assert set(result) == set(model), "the same fields, none missing"
    for field in ("final_status", "caught_at_stage", "stage_as_expected", "label", "label_source", "label_column", "label_correct",
                  "culprit_correct", "insufficient_history", "within_limit", "rows_inserted", "rows_existing", "batch_id", "key"):
        assert result[field] == model[field], field
    assert result["bad_rows_published"] == (60 if cls == "bad_publish" else 0)


def test_the_judge_reads_every_written_file(tmp_path):
    paths = [write(as_expected(cls, n), tmp_path) for cls in GOOD for n in (1, 2)]
    paths.append(write(aborted(run_of("control", 3), CATALOGUE["control"], "TEST DATA"), tmp_path))
    runs = load_runs(tmp_path, CATALOGUE, VALIDATOR)
    assert len(runs) == len(paths) == 17
    assert {p.name for p in (tmp_path / "recovery").iterdir()} == {f"20000101T000000Z-bad_publish-{n}.json" for n in (1, 2)}


# --- rows of a simulated execution -----------------------------------------------------------------------

def athena_rows(lake: Lake, batch_id: str) -> dict[str, list[dict]]:
    """The rows of one batch as strings, moved to the year 2000. Only the order of recorded_at is kept."""
    shift = datetime(2026, 12, 23) - datetime(2000, 1, 1)
    tables = {name: lake.rows(f"rl_ops.{name}") for name in ("ops_batches", "ops_dq_results", "ops_quarantine")}
    order = sorted({r["recorded_at"] for rows in tables.values() for r in rows})

    def text(column: str, r: dict) -> str | None:
        value = r[column]
        if column in ("recorded_at", "published_at") and value is not None:
            return ts(9.5 * 3600 + 5 * (order.index(r["recorded_at"]) + 1))
        if isinstance(value, datetime):
            return (value - shift).isoformat(sep=" ", timespec="microseconds")
        return None if value is None else str(value).replace("drill_results", SOURCE).replace("2026-12-23", "2000-01-01")
    return {name: [{c: text(c, r) for c in r} for r in rows if r["batch_id"] == batch_id] for name, rows in tables.items()}


def simulated(cls: str, lake: Lake, batch_id: str = FIRST, name: str = "run-1", **more) -> dict:
    tables = athena_rows(lake, batch_id)
    first = tables["ops_batches"][0]
    batch = Batch(batch_id, first["dt"], first["s3_key"], first["object_sha256"], int(first["row_count"]), CULPRIT.get(cls), 60)
    return batch_run(run_of(cls), CATALOGUE[cls], batch, at(0), Execution(name, at(1)), tables["ops_batches"],
                     tables["ops_dq_results"], tables["ops_quarantine"], **more)


@pytest.mark.parametrize("cls, case, validation, stage, label", [
    ("control", "good", None, "none", "nothing_wrong"),
    ("schema_drift", "good", {"ok": False, "failure_count": 3, "failures": [{**FAILURE, "field": "detection_seconds"}]}, "validate", "schema_drift"),
    ("null_explosion", "null_explosion", None, "audit", "null_explosion"),
    ("late_data", "late_data", None, "audit", "late_data"),
])
def test_the_rows_the_pipeline_really_writes(cls, case, validation, stage, label):
    lake = Lake()
    ingest(lake, case, validation=validation)
    result = valid(simulated(cls, lake, **({"releases": []} if cls == "late_data" else {})))
    assert (result["caught_at_stage"], result["label"]) == (stage, label)
    assert result["stage_as_expected"] and result["label_correct"] and result["culprit_correct"] and result["within_limit"]
    assert result["insufficient_history"] == (stage != "validate"), "an empty lake has no history; a rejected batch has no check"


def test_the_same_events_in_new_bytes_from_a_simulated_execution():
    lake = Lake()
    ingest(lake)
    ingest(lake, batch_id=SECOND, name="run-2", object_sha256="cd" * 32)
    result = valid(simulated("duplicate_batch", lake, SECOND, "run-2"))
    assert (result["caught_at_stage"], result["label"], result["rows_inserted"], result["stage_as_expected"]) == ("publish", "duplicate_batch", 0, True)


def test_a_simulated_recovery():
    lake = Lake()
    Aws(lake)
    lake.con.execute("INSERT INTO rl_stg.\"stg_events$snapshots\" VALUES (to_timestamp(0), 1)")  # the table is not empty before the drill
    ingest(lake)
    unpublish(lake)
    ingest(lake, batch_id=SECOND, name="run-2", object_sha256="cd" * 32)
    log = athena_rows(lake, FIRST)["ops_batches"]
    removed = datetime.fromisoformat(next(r for r in log if r["status"] == "unpublished")["recorded_at"]).replace(tzinfo=timezone.utc)
    seconds = (removed - START).total_seconds()
    corrected = next(r for r in athena_rows(lake, SECOND)["ops_batches"] if r["status"] == "published")
    result = valid(simulated("bad_publish", lake, recovery=Recovery(removed - timedelta(seconds=20), corrected, [release(seconds + 5, seconds + 60)], "0")))
    assert (result["final_status"], result["rows_deleted"], result["rows_inserted"]) == ("unpublished", 120, 120)
    assert result["snapshot_before"] == 1, "of the publication; the removal has snapshots of its own"
    assert result["label"] == "nothing_wrong" and result["seconds_decision_to_correct_data"] > 20


# --- when and where it was caught -------------------------------------------------------------------------

def test_the_first_row_with_failing_rows_is_the_detection():
    batch = batch_of("null_explosion")
    checks = [dq(batch, "completeness", "block", 95, 44), dq(batch, "schema", "block", 1, 41.25), dq(batch, "completeness", "pass", 0, 20),
              dq(batch, "distribution", "warn", 0, 21, metric_name="insufficient_history"), dq(batch, "distribution", "info", 0, 22)]
    result = valid(batch_run(**seen("null_explosion", checks=checks)))
    assert (result["t_detected"], result["seconds_to_detection"]) == ("2000-01-01T00:00:41.250000Z", 41.25)
    assert result["insufficient_history"] is True and len(result["checks"]) == 5


def test_a_rejected_batch_was_detected_when_the_quarantine_row_was_written():
    """The quarantined row of ops_batches comes later, after the diagnoser."""
    result = valid(batch_run(**seen("schema_drift")))
    assert (result["t_detected"], result["t_final"]) == ("2000-01-01T00:00:45Z", "2000-01-01T00:01:40Z")


def test_a_quarantine_that_no_row_explains_is_refused():
    for cls in ("schema_drift", "null_explosion"):
        with pytest.raises(DrillError, match="ops_batches.stage"):
            batch_run(**seen(cls, checks=[], quarantine=[]))


def test_a_missed_detection_counts_the_faulty_rows():
    batch = batch_of("null_explosion")
    result = valid(batch_run(**seen("null_explosion", final=published(batch), checks=[dq(batch, "completeness", "pass", 1)])))
    assert (result["caught_at_stage"], result["t_detected"], result["within_limit"], result["stage_as_expected"]) == ("none", None, False, False)
    assert (result["label"], result["label_source"], result["label_correct"], result["culprit_correct"]) == ("nothing_wrong", "runner", False, False)
    assert result["bad_rows_published"] == 60


def test_with_too_little_history_the_batch_is_published_and_not_caught():
    batch = batch_of("unit_change", faulty_rows=70)
    result = valid(batch_run(**seen("unit_change", batch=batch, final=published(batch), checks=[
        dq(batch, "distribution", "warn", 0, metric_name="insufficient_history", metric_value="2.0", limit_value="5.0")])))
    assert result["insufficient_history"] is True and result["caught_at_stage"] == "none" and result["bad_rows_published"] == 70


@pytest.mark.parametrize("faulty, inserted, bad", [(100, 40, 40), (60, 100, 60), (60, 0, 0), (0, 40, 0), (60, 40, None), (None, 100, None)])
def test_faulty_rows_are_counted_only_when_the_rows_tell(faulty, inserted, bad):
    batch = batch_of("bad_publish", faulty_rows=faulty)
    final = published(batch, inserted)
    assert drill_result._bad_rows(CATALOGUE["bad_publish"], batch, drill_result._Row("ops_batches", final)) == bad
    if bad is None:
        with pytest.raises(DrillError, match="bad_rows_published"):
            batch_run(**seen("bad_publish", batch=batch, final=final))


def test_a_repeated_batch_that_added_rows_is_not_as_expected():
    batch = batch_of("duplicate_batch")
    result = valid(batch_run(**seen("duplicate_batch", final=published(batch, 7))))
    assert (result["bad_rows_published"], result["caught_at_stage"], result["stage_as_expected"]) == (7, "none", False)


def test_a_control_that_was_blocked_or_flagged_is_a_false_alarm():
    batch = batch_of("control")
    blocked = valid(batch_run(**seen("control", final=quarantined(batch, "audit", "unit_change", "detection_seconds"),
                                     checks=[dq(batch, "distribution", "block", 100)])))
    assert (blocked["final_status"], blocked["label_source"], blocked["label_correct"], blocked["stage_as_expected"]) == ("quarantined", "pipeline", False, False)
    flagged = valid(batch_run(**seen("control", checks=[dq(batch, "timeliness", "warn", 3, column_name="occurred_at")])))
    assert (flagged["caught_at_stage"], flagged["label"], flagged["label_source"]) == ("audit", "late_data", "runner")
    assert flagged["bad_rows_published"] == 0


# --- errors of the pipeline -----------------------------------------------------------------------------------

def test_an_error_has_no_label_and_its_rows_are_unknown_only_after_the_lock():
    batch = batch_of("unit_change")
    before = valid(batch_run(**seen("unit_change", final=error(batch), checks=[])))
    assert (before["final_status"], before["caught_at_stage"], before["label"], before["label_source"]) == ("error", "none", None, None)
    assert before["bad_rows_published"] == 0, "without the lock there was no merge"
    after = valid(batch_run(**seen("unit_change", final=error(batch, lock_acquired_at=ts(60)), checks=[])))
    assert after["bad_rows_published"] is None and after["rows_inserted"] is None


def test_an_error_after_a_finding_keeps_the_finding():
    batch = batch_of("null_explosion")
    result = valid(batch_run(**seen("null_explosion", final=error(batch))))
    assert (result["caught_at_stage"], result["seconds_to_detection"], result["stage_as_expected"]) == ("audit", 40.0, False)


def test_known_bytes_under_a_new_key():
    result = valid(batch_run(**seen("duplicate_batch", final=log_row(batch_of("duplicate_batch"), "duplicate_object", 100), checks=[])))
    assert (result["final_status"], result["caught_at_stage"], result["label"], result["bad_rows_published"]) == ("duplicate_object", "none", None, 0)


# --- the label --------------------------------------------------------------------------------------------------

def test_the_expected_label_has_no_influence_on_the_label():
    observed = seen("control")
    result = batch_run(**{**observed, "entry": {**observed["entry"], "expected_label": "unit_change"}})
    assert (result["label"], result["label_correct"]) == ("nothing_wrong", False)


def test_the_column_must_be_the_one_the_generator_changed():
    assert valid(batch_run(**seen("unit_change", batch=batch_of("unit_change", culprit_column="recovery_seconds"))))["culprit_correct"] is False
    with pytest.raises(DrillError, match="culprit_column"):
        batch_run(**seen("unit_change", batch=batch_of("unit_change", culprit_column=None)))


# --- late data -----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("releases, corrected", [
    ([], None),
    ([release(90, 1000)], None),                                   # already running
    ([release(159.999999, 1000)], None),                           # one microsecond too early for two clocks
    ([release(160, 1000)], 1000),
    ([release(900, 950), release(200, 1000), release(90, 120)], 1000),  # the first that started, not the first that ended
])
def test_only_a_build_that_started_a_minute_after_the_publication_counts(releases, corrected):
    expected = {"t_marts_corrected": None, "seconds_to_mart_correction": None} if corrected is None else \
        {"t_marts_corrected": "2000-01-01T00:16:40Z", "seconds_to_mart_correction": 900.0}
    assert mart_correction(at(100), releases) == mart_correction(ts(100), releases) == expected
    result = valid(batch_run(**seen("late_data", releases=releases)))
    assert {k: result[k] for k in expected} == expected == mart_correction(result["t_final"], releases)


def test_late_data_without_an_answer_about_the_builds_is_refused():
    with pytest.raises(DrillError, match="ops_releases"):
        batch_run(**seen("late_data", releases=None))


def test_late_data_that_was_blocked_waits_for_no_build():
    batch = batch_of("late_data")
    result = valid(batch_run(**seen("late_data", releases=None, final=quarantined(batch, "audit", "late_data", "occurred_at"),
                                    checks=[dq(batch, "timeliness", "block", 100)])))
    assert result["t_marts_corrected"] is None and result["stage_as_expected"] is False


# --- recovery --------------------------------------------------------------------------------------------------------

def test_a_complete_recovery():
    result = valid(as_expected("bad_publish"))
    assert {f: result[f] for f in CLASS_FIELDS["bad_publish"]} == {
        "t_decision": "2000-01-01T00:03:20Z", "t_unpublished": "2000-01-01T00:04:20Z", "t_marts_rebuilt": "2000-01-01T00:06:40Z",
        "t_corrected_published": "2000-01-01T00:08:20Z", "rows_deleted": 100, "time_travel_count_before": 900,
        "seconds_decision_to_correct_data": 300.0}
    assert (result["snapshot_before"], result["snapshot_after"]) == (SNAPSHOT - 1, SNAPSHOT), "of the publication, to the last digit"
    assert result["t_final"] == "2000-01-01T00:01:40Z" and result["within_limit"], "the limit runs to the publication"


@pytest.mark.parametrize("change, field", [
    ({"decided": None}, "t_decision"), ({"corrected": None}, "t_corrected_published"), ({"time_travel_count": None}, "time_travel_count_before"),
    ({"releases": [release(255, 400)]}, "t_marts_rebuilt"), ({"decided": at(261)}, "t_decision"),
    ({"corrected": published(batch_of("bad_publish", 77), seconds=150)}, "seconds_decision_to_correct_data"),
    ({"corrected": published(batch_of("bad_publish"), seconds=500)}, "corrected"),
    ({"corrected": published(batch_of("bad_publish", 77), 0, seconds=500)}, "corrected"),
])
def test_an_incomplete_recovery_is_refused_with_the_missing_step(change, field):
    batch = batch_of("bad_publish")
    with pytest.raises(DrillError, match=field):
        batch_run(**{**seen("bad_publish", recovery=recovered(**change)), "log": [published(batch), removal(batch)]})


def test_a_bad_batch_that_is_still_public_is_no_result_yet():
    with pytest.raises(DrillError, match="not removed yet"):
        batch_run(**seen("bad_publish", recovery=recovered()))


def test_a_bad_batch_that_was_caught_needs_no_recovery():
    batch = batch_of("bad_publish")
    result = valid(batch_run(**seen("bad_publish", final=quarantined(batch, "audit", "unit_change", "detection_seconds"),
                                    checks=[dq(batch, "distribution", "block", 100)])))
    assert result["bad_rows_published"] == 0 and all(result[f] is None for f in CLASS_FIELDS["bad_publish"])


# --- upstream_outage --------------------------------------------------------------------------------------------------------

def test_an_outage_is_counted_from_the_last_landing():
    result = valid(outage(checks=[finding(12), finding(-2000), finding(320)]))  # an older outage, and the next check
    assert (result["t_landed"], result["t_detected"], result["seconds_to_detection"]) == ("1999-12-31T23:51:00Z", "2000-01-01T00:00:12Z", 552.0)
    assert result["t_final"] == "2000-01-01T00:00:30Z" and result["execution_name"] == "test-freshness"
    assert [(c["name"], c["metric_value"], c["limit"]) for c in result["checks"]] == [("freshness", 540.0, 480.0)]


def test_an_outage_nobody_reported():
    result = valid(outage(check_run(["0", "", "", ""]), []))
    assert (result["final_status"], result["caught_at_stage"], result["label"], result["within_limit"], result["t_landed"]) == ("no_batch", "none", None, False, None)


@pytest.mark.parametrize("checks, stage, in_time", [([finding()], "freshness", None), ([], "none", False)])
def test_a_failed_freshness_check(checks, stage, in_time):
    """With the row but without an output nobody knows the last landing, so there are no seconds."""
    result = valid(outage(check_run(fail="Diagnose"), checks))
    assert (result["final_status"], result["caught_at_stage"], result["label"], result["within_limit"]) == ("error", stage, None, in_time)
    assert result["seconds_to_detection"] is None and result["stage_as_expected"] is False


@pytest.mark.parametrize("execution, checks, message", [
    (check_run(), [], "do not belong together"),
    (check_run(["0", "", "", ""]), [finding()], "do not belong together"),
    (check_run(), [finding(12), finding(-300)], "an earlier check"),
    (check_run(["1", "another_source", *STALE[2:]]), [finding()], "another source"),
    (replace(check_run(), stopped=None), [finding()], "still running"),
    (replace(check_run(), output="{"), [finding()], "not JSON"),
])
def test_an_execution_that_does_not_fit_is_refused(execution, checks, message):
    with pytest.raises(DrillError, match=message):
        outage(execution, checks)


# --- aborted runs --------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("cls", GOOD)
def test_a_run_aborted_before_anything_was_sent(cls):
    result = valid(aborted(run_of(cls), CATALOGUE[cls], "the generator failed"))
    assert (result["final_status"], result["abort_reason"], result["caught_at_stage"], result["batch_id"]) == ("aborted", "the generator failed", None, None)
    assert set(CLASS_FIELDS.get(cls, ())) <= set(result)


def test_an_aborted_run_keeps_what_was_observed():
    observed = seen("control", checks=[dq(batch_of("control"), "distribution", "block", 100)])
    del observed["log"][0]  # no final status
    result = valid(aborted(reason="gave up waiting", **observed))
    assert (result["caught_at_stage"], result["t_final"], result["label"], result["seconds_to_detection"]) == ("audit", None, None, None)
    recovery = seen("bad_publish", recovery=Recovery(decided=at(200)))
    result = valid(aborted(reason="the removal failed", **recovery))
    assert (result["bad_rows_published"], result["label"], result["t_decision"], result["t_unpublished"]) == (60, "nothing_wrong", "2000-01-01T00:03:20Z", None)
    result = valid(aborted(run_of("upstream_outage"), CATALOGUE["upstream_outage"], "closed early", execution=check_run(), checks=[finding()]))
    assert (result["caught_at_stage"], result["label"], result["label_correct"]) == ("freshness", "upstream_outage", None)


@pytest.mark.parametrize("reason", ["", "two\nlines", "x" * 201, "denied: arn:aws:sts::111122223333:assumed-role/x", "account 111122223333",
                                    "mail " + "@".join(["x", "y"]), "\\".join(["C:", "Users", "x"])])
def test_the_reason_is_one_public_line(reason):
    with pytest.raises(DrillError, match="abort_reason"):
        aborted(run_of("control"), CATALOGUE["control"], reason)


def test_rows_of_an_aborted_run_need_their_batch_or_execution():
    for cls, checks in (("control", [dq(batch_of("control"), "schema", "pass", 0)]), ("upstream_outage", [finding()])):
        with pytest.raises(DrillError, match="rows without"):
            aborted(run_of(cls), CATALOGUE[cls], "TEST DATA", checks=checks)


# --- strict rows -----------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("part, column, bad", [
    ("log", "rows_inserted", "1e2"), ("log", "rows_inserted", None), ("log", "rows_existing", ""), ("log", "rows_existing", "-1"),
    ("log", "snapshot_before", "5.5E18"), ("log", "recorded_at", None), ("log", "recorded_at", "2000-02-30 00:00:00"),
    ("log", "recorded_at", "2000-01-01 00:01:40 Europe/Prague"), ("log", "recorded_at", "2000-01-01T00:01:40"), ("log", "landed_at", "today"),
    ("log", "row_count", 100), ("checks", "failing_rows", None), ("checks", "failing_rows", "many"), ("checks", "metric_value", "NaN"),
    ("checks", "metric_value", "1e999"), ("checks", "limit_value", "Infinity"), ("checks", "row_count", "1.5"), ("checks", "recorded_at", "\u0662000-01-01 00:00:00"),
])
def test_an_unusable_value_names_its_column_and_not_itself(part, column, bad):
    observed = seen("control")
    observed[part][0] = {**observed[part][0], column: bad}
    with pytest.raises(DrillError, match=rf"\.{column}: ") as caught:
        batch_run(**observed)
    assert not bad or str(bad) not in str(caught.value)


def test_a_column_that_was_not_selected_is_no_null():
    observed = seen("control")
    del observed["log"][0]["snapshot_before"]
    with pytest.raises(DrillError, match="ops_batches.snapshot_before: the column is missing"):
        batch_run(**observed)
    observed["log"][0]["snapshot_before"] = None  # the first commit of the table
    assert valid(batch_run(**observed))["snapshot_before"] is None


@pytest.mark.parametrize("part, column, bad", [
    ("log", "batch_id", "f" * 16), ("checks", "batch_id", "f" * 16), ("log", "object_sha256", "f" * 64), ("log", "row_count", "99"),
    ("log", "s3_key", "incoming/other"), ("log", "landed_at", ts(5)), ("log", "source", "other"), ("log", "execution_name", "second-delivery"),
])
def test_rows_of_something_else_are_refused(part, column, bad):
    observed = seen("control")
    observed[part][0] = {**observed[part][0], column: bad}
    with pytest.raises(DrillError, match=column):
        batch_run(**observed)


def test_a_batch_on_its_way_has_no_result():
    batch = batch_of("control")
    with pytest.raises(DrillError, match="no final status"):
        batch_run(**{**seen("control"), "log": [log_row(batch, "received", 10), log_row(batch, "audited", 50)]})


def test_times_need_a_zone_and_become_utc():
    observed = {**seen("control"), "t_sent": datetime(2000, 1, 1, 1, tzinfo=timezone(timedelta(hours=1)))}
    assert batch_run(**observed)["t_sent"] == "2000-01-01T00:00:00Z"
    with pytest.raises(DrillError, match="t_sent"):
        batch_run(**{**observed, "t_sent": datetime(2000, 1, 1)})
    assert mart_correction(at(0), [{"started_at": "2000-01-01 00:05:00.000 UTC", "finished_at": "2000-01-01 00:06:00.000 UTC"}])["seconds_to_mart_correction"] == 360


def test_an_execution_arn_is_refused_without_repeating_it():
    arn = "arn:aws:states:eu-north-1:111122223333:execution:x:y"
    with pytest.raises(DrillError, match="execution_name") as caught:
        aborted(run_of("control"), CATALOGUE["control"], "TEST DATA", execution=Execution(arn, at(1)))
    assert "111122223333" not in str(caught.value)


# --- the file ------------------------------------------------------------------------------------------------------------------------

def test_the_file_is_stable_and_never_replaced(tmp_path):
    result = as_expected("late_data")
    path = write(result, tmp_path / "new")
    data = path.read_bytes()
    assert path.name == "20000101T000000Z-late_data-1.json" and b"\r" not in data and data.endswith(b"}\n") and data.startswith(b'{\n  "schema": 1,\n  "run": ')
    assert json.loads(data) == result and list(json.loads(data)) == [f for f in VALIDATOR.schema["properties"] if f in result]
    shuffled = write(dict(reversed(result.items())), tmp_path / "other")
    assert shuffled.read_bytes() == data, "the order of the fields is the schema's"
    with pytest.raises(FileExistsError):
        write(result, tmp_path / "new")
    assert path.read_bytes() == data


@pytest.mark.parametrize("change", [{"label_correct": False}, {"t_final": "2000-02-30T00:00:00Z"}, {"seconds_to_detection": None},
                                    {"class": "control"}, {"class": "poisoned_record"}, {"note": "x"}])
def test_a_changed_result_is_not_written(tmp_path, change):
    with pytest.raises(ValueError):
        write({**as_expected("duplicate_batch"), **change}, tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_the_module_never_talks_to_aws():
    source = (drill_result.Path(drill_result.__file__)).read_text(encoding="utf-8")
    assert not re.search(r"\b(boto3|botocore|urllib|requests|subprocess|socket)\b", source)
