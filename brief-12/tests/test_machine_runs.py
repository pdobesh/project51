"""Whole executions of rl-data-ingest and rl-data-unpublish, walked by asl_run.py on DuckDB.

The other tests check the graph, the fields and each statement; here they work together: the
statements the Lambda renders, in the order the definition runs them, on one set of tables.
"""

from __future__ import annotations

import json

import pytest

from asl_run import Aws, Execution, PathMissing, arn_of, definition
from ops.render_check import CHECK_NAMES, load_limits
from ops.render_sql import render_set
from test_pipeline_sql import FAILURE, Lake, make_batch

INGEST, UNPUBLISH = definition("statemachine.asl.json"), definition("unpublish.asl.json")
FIRST, SECOND = "a1b2c3d4e5f60718", "c000000000000002"
LOCK = "lock#rl_stg.stg_events"


@pytest.fixture()
def lake() -> Lake:
    return Lake()


def batch_of(case: str, batch_id: str, **overrides) -> dict:
    batch = make_batch(case)
    old = batch["batch_id"]
    return {**{k: v.replace(old, batch_id) if isinstance(v, str) else v for k, v in batch.items()}, **overrides}


def ingest(lake: Lake, case: str = "good", batch_id: str = FIRST, name: str = "run-1", validation=None, fail=None, **overrides) -> Execution:
    batch = batch_of(case, batch_id, **overrides)
    lake.load(case, batch)
    event = {"time": batch["landed_at"], "detail": {"bucket": {"name": "rl-data-raw"},
             "object": {"key": batch["s3_key"], "version-id": "v1", "size": 1}}}
    return Execution(INGEST, Aws(lake, batch, validation, fail), event, name)


def unpublish(lake: Lake, batch_id: str = FIRST, fail=None, locks=None, reason="wrong values, ticket 12") -> Execution:
    aws = Aws(lake, fail=fail)
    aws.locks.update(locks or {})
    return Execution(UNPUBLISH, aws, {"batch_id": batch_id, "reason": reason, "extra": "ignored"}, "unpublish-1")


def status(lake: Lake, batch_id: str = FIRST) -> dict | None:
    return next((r for r in lake.rows("rl_ops.v_batch_status") if r["batch_id"] == batch_id), None)


def log(lake: Lake) -> list[str]:
    return [r["status"] for r in lake.rows("rl_ops.ops_batches")]


def published_rows(lake: Lake) -> int:
    return lake.con.execute("SELECT count(*) FROM rl_stg.stg_events").fetchone()[0]


# --- ingest --------------------------------------------------------------------------------------

def test_a_good_batch_is_published_with_five_lambda_calls_and_fifteen_queries(lake):
    run = ingest(lake)
    assert (run.status, run.end) == ("Succeed", "Published")
    assert log(lake) == ["received", "validated", "audited", "published"] and published_rows(lake) == 120
    assert run.aws.calls.count("lambda:invoke") == 5, "PLAN.md D28"
    assert run.aws.calls.count("athena:startQueryExecution.sync") == 15
    assert len(run.visited) == 37, "the cost estimate in PLAN.md section 9 uses this number"
    assert not run.aws.locks and status(lake)["lock_released_at"] is not None


def test_the_state_stays_far_below_the_limit(lake):
    """Step Functions allows 256 KiB between two states. The checks grow with the fields in limits.yaml."""
    run = ingest(lake)
    assert run.largest < 100_000, run.largest


def test_the_statements_fit_when_the_contracts_grow():
    """Four types with 28 fields each, more than limits.yaml lists today; the checks have one block per field."""
    limits = load_limits()
    limits["event_types"] = {f"event_type_{t}": {"required": [f"a_payload_field_{t}_{n}" for n in range(28)],
                                                 "numeric": {f"a_payload_field_{t}_{n}": {"unit": "s"} for n in range(9)}} for t in range(4)}
    size = len(json.dumps(render_set("intake", {"batch": make_batch()}, limits=limits)))
    assert size < 150_000, f"{size} of the 262,144 bytes a state may hold"


def test_the_same_event_twice_writes_nothing_the_second_time(lake):
    ingest(lake)
    before = lake.rows("rl_ops.ops_batches")
    again = Execution(INGEST, Aws(lake, make_batch()), {"time": "x", "detail": {"bucket": {"name": "b"}, "object": {"key": "k", "version-id": "v", "size": 1}}})
    assert (again.status, again.end) == ("Succeed", "AlreadyRegistered")
    assert lake.rows("rl_ops.ops_batches") == before


def test_known_bytes_under_a_new_key_are_a_duplicate(lake):
    ingest(lake)
    run = ingest(lake, batch_id=SECOND)
    assert (run.status, run.end) == ("Succeed", "DuplicateObject")
    assert status(lake, SECOND)["status"] == "duplicate_object" and published_rows(lake) == 120


@pytest.mark.parametrize("times", [{}, {"occurred_min": None, "occurred_max": None}], ids=["readable times", "no readable time"])
def test_a_failed_validation_ends_in_quarantine(lake, times):
    """Also when no event had a readable occurred_at: the checks cannot be rendered then."""
    run = ingest(lake, validation={"ok": False, "failures": [FAILURE], "failure_count": 3}, **times)
    assert (run.status, run.end) == ("Succeed", "Quarantined"), run.error
    row = status(lake)
    assert (row["status"], row["stage"], row["label"]) == ("quarantined", "validate", "schema_drift")
    assert run.aws.copies == [make_batch()["quarantine_key"]] and published_rows(lake) == 0
    assert "RunCheck" not in run.visited


def test_a_failed_check_ends_in_quarantine(lake):
    run = ingest(lake, "null_explosion")
    batch_id = FIRST
    assert (run.status, run.end) == ("Succeed", "Quarantined"), run.error
    row = status(lake, batch_id)
    assert (row["stage"], row["label"], row["label_column"]) == ("audit", "null_explosion", "run")
    assert run.visited.count("RunCheck") == len(CHECK_NAMES) and published_rows(lake) == 0 and not run.aws.locks


def test_a_check_that_did_not_run_stops_the_batch(lake):
    batch = batch_of("null_explosion", FIRST)
    lake.load("null_explosion", batch)
    aws = Aws(lake, batch)
    aws.short_checks = True
    run = Execution(INGEST, aws, {"time": "x", "detail": {"bucket": {"name": "b"}, "object": {"key": "k", "version-id": "v", "size": 1}}})
    assert (run.status, run.error) == ("Fail", "IngestFailed")
    assert status(lake)["status"] == "error" and status(lake)["reason"] == "checks_missing" and published_rows(lake) == 0


def test_the_guard_counts_the_checks_the_renderer_has():
    rule, = INGEST["States"]["AllChecksRan"]["Choices"]
    assert rule["Variable"] == f"$.audit_runs[{len(CHECK_NAMES) - 1}].query_id"
    assert [c["check"] for c in render_set("intake", {"batch": make_batch()})["checks"]] == list(CHECK_NAMES)


@pytest.mark.parametrize("state", ["LookupSha", "Validate", "RunCheck", "WriteAudited", "Merge", "ReadSnapshot"])
def test_a_batch_that_ended_in_error_can_be_sent_again(lake, state):
    """PLAN.md D27: same bytes, new key, new batch_id."""
    failed = ingest(lake, fail={state: "States.TaskFailed"})
    assert (failed.status, failed.error) == ("Fail", "IngestFailed")
    assert status(lake)["status"] == "error" and not failed.aws.locks
    run = ingest(lake, batch_id=SECOND, name="run-2")
    assert (run.status, run.end) == ("Succeed", "Published"), run.error
    assert published_rows(lake) == 120, "never twice, also when the first merge had happened"
    assert ingest(lake, batch_id="c000000000000003").end == "DuplicateObject", "after a success the bytes are known"


@pytest.mark.parametrize("last", ["received", "validated", "audited", "published", "quarantined", "duplicate_object", "unpublished"])
def test_every_other_latest_status_makes_it_a_duplicate(lake, last):
    lake.log(batch_id=FIRST, object_sha256=make_batch()["object_sha256"], status="error", recorded_at="2026-12-23 09:00:00")
    lake.log(batch_id=FIRST, object_sha256=make_batch()["object_sha256"], status=last, recorded_at="2026-12-23 09:00:01")
    assert ingest(lake, batch_id=SECOND).end == "DuplicateObject"


# --- unpublish -----------------------------------------------------------------------------------

def test_a_published_batch_is_removed_and_recorded(lake):
    ingest(lake)
    lake.con.execute("INSERT INTO rl_stg.stg_events SELECT * REPLACE ('other' AS event_id, 'h' AS content_sha256, "
                     "'ffffffffffffffff' AS batch_id) FROM rl_stg.stg_events LIMIT 1")
    before = status(lake)
    run = unpublish(lake)
    assert (run.status, run.end) == ("Succeed", "Unpublished"), run.error
    assert published_rows(lake) == 1, "the row of another batch stays"
    row = status(lake)
    changed = {k for k in row if row[k] != before[k]}
    assert changed == {"status", "reason", "execution_name", "rows_deleted", "snapshot_before", "snapshot_after",
                       "lock_acquired_at", "lock_released_at", "recorded_at"}
    assert (row["status"], row["rows_deleted"], row["rows_inserted"]) == ("unpublished", 120, 120)
    assert row["reason"] == "wrong values, ticket 12" and row["execution_name"] == "unpublish-1"
    assert (row["snapshot_before"], row["snapshot_after"]) == (before["snapshot_after"], before["snapshot_after"] + 1)
    assert not run.aws.locks


def test_a_removed_batch_does_not_come_back_by_accident(lake):
    ingest(lake)
    unpublish(lake)
    assert ingest(lake, batch_id=SECOND).end == "DuplicateObject" and published_rows(lake) == 0
    assert ingest(lake, batch_id="c000000000000003", object_sha256="cd" * 32).end == "Published", "corrected bytes do"
    assert published_rows(lake) == 120


@pytest.mark.parametrize("prepare", [
    lambda lake: None,
    lambda lake: lake.log(batch_id=FIRST, status="received", rows_inserted=120),
    lambda lake: lake.log(batch_id=FIRST, status="audited"),
    lambda lake: lake.log(batch_id=FIRST, status="quarantined"),
    lambda lake: lake.log(batch_id=FIRST, status="published", rows_inserted=0),
    lambda lake: (ingest(lake), unpublish(lake)),
], ids=["unknown", "received", "audited", "quarantined", "nothing inserted", "already removed"])
def test_other_batches_are_refused_before_the_lock(lake, prepare):
    prepare(lake)
    before = lake.rows("rl_ops.ops_batches")
    run = unpublish(lake)
    assert (run.status, run.error) == ("Fail", "NotRemovable")
    assert "dynamodb:putItem" not in run.aws.calls and lake.rows("rl_ops.ops_batches") == before


def test_a_batch_in_error_whose_rows_are_public_can_be_removed(lake):
    ingest(lake, fail={"WritePublished": "States.TaskFailed"})
    assert status(lake)["status"] == "error" and published_rows(lake) == 120
    assert unpublish(lake).end == "Unpublished"
    assert published_rows(lake) == 0 and status(lake)["rows_deleted"] == 120


def test_a_batch_in_error_without_rows_is_left_alone(lake):
    ingest(lake, fail={"Merge": "States.TaskFailed"})
    run = unpublish(lake)
    assert (run.status, run.error) == ("Fail", "UnpublishFailed") and "NothingToRemove" in run.visited
    assert status(lake)["status"] == "error" and not run.aws.locks, "its bytes may still come again"


@pytest.mark.parametrize("state", ["CountRows", "DeleteRows", "CountLeft", "ReadSnapshot"])
def test_a_failure_under_the_lock_releases_it_and_writes_no_row(lake, state):
    ingest(lake)
    before = lake.rows("rl_ops.ops_batches")
    run = unpublish(lake, fail={state: "States.TaskFailed"})
    assert (run.status, run.error) == ("Fail", "UnpublishFailed") and not run.aws.locks
    assert lake.rows("rl_ops.ops_batches") == before
    assert unpublish(lake).end == "Unpublished", "a second start finishes the work"
    assert published_rows(lake) == 0 and status(lake)["status"] == "unpublished"


def test_a_removal_that_was_not_recorded_is_recorded_by_the_next_start(lake):
    ingest(lake)
    assert unpublish(lake, fail={"WriteRow": "States.TaskFailed"}).status == "Fail"
    assert status(lake)["status"] == "published" and published_rows(lake) == 0
    run = unpublish(lake)
    assert run.end == "Unpublished" and "DeleteRows" not in run.visited
    row = status(lake)
    assert (row["status"], row["rows_deleted"], row["snapshot_before"]) == ("unpublished", 0, None)


def test_a_failed_release_does_not_hide_the_removal(lake):
    ingest(lake)
    assert unpublish(lake, fail={"ReleaseLock": "DynamoDB.InternalServerError"}).end == "Unpublished"
    assert status(lake)["lock_released_at"] is None


# --- the lock of both machines (PLAN.md D6) ------------------------------------------------------

LONG_AGO, FAR_AWAY = "1", "99999999999"
LOCK_STATES = ("AcquireLock", "CountLockAttempt", "MayTryAgain", "ReadLock", "IsHolderNamed", "DescribeHolder", "HasHolderEnded",
               "ClearDeadLock", "ClearExpiredLock", "WaitForLock")


def lock_of(name: str, expires: str) -> dict:
    return {LOCK: {"pk": {"S": LOCK}, "holder": {"S": name}, "holder_arn": {"S": arn_of(name)}, "expires_at": {"N": expires}}}


class Contest:
    """One of the two machines meets a lock that another execution holds."""

    def __init__(self, machine: str, lake: Lake):
        self.machine = machine
        if machine == "unpublish":
            ingest(lake)
            self.aws, self.start = Aws(lake), {"batch_id": FIRST, "reason": "test"}
        else:
            batch = batch_of("good", FIRST)
            lake.load("good", batch)
            self.aws = Aws(lake, batch)
            self.start = {"time": "x", "detail": {"bucket": {"name": "b"}, "object": {"key": "k", "version-id": "v", "size": 1}}}
        self.lake = lake

    def run(self) -> Execution:
        return Execution(UNPUBLISH if self.machine == "unpublish" else INGEST, self.aws, self.start, "mine")

    def assert_done(self, run: Execution) -> None:
        assert run.end == ("Unpublished" if self.machine == "unpublish" else "Published"), run.error
        assert not self.aws.locks and published_rows(self.lake) == (0 if self.machine == "unpublish" else 120)

    def assert_gave_up(self, run: Execution, waits: int = 45) -> None:
        assert run.status == "Fail" and "LockedSection" not in run.visited
        assert (self.aws.waits, run.visited.count("CountLockAttempt")) == (waits, 46), "45 rounds, then the end"
        assert published_rows(self.lake) == (120 if self.machine == "unpublish" else 0)
        if self.machine == "ingest":
            assert (status(self.lake)["status"], status(self.lake)["reason"]) == ("error", "lock_timeout")


@pytest.fixture(params=["ingest", "unpublish"])
def contest(request, lake) -> Contest:
    return Contest(request.param, lake)


@pytest.mark.parametrize("ended", ["FAILED", "TIMED_OUT", "ABORTED", "SUCCEEDED"])
def test_the_lock_of_an_ended_execution_is_cleared_at_once(contest, ended):
    contest.aws.locks, contest.aws.executions[arn_of("other")] = lock_of("other", FAR_AWAY), ended
    contest.assert_done(contest.run())
    assert contest.aws.waits == 0


@pytest.mark.parametrize("state", ["RUNNING", "PENDING_REDRIVE", "SOMETHING_NEW"])
def test_a_lock_is_never_taken_from_an_execution_that_may_still_run(contest, state):
    """However old the lock is."""
    held = lock_of("other", LONG_AGO)
    contest.aws.locks, contest.aws.executions[arn_of("other")] = dict(held), state
    contest.assert_gave_up(contest.run())
    assert contest.aws.locks == held


def test_the_wait_ends_when_the_holder_releases_or_dies(contest):
    contest.aws.locks, contest.aws.executions[arn_of("other")] = lock_of("other", FAR_AWAY), "RUNNING"

    def third_wait():
        if contest.aws.waits == 2:
            contest.aws.executions[arn_of("other")] = "FAILED"
    contest.aws.before["WaitForLock"] = third_wait
    contest.assert_done(contest.run())
    assert contest.aws.waits == 3


def test_a_lock_released_before_it_was_read_is_no_error(contest):
    contest.aws.locks, contest.aws.executions[arn_of("other")] = lock_of("other", FAR_AWAY), "RUNNING"
    contest.aws.before["ReadLock"] = contest.aws.locks.clear
    contest.assert_done(contest.run())
    assert contest.aws.waits == 1


def test_only_an_expired_lock_is_cleared_when_the_holder_cannot_be_read(contest):
    contest.aws.locks = lock_of("unknown", LONG_AGO)
    contest.assert_done(contest.run())


def test_a_fresh_lock_of_an_unreadable_holder_stays(contest):
    held = lock_of("unknown", FAR_AWAY)
    contest.aws.locks = dict(held)
    contest.assert_gave_up(contest.run())
    assert contest.aws.locks == held


def test_two_executions_never_clear_each_others_lock(contest):
    """Between the look at the dead holder and the delete, a third execution takes the lock."""
    contest.aws.locks, contest.aws.executions[arn_of("other")] = lock_of("other", FAR_AWAY), "FAILED"
    third = lock_of("third", FAR_AWAY)

    def faster():
        contest.aws.locks, contest.aws.executions[arn_of("third")] = dict(third), "RUNNING"
    contest.aws.before["ClearDeadLock"] = faster
    contest.assert_gave_up(contest.run(), waits=44)  # the round that tried to clear does not wait
    assert contest.aws.locks == third


def test_a_repeated_put_after_a_lost_answer_is_not_a_held_lock(contest):
    contest.aws.locks = lock_of("mine", FAR_AWAY)
    contest.assert_done(contest.run())
    assert contest.aws.waits == 0


def test_a_batch_that_died_under_the_lock_does_not_block_the_next_one(lake):
    """The case D6 is about: no Catch sees the end of the execution, so nothing releases the lock."""
    batch = batch_of("good", FIRST)
    lake.load("good", batch)
    aws = Aws(lake, batch)

    def die():
        raise PathMissing("$.missing")
    aws.before["Merge"] = die
    event = {"time": "x", "detail": {"bucket": {"name": "b"}, "object": {"key": "k", "version-id": "v", "size": 1}}}
    assert Execution(INGEST, aws, event, "dead").status == "Died" and LOCK in aws.locks

    other = batch_of("good", SECOND, object_sha256="cd" * 32)
    lake.load("good", other)
    after = Aws(lake, other)
    after.locks, after.executions = aws.locks, aws.executions
    run = Execution(INGEST, after, event, "next")
    assert run.end == "Published" and after.waits == 0 and not after.locks, run.error


def test_both_machines_treat_the_lock_the_same_way():
    def text(machine: dict, state: str) -> str:
        found = json.dumps(machine["States"][state])
        for mine, common in (("$.register.batch.batch_id", "$.batch_id"), ("$.register.batch.", "$.found."),
                             ('"RenderError"', '"Failed"'), ('"LockTimeout"', '"Failed"')):
            found = found.replace(mine, common)
        return found
    for state in LOCK_STATES:
        assert text(INGEST, state) == text(UNPUBLISH, state), state
    assert INGEST["States"]["AcquireLock"]["Parameters"]["Item"]["pk"] == {"S": LOCK}
    for release in ("ReleaseLock", "ReleaseLockOnError"):
        assert INGEST["States"][release]["Parameters"] == UNPUBLISH["States"][release]["Parameters"]


@pytest.mark.parametrize("missing", ["batch_id", "reason"])
def test_a_start_without_an_input_stops_at_once(lake, missing):
    start = {"batch_id": FIRST, "reason": "x"}
    del start[missing]
    aws = Aws(lake)
    assert Execution(UNPUBLISH, aws, start).status == "Died" and not aws.calls


@pytest.mark.parametrize("batch_id", ["x' OR '1'='1", "", "A1B2C3D4E5F60718", "a1b2c3d4e5f60718\n"])
def test_a_bad_batch_id_never_reaches_athena(lake, batch_id):
    with pytest.raises(ValueError):  # the Lambda fails; Lambda errors that are not listed go to Failed
        unpublish(lake, batch_id=batch_id)


def test_the_removal_prints_no_cause_that_could_carry_an_arn():
    """The job runs in a public repository; DescribeExecution returns error and cause of the Fail state."""
    fails = [s for s in json.loads(json.dumps(UNPUBLISH["States"])).values() if s["Type"] == "Fail"]
    assert fails and all(set(s) <= {"Type", "Comment", "Error", "Cause"} and "$" not in s["Cause"] for s in fails)
