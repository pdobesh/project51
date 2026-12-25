"""The metric tool function with fake AWS clients (PLAN.md A6): the switch, the compiler, the budget and
Athena, in that order, and what each one answers when it stops a call."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
import yaml

from gateway.functions.metric import budget, handler, switch
from gateway.functions.metric.errors import RETRYABLE, is_error
from gateway.tests.fakes import ACCOUNT, RELEASE, World, context
from semantic import fixture_db
from semantic.compile import CODES, compile_request

SESSION = "session-0001"
REQUEST = {"metric": "drills_detected_within_limit", "dimensions": ["drill"], "start": "2026-12-14", "end": "2026-12-20", "limit": 50, "session_id": SESSION}
REJECTIONS = yaml.safe_load((Path(__file__).resolve().parents[2] / "semantic" / "tests" / "rejections.yaml").read_text(encoding="utf-8"))


@pytest.fixture
def world(model, duck):
    return World(model, duck)


def query(world: World, **changes) -> dict:
    return world.call("query_metric", {**REQUEST, **changes})


# --- the two tools ----------------------------------------------------------------------------------


def test_describe_dataset_lists_the_public_metrics_as_data(world, model):
    body = world.call("describe_dataset")
    assert {metric["name"] for metric in body["metrics"]} == set(model.metric_names("public"))
    assert body["semantic_sha256"] == model.sha256 and body["serve_release_id"] == "srv-2026-12-21-01"
    assert not world.athena.started and not world.dynamo.items, "no query and no budget for a description"
    json.dumps(body)


def test_query_metric_returns_typed_rows_with_the_release_the_evidence_id_and_the_sql(world, model, duck):
    body = query(world)
    request = {key: value for key, value in REQUEST.items() if key != "session_id"}
    expected = fixture_db.run(duck, compile_request(model, request, "duckdb"))
    assert body["rows"] == [list(row) for row in expected] and body["row_count"] == len(expected) > 1
    assert all(isinstance(row[0], str) and isinstance(row[1], int) for row in body["rows"])
    assert body["columns"] == [{"name": "drill", "type": "string"}, {"name": "drills_detected_within_limit", "type": "integer"}]
    assert body["serve_release_id"] == "srv-2026-12-21-01"
    assert body["evidence_id"] == "ev:athena:00000000-0000-4000-8000-000000000001"
    assert body["bytes_scanned"] == 3_000_000 and body["limit_reached"] is False
    assert "?" in body["sql"] and "2026-12-14" not in body["sql"] and body["parameters"] == ["'2026-12-14'", "'2026-12-20'"]
    started = world.athena.started[0]
    assert started["WorkGroup"] == "rl-data-agent" and started["QueryExecutionContext"] == {"Database": "rl_serve"}
    assert started["QueryString"] == body["sql"] and started["ExecutionParameters"] == body["parameters"]
    json.dumps(body)


def test_a_result_is_cut_at_the_limit_and_says_so(world):
    body = world.call("query_metric", {"metric": "batches_published", "dimensions": ["day"], "start": "2026-11-02", "end": "2026-12-20", "limit": 5, "session_id": SESSION})
    assert body["row_count"] == 5 and body["limit_reached"] is True
    assert all(isinstance(row[0], str) and len(row[0]) == 10 for row in body["rows"]), "a date is ISO text"


def test_double_boolean_and_null_values_are_typed(world):
    body = world.call("query_metric", {"metric": "median_detection_seconds", "dimensions": ["drill"], "start": "2026-11-02", "end": "2026-12-20", "limit": 50, "session_id": SESSION})
    assert {row[0]: type(row[1]) for row in body["rows"]} == {"bad-release": float, "disk-full": float, "oom-kill": float, "restore-db": type(None), "silent-stop": float}
    body = world.call("query_metric", {"metric": "drill_runs", "dimensions": ["within_limit"], "start": "2026-11-02", "end": "2026-12-20", "limit": 50, "session_id": SESSION})
    assert [row[0] for row in body["rows"]] == [False, True, None], "restore-db has no detection limit"
    body = world.call("query_metric", {"metric": "share_detected_within_limit", "dimensions": [], "start": "2026-01-01", "end": "2026-01-02", "limit": 50, "session_id": SESSION})
    assert body["rows"] == [[None]], "no rows in the range: a ratio is null, not an error"


# --- 1. the switch ----------------------------------------------------------------------------------


@pytest.mark.parametrize("value", ["false", "True", "1", "", None, " true"])
def test_anything_but_true_disables_every_tool(model, duck, value):
    world = World(model, duck)
    world.ssm.values[switch.ENABLED_PARAMETER] = value
    assert world.call("describe_dataset") == {"error": "agent disabled", "retryable": False}
    assert query(world) == {"error": "agent disabled", "retryable": False}
    assert not world.athena.started and not world.dynamo.items


def test_a_switch_that_cannot_be_read_disables_the_tool(world):
    world.ssm.fail = True
    assert query(world) == {"error": "agent disabled", "retryable": False}


def test_the_switch_is_read_again_after_ten_seconds_and_not_before(world):
    assert "rows" in query(world)
    world.ssm.values[switch.ENABLED_PARAMETER] = "false"
    world.clock.now += 9.0
    assert "rows" in query(world), "inside the cache window the old answer stands"
    assert world.ssm.calls == 1
    world.clock.now += 1.5
    assert query(world)["error"] == "agent disabled"
    assert world.ssm.calls == 2 and switch.CACHE_SECONDS <= 10


def test_a_failure_to_read_is_cached_for_the_same_window(world):
    world.ssm.fail = True
    query(world), query(world)
    assert world.ssm.calls == 1
    world.ssm.fail = False
    world.clock.now += 10.0
    assert "rows" in query(world)


@pytest.mark.parametrize("release", [None, "", "not json", "[]", '{"serve_release_id": 7}', '{"serve_release_id": "a b"}', '{"release": "x"}'])
def test_without_a_release_record_no_query_runs(model, duck, release):
    world = World(model, duck)
    world.ssm.values[switch.RELEASE_PARAMETER] = release
    assert query(world) == {"error": "release_unknown", "retryable": True}
    assert not world.athena.started and not world.dynamo.items
    assert world.call("describe_dataset")["serve_release_id"] is None


# --- 2. the compiler --------------------------------------------------------------------------------


def test_an_undefined_metric_returns_the_defined_ones(world, model):
    body = query(world, metric="revenue")
    assert body == {"error": "unknown_metric", "retryable": False, "metrics": model.metric_names("public")}


@pytest.mark.parametrize("row", REJECTIONS["rows"], ids=lambda row: f"{row['id']:02d}-{row['code']}")
def test_a_rejected_request_costs_no_query_and_no_budget(world, row):
    event = copy.deepcopy(REJECTIONS["base"])
    event.update(copy.deepcopy(row.get("set", {})))
    for key in row.get("unset", []):
        del event[key]
    body = world.call("query_metric", {**event, "session_id": SESSION})
    assert is_error(body) and body["error"] == row["code"] and body["retryable"] is False
    assert not world.athena.started and not world.dynamo.items


@pytest.mark.parametrize("session_id", [None, "", "short", "has space 12345", "x" * 65, 12345678, "a'; DROP--1"])
def test_a_missing_or_malformed_session_id_is_refused(world, session_id):
    event = dict(REQUEST)
    if session_id is None:
        del event["session_id"]
    else:
        event["session_id"] = session_id
    assert world.call("query_metric", event) == {"error": "bad_session", "retryable": False}
    assert not world.athena.started


# --- 3. the budget ----------------------------------------------------------------------------------


def test_the_twenty_first_query_of_a_session_is_refused(world):
    for _ in range(budget.SESSION_MAX_QUERIES):
        assert "rows" in query(world)
    assert query(world) == {"error": "budget_exhausted", "retryable": False, "limit": "queries"}
    assert len(world.athena.started) == 20 and world.session(SESSION)["query_count"] == 20
    assert "rows" in query(world, session_id="session-0002"), "another session has its own budget"


def test_a_session_cannot_scan_more_than_500_mb(model, duck):
    world = World(model, duck, scanned=budget.RESERVE_BYTES)  # every query scans the most one query can
    for _ in range(5):
        assert "rows" in query(world)
    assert world.session(SESSION)["scanned_bytes"] == budget.SESSION_MAX_BYTES
    assert query(world) == {"error": "budget_exhausted", "retryable": False, "limit": "bytes"}
    assert len(world.athena.started) == 5


def test_after_a_query_the_session_is_charged_what_it_scanned(world):
    query(world)
    assert world.session(SESSION) == {"query_count": 1, "scanned_bytes": 3_000_000, "expires_at": world.session(SESSION)["expires_at"]}
    assert world.dynamo.items["day#2026-12-23"]["scanned_bytes"] == 3_000_000


def test_the_day_limit_holds_across_sessions(model, duck, monkeypatch):
    monkeypatch.setattr(budget, "DAY_MAX_QUERIES", 3)
    world = World(model, duck)
    for number in range(3):
        assert "rows" in query(world, session_id=f"session-{number:04d}")
    assert query(world, session_id="session-9999") == {"error": "budget_exhausted", "retryable": False, "limit": "queries"}
    assert "session#session-9999" not in world.dynamo.items, "a refused transaction writes nothing"


def test_a_budget_table_that_fails_stops_the_query(world):
    world.dynamo.fail = "ProvisionedThroughputExceededException"
    assert query(world) == {"error": "unavailable", "retryable": True}
    assert not world.athena.started


# --- 4. Athena --------------------------------------------------------------------------------------


def test_a_query_the_workgroup_cancels_at_its_scan_limit(model, duck):
    world = World(model, duck, scanned=budget.RESERVE_BYTES, outcome="SCAN_LIMIT")
    assert query(world) == {"error": "scan_limit_exceeded", "retryable": False}
    assert world.session(SESSION)["scanned_bytes"] == budget.RESERVE_BYTES, "a cancelled query is billed and counted"


def test_a_failed_query(model, duck):
    world = World(model, duck, scanned=0, outcome="FAILED")
    assert query(world) == {"error": "query_failed", "retryable": False}
    assert world.session(SESSION) ["query_count"] == 1 and world.session(SESSION)["scanned_bytes"] == 0


def test_a_query_that_does_not_finish_is_stopped_and_stays_charged_in_full(model, duck):
    world = World(model, duck, outcome="NEVER")
    started_at = world.clock.now
    assert query(world) == {"error": "timeout", "retryable": True}
    assert world.athena.stopped == ["00000000-0000-4000-8000-000000000001"]
    assert 20 <= world.clock.now - started_at < 25, "inside the 30-second function timeout"
    assert world.session(SESSION)["scanned_bytes"] == budget.RESERVE_BYTES


def test_an_aws_error_from_athena_is_unavailable_and_the_reservation_stays(world):
    world.athena.fail = "TooManyRequestsException"
    assert query(world) == {"error": "unavailable", "retryable": True}
    assert world.session(SESSION)["scanned_bytes"] == budget.RESERVE_BYTES


def test_a_settle_that_fails_does_not_lose_the_answer(world):
    original = world.dynamo.update_item

    def failing(**arguments):
        world.dynamo.fail = "InternalServerError"
        return original(**arguments)

    world.dynamo.update_item = failing
    assert "rows" in query(world)
    assert world.session(SESSION)["scanned_bytes"] == budget.RESERVE_BYTES, "charged with the reservation: too much, never too little"


# --- the edges --------------------------------------------------------------------------------------


@pytest.mark.parametrize("ctx", [context("run_sql"), context("query_metric", target="cases"), object()])
def test_a_tool_this_function_does_not_serve(world, ctx):
    assert handler.serve(dict(REQUEST), ctx, world.deps) == {"error": "unknown_tool", "retryable": False}


def test_a_bug_is_raised_not_answered(world):
    world.athena.start_query_execution = lambda **arguments: (_ for _ in ()).throw(KeyError("a bug"))
    with pytest.raises(KeyError):
        query(world)


def test_no_error_body_and_no_log_line_holds_an_exception_text_or_rows(model, duck, capsys):
    bodies = []
    for outcome in ("FAILED", "SCAN_LIMIT", "NEVER"):
        bodies.append(query(World(model, duck, outcome=outcome)))
    for fail in ("ssm", "dynamo", "athena"):
        world = World(model, duck)
        if fail == "ssm":
            world.ssm.fail = True
        else:
            getattr(world, fail).fail = "AccessDeniedException"
        bodies.append(query(world))
    ok = query(World(model, duck))
    logged = capsys.readouterr().out
    for body in bodies:
        assert is_error(body) and ACCOUNT not in json.dumps(body)
    assert ACCOUNT not in logged and "srv-2026" not in logged
    lines = [json.loads(line) for line in logged.splitlines()]
    assert len(lines) == len(bodies) + 1 and all("rows" not in line for line in lines)
    assert lines[-1]["outcome"] == "ok" and lines[-1]["query_id"] in ok["evidence_id"] and lines[-1]["bytes_scanned"] == 3_000_000


def test_the_error_codes_are_a_closed_set_with_the_compilers_inside():
    assert CODES <= set(RETRYABLE) and not any(RETRYABLE[code] for code in CODES)
    assert {code for code, retry in RETRYABLE.items() if retry} == {"release_unknown", "timeout", "unavailable"}
    assert RELEASE and budget.SESSION_MAX_QUERIES == 20 and budget.SESSION_MAX_BYTES == 500_000_000 and budget.RESERVE_BYTES == 100_000_000


def test_a_scan_over_the_limit_is_counted_in_full(model, duck):
    world = World(model, duck, scanned=budget.RESERVE_BYTES + 50_000_000, outcome="SCAN_LIMIT")
    query(world)
    assert world.session(SESSION)["scanned_bytes"] == budget.RESERVE_BYTES + 50_000_000
