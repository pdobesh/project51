"""Every path of the state machine rl-data-action (docs/interfaces.md, section 9), walked without AWS."""

from __future__ import annotations

import datetime as dt
import json
import re

import pytest
from action_machine import VALUES, Aws, Execution, action_rows, database, definition, every_state, log_batch

from triage_ops import actions

BATCH = "a1b2c3d4e5f60718"
PROPOSAL = f"20261223T100000Z-{BATCH}"
STATES = definition()["States"]
EVERY = every_state(definition())
# The three queries. When one gives no answer: how the execution ends, its rows, and how often the query is submitted.
QUERIES = {
    "WriteStarted": ("ActionFailed", [("failed", "start_not_recorded")], 4),
    "ReadStatus": ("ActionFailed", [("started", "started"), ("failed", "status_not_read")], 3),
    "WriteEnd": ("EndNotRecorded", [("started", "started")], 4),
}


@pytest.fixture()
def con():
    return database()


def given(action: str = "unpublish_batch", **changes) -> dict:
    return {"proposal_id": PROPOSAL, "proposal_sha256": "ab" * 32, "batch_id": BATCH, "action": action,
            "proposed_at": "2026-12-23T10:00:00Z", "requested_at": "2026-12-23T10:05:00Z",
            "approved_run": "1234567890", "requested_by": "octocat", **changes}


def run(con, action: str = "unpublish_batch", *, status: str | None = "published", fail=None, unpublish=("SUCCEEDED",), query=None, **changes) -> tuple[Execution, Aws]:
    if status:
        log_batch(con, BATCH, status)
    aws = Aws(con, fail=fail, unpublish=unpublish, query=query)
    return Execution(aws, given(action, **changes), actions.execution_name(PROPOSAL, action)), aws


def ends(con) -> list[tuple[str, str]]:
    return [(row["status"], row["detail"]) for row in action_rows(con)]


STARTED = ("started", "started")


# --- the action is done -------------------------------------------------------------------------------------


def test_a_published_batch_is_unpublished_by_brief_12s_machine(con):
    done, aws = run(con, unpublish=("RUNNING", "RUNNING", "SUCCEEDED"))
    name = f"{PROPOSAL}-unpublish_batch"
    assert (done.status, done.visited.count("WaitForUnpublish")) == ("SUCCEEDED", 3)
    assert aws.started == [{"StateMachineArn": VALUES["unpublish_arn"], "Name": name,
                            "Input": {"batch_id": BATCH, "reason": f"approved action {name}"}}]
    assert ends(con) == [STARTED, ("succeeded", "unpublished")]


def test_the_rows_hold_every_column_of_the_table(con):
    run(con)
    for row in action_rows(con):
        recorded = row.pop("recorded_at")
        assert abs(recorded - dt.datetime.now(dt.UTC).replace(tzinfo=None)) < dt.timedelta(minutes=5)
        del row["status"], row["detail"]
        assert row == {**given(), "proposed_at": dt.datetime(2026, 12, 23, 10), "requested_at": dt.datetime(2026, 12, 23, 10, 5),
                       "execution_name": f"{PROPOSAL}-unpublish_batch"}


def test_rebuild_marts_checks_and_records_and_starts_nothing(con):
    done, aws = run(con, "rebuild_marts")
    assert done.status == "SUCCEEDED" and aws.started == []
    assert ends(con) == [STARTED, ("succeeded", "checked")]


def test_the_machine_knows_the_actions_of_the_table_and_asks_for_their_status():
    known = {rule["StringEquals"] for rule in STATES["WhichAction"]["Choices"]}
    assert known == set(actions.ACTIONS)
    assert {action.batch_status for action in actions.ACTIONS.values()} == {STATES["IsPublished"]["Choices"][0]["StringEquals"]}


# --- refused ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("action", actions.ACTIONS)
@pytest.mark.parametrize("status", [None, "received", "quarantined", "error", "unpublished", "Published"])
def test_a_batch_that_is_not_published_is_refused(con, action, status):
    done, aws = run(con, action, status=status)
    assert (done.status, done.error, aws.started) == ("FAILED", "ActionRefused", [])
    assert ends(con) == [STARTED, ("refused", "not_published")]


def test_the_latest_status_counts(con):
    log_batch(con, BATCH, "published", "2026-12-23 08:00:00")
    done, aws = run(con, status="unpublished")
    assert done.error == "ActionRefused" and aws.started == []


@pytest.mark.parametrize("action", ["release_batch", "backfill_marts", "", "UNPUBLISH_BATCH"])
def test_an_unknown_action_is_refused(con, action):
    done, aws = run(con, action)
    assert (done.error, aws.started) == ("ActionRefused", [])
    assert ends(con) == [STARTED, ("refused", "unknown_action")]


# --- failed -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("status", ["FAILED", "TIMED_OUT", "ABORTED"])
def test_a_failed_unpublish_is_recorded(con, status):
    done, _ = run(con, unpublish=("RUNNING", status))
    assert done.error == "ActionFailed" and ends(con) == [STARTED, ("failed", "unpublish_failed")]


def test_the_waiting_ends(con):
    done, aws = run(con, unpublish=("RUNNING",))
    assert done.error == "ActionFailed" and done.visited.count("WaitForUnpublish") == 180 and len(aws.started) == 1
    assert ends(con) == [STARTED, ("failed", "unpublish_not_confirmed")]


@pytest.mark.parametrize(("state", "detail"), [
    ("ReadStatusStart", "status_not_read"), ("ReadStatusPoll", "status_not_read"), ("ReadStatusResult", "status_not_read"),
    ("StartUnpublish", "unpublish_not_confirmed"), ("DescribeUnpublish", "unpublish_not_confirmed"),
])
def test_an_error_in_between_still_gets_its_end_row(con, state, detail):
    done, aws = run(con, fail={state: "States.TaskFailed"})
    assert done.error == "ActionFailed" and ends(con) == [STARTED, ("failed", detail)]
    assert len(aws.started) == (state == "DescribeUnpublish")


def test_without_the_first_row_nothing_runs(con):
    done, aws = run(con, fail={"WriteStartedStart": "States.Timeout"})
    assert done.error == "ActionFailed" and aws.started == [] and "ReadStatus" not in done.visited
    assert ends(con) == [("failed", "start_not_recorded")]


@pytest.mark.parametrize("status", ["published", "quarantined"])
def test_an_end_row_that_cannot_be_written_is_a_failed_execution(con, status):
    """Also when the action itself succeeded or was refused."""
    done, _ = run(con, status=status, fail={"WriteEndStart": "States.TaskFailed"})
    assert (done.status, done.error) == ("FAILED", "EndNotRecorded") and ends(con) == [STARTED]


# --- waiting for a query ------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", QUERIES)
def test_a_query_is_started_and_then_asked_every_two_seconds(name):
    """Not .sync: Step Functions notices the end of a query of 1 to 3 seconds only after about a minute (measured on
    2026-12-31). The same states as in the machines of Brief 12, and a limit for a query that never ends."""
    (branch,) = STATES[name]["Branches"]
    inner = {state.removeprefix(name): body for state, body in branch["States"].items()}
    assert branch["StartAt"] == f"{name}Start" and {body["Comment"] for body in inner.values()} == {"athena poll"}
    calls = {state: body["Resource"].split(":")[-1] for state, body in inner.items() if body["Type"] == "Task"}
    assert calls == {"Start": "startQueryExecution", "Poll": "getQueryExecution", "Stop": "stopQueryExecution"}
    assert inner["Wait"] == {"Type": "Wait", "Comment": "athena poll", "Seconds": 2, "Next": f"{name}Poll"}
    assert inner["Start"]["Retry"][0]["IntervalSeconds"] == 10, "a write whose answer was lost has ended before the next one starts"


def test_the_three_queries_differ_only_in_the_statement():
    texts = set()
    for name in QUERIES:
        (branch,) = json.loads(json.dumps(STATES[name]["Branches"]).replace(name, "Query"))
        del branch["States"]["QueryStart"]["Parameters"]
        texts.add(json.dumps(branch))
    assert len(texts) == 1
    assert not [name for name, state in EVERY.items() if state.get("Resource", "").endswith(".sync")]


@pytest.mark.parametrize("end", ["FAILED", "CANCELLED"])
@pytest.mark.parametrize("name", QUERIES)
def test_a_query_that_fails_is_submitted_again_and_then_given_up(con, name, end):
    error, rows, attempts = QUERIES[name]
    done, aws = run(con, query={name: [("QUEUED", "RUNNING", end)]})
    assert (done.error, ends(con), aws.attempts.count(name), aws.stopped) == (error, rows, attempts, [])


@pytest.mark.parametrize("name", QUERIES)
def test_a_query_that_fails_once_changes_nothing(con, name):
    done, aws = run(con, query={name: [("FAILED",), ("SUCCEEDED",)]})
    assert (done.status, aws.attempts.count(name)) == ("SUCCEEDED", 2)
    assert ends(con) == [STARTED, ("succeeded", "unpublished")]


@pytest.mark.parametrize("fail", [False, True])
@pytest.mark.parametrize("state", ["QUEUED", "RUNNING"])
@pytest.mark.parametrize("name", QUERIES)
def test_a_query_that_never_ends_is_stopped_after_five_minutes_and_not_repeated(con, name, state, fail):
    """Also when it cannot be stopped."""
    error, rows, _ = QUERIES[name]
    done, aws = run(con, query={name: [(state,)]}, fail={f"{name}Stop": "States.TaskFailed"} if fail else None)
    assert (done.error, ends(con), aws.attempts.count(name), len(aws.stopped)) == (error, rows, 1, 0 if fail else 1)
    assert done.visited.count(f"{name}Wait") * STATES[name]["Branches"][0]["States"][f"{name}Wait"]["Seconds"] == 300


@pytest.mark.parametrize("name", QUERIES)
def test_a_query_whose_state_cannot_be_read_ends_like_a_failed_one(con, name):
    """The write itself may have succeeded. Then its row is there, once."""
    error, rows, attempts = QUERIES[name]
    written = {"WriteStarted": [STARTED, *rows], "WriteEnd": [*rows, ("succeeded", "unpublished")]}.get(name, rows)
    done, aws = run(con, fail={f"{name}Poll": "States.TaskFailed"})
    assert (done.error, ends(con), aws.attempts.count(name)) == (error, written, attempts)


def test_the_number_of_transitions_in_the_readme(con):
    """A removal of two minutes: 56 when each query has ended at the first question, and 4 for each further question."""
    minutes = ("RUNNING",) * 5 + ("SUCCEEDED",)
    quick, _ = run(con, unpublish=minutes, query={name: [("SUCCEEDED",)] for name in QUERIES})
    usual, _ = run(con, unpublish=minutes)
    assert (len(quick.visited), len(usual.visited)) == (56, 68)


# --- the input ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("field", given())
@pytest.mark.parametrize("value", [None, 7, "x' || (SELECT 'y') || '", "'"])
def test_an_input_that_could_leave_its_literal_stops_before_the_first_query(con, field, value):
    done, aws = run(con, **{"action": "unpublish_batch", field: value})
    assert done.error == "InvalidInput" and aws.queries == [] and action_rows(con) == []


@pytest.mark.parametrize("field", given())
def test_a_missing_input_stops_too(con, field):
    aws = Aws(con)
    done = Execution(aws, {name: value for name, value in given().items() if name != field}, "x")
    assert done.error == "InvalidInput" and aws.queries == []


def test_a_name_with_a_quote_stops_too(con):
    aws = Aws(con)
    assert Execution(aws, given(), "it's").error == "InvalidInput" and aws.queries == []


def test_other_characters_stay_text(con):
    odd = 'a"b\\c;--?{}\n$.x'
    run(con, requested_by=odd, proposed_at="yesterday")
    assert [(row["requested_by"], row["proposed_at"]) for row in action_rows(con)] == [(odd, None)] * 2


def test_no_statement_is_built_from_the_input():
    queries = [state["Parameters"] for state in EVERY.values() if state.get("Resource", "").endswith("startQueryExecution")]
    assert len(queries) == 3 and all("QueryString" in query and "QueryString.$" not in query for query in queries)


def test_a_repeated_write_adds_no_row(con):
    """A query can succeed although its answer was lost, and then the retry comes."""
    run(con)
    run(con)
    assert ends(con) == [STARTED, ("succeeded", "unpublished")]


# --- the graph ----------------------------------------------------------------------------------------------


def targets(state: dict) -> set[str]:
    return ({state[key] for key in ("Next", "Default") if key in state}
            | {rule["Next"] for key in ("Choices", "Catch") for rule in state.get(key, [])})


def test_every_task_has_a_limit_a_retry_and_a_catch_for_everything():
    """Inside a query the catch is the one around it, and the limit of a query is the number of questions."""
    for name, state in EVERY.items():
        if state["Type"] == "Task":
            assert state["TimeoutSeconds"] and state["Retry"], name
        if name in STATES and state["Type"] in ("Task", "Parallel"):
            assert state["Retry"], name
            assert state["Catch"][-1]["ErrorEquals"] == ["States.ALL"] and state["Catch"][-1]["ResultPath"] == "$.error", name


def test_after_the_input_check_every_path_goes_through_the_end_row():
    """Without WriteEnd no end can be reached, except the one for an input that is not usable."""
    seen, todo = set(), ["CheckInput"]
    while todo:
        name = todo.pop()
        if name not in seen and name != "WriteEnd":
            seen.add(name)
            todo += targets(STATES[name])
    assert {name for name in seen if STATES[name]["Type"] in ("Succeed", "Fail")} == {"InvalidInput"}
    for graph in (definition(), *(STATES[name]["Branches"][0] for name in QUERIES)):
        assert set().union(*map(targets, graph["States"].values())) | {graph["StartAt"]} == set(graph["States"]), "no state is unreachable or missing"


def test_the_causes_are_fixed_texts():
    fails = [state for state in STATES.values() if state["Type"] == "Fail"]
    assert len(fails) == 4 and all(set(state) == {"Type", "Error", "Cause"} and not re.search(r"[$\d]", state["Cause"]) for state in fails)
