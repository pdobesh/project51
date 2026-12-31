"""The scheduled freshness machine (infra/12-ingest/freshness.asl.json), checked without AWS.

Same rules as test_statemachine_graph.py, plus a dry run: a small interpreter walks the definition
with a fake Athena, the real SQL renderer and the real diagnose handler. A JSONPath to a missing
value raises there as it does in Step Functions, past every Catch.
"""

from __future__ import annotations

import json
import re

import pytest

from lambdas.diagnose.handler import handler as diagnose_handler
from ops.diagnose_rules import LABELS
from ops.render_check import load_limits
from ops.render_sql import render as render_sql
from test_statemachine_graph import ALLOWED_LAMBDA_RESULT_KEYS, ROOT, TERMINAL_TYPES, edges, reachable
from test_statemachine_graph import PLACEHOLDERS as INGEST_PLACEHOLDERS

TEMPLATE = ROOT / "infra" / "12-ingest" / "freshness.asl.json"
WINDOW = load_limits()["freshness_window_seconds"]
PLACEHOLDERS = {
    **{k: INGEST_PLACEHOLDERS[k] for k in ("validate_fn_arn", "diagnose_fn_arn", "workgroup", "output_location")},
    "freshness_window_seconds": str(WINDOW),
    "freshness_sources_json": json.dumps(["drill_results"]),
}
NOW = "2026-12-23T09:30:00.123Z"  # the form of $$.Execution.StartTime


@pytest.fixture(scope="module")
def asl() -> dict:
    text = TEMPLATE.read_text(encoding="utf-8")
    # Everything after "${" or "%{", comments included: Terraform parses it as an expression.
    assert set(re.findall(r"[$%]\{([^}]*)\}?", text)) == set(PLACEHOLDERS)
    return json.loads(re.sub(r"\$\{(\w+)\}", lambda m: PLACEHOLDERS[m.group(1)], text))


@pytest.fixture(scope="module")
def tasks(asl) -> dict:
    return {n: s for n, s in asl["States"].items() if s["Type"] == "Task"}


def queries(asl) -> dict:
    """The states that run one Athena query (test_athena_poll.py checks what is inside them)."""
    return {n: s for n, s in asl["States"].items() if s["Type"] == "Parallel"}


def statement_of(state: dict) -> dict:
    branch = state["Branches"][0]
    return branch["States"][branch["StartAt"]]["Parameters"]


# --- structure ----------------------------------------------------------------------------------

def test_every_next_exists_and_every_state_is_reachable(asl):
    states = asl["States"]
    assert all(target in states for s in states.values() for target in edges(s))
    assert reachable(states, asl["StartAt"]) == set(states)


def test_every_task_has_timeout_retry_result_selector_and_catch(tasks):
    for name, task in tasks.items():
        assert task["TimeoutSeconds"] > 0, name
        assert all(r["MaxAttempts"] >= 1 and r["IntervalSeconds"] >= 1 for r in task["Retry"]) and task["Retry"], name
        assert task["ResultSelector"], name
        assert [(c["ErrorEquals"], c["Next"]) for c in task["Catch"]] == [(["States.ALL"], "Failed")], name


def test_results_stay_small(tasks):
    for name, task in tasks.items():
        selector = task["ResultSelector"]
        if task["Resource"].endswith(":lambda:invoke"):
            assert {k.removesuffix(".$") for k in selector} <= ALLOWED_LAMBDA_RESULT_KEYS, name
            assert all(v.startswith("$.Payload.") for v in selector.values()), name
        elif task["Resource"].endswith(":athena:getQueryResults"):
            assert task["Parameters"]["MaxResults"] <= 2, name
            assert all(re.fullmatch(r"\$\.ResultSet\.Rows\[1\]\.Data\[\d\]\.VarCharValue", v) for v in selector.values()), name
        else:
            raise AssertionError(f"{name}: {task['Resource']}")


def test_a_query_that_fails_ends_in_failed_and_keeps_only_its_id(asl):
    for name, state in queries(asl).items():
        assert [(c["ErrorEquals"], c["Next"]) for c in state["Catch"]] == [(["States.ALL"], "Failed")], name
        assert set(state["ResultSelector"]) == {"query_id.$"}, name


def test_the_write_retries_more_than_the_read(asl):
    attempts = {n: s["Retry"][0] for n, s in queries(asl).items()}
    assert set(attempts) == {"Lookup", "WriteFinding"}
    assert attempts["Lookup"]["MaxAttempts"] >= 2
    assert attempts["WriteFinding"]["MaxAttempts"] >= 3 and attempts["WriteFinding"]["BackoffRate"] >= 2.0


def test_the_definition_holds_no_sql(asl):
    text = json.dumps({n: {k: v for k, v in s.items() if k != "Comment"} for n, s in asl["States"].items()})
    assert not re.search(r"\b(SELECT|INSERT|FROM|WHERE)\b", text, re.I)
    assert all(statement_of(s)["QueryString.$"] == "$.q.sql" for s in queries(asl).values())


# --- the gate and the outcomes --------------------------------------------------------------------

def test_only_an_explicit_zero_is_fresh(asl):
    states = asl["States"]
    gate = states["IsFresh"]
    assert gate["Choices"] == [{"Variable": "$.lookup.stale_count", "StringEquals": "0", "Next": "Fresh"}]
    assert [n for n, s in states.items() if "Fresh" in edges(s)] == ["IsFresh"]
    assert "Fresh" not in reachable(states, gate["Default"])


def test_the_finding_is_written_before_the_diagnosis_and_the_execution_succeeds(asl):
    states = asl["States"]
    chain = ["StaleResult", "RenderFinding", "WriteFinding", "Diagnose", "FindingRecorded"]
    assert all(states[a]["Next"] == b for a, b in zip(chain, chain[1:]))
    terminal = {n: s["Type"] for n, s in states.items() if s["Type"] in TERMINAL_TYPES}
    assert terminal == {"Fresh": "Succeed", "FindingRecorded": "Succeed", "Failed": "Fail"}
    assert all(s.get("Next") != "Failed" and s.get("Default") != "Failed" for s in states.values()), "Failed is for errors only"


def test_nothing_before_the_diagnoser_names_the_fault(asl):
    states = asl["States"]
    after = reachable(states, states["Diagnose"]["Next"])
    for name, state in states.items():
        if name in after:
            continue
        inputs = {k: v for k, v in state.items() if k != "Comment" and not (name == "Diagnose" and k in ("ResultSelector", "ResultPath"))}
        text = name + json.dumps(inputs)
        assert not re.search("|".join([*LABELS, "outage", r"\bfault", "label", r"\$\.diagnosis"]), text, re.I), name


# --- the window ------------------------------------------------------------------------------------

def test_the_window_fits_the_session():
    """The reasons in limits.yaml, as numbers: two slow runs fit in, and the finding is in time."""
    schedule, queries, drill_run, detection_limit = 300, 60, 180, 900
    assert isinstance(WINDOW, int) and WINDOW % 60 == 0
    assert WINDOW > 2 * drill_run
    assert WINDOW + schedule + queries <= detection_limit


# --- dry run ----------------------------------------------------------------------------------------

class PathMissing(Exception):
    """States.Runtime: no Catch sees it, so the walk below does not catch it either."""


def read_path(path: str, data, context: dict):
    if path.startswith("$$."):
        path, data = path[1:], context
    for key, index in re.findall(r"\.(\w+)|\[(\d+)\]", path):
        try:
            data = data[key] if key else data[int(index)]
        except (KeyError, IndexError, TypeError):
            raise PathMissing(path) from None
    return data


def fill(template, data, context):
    if isinstance(template, dict):
        return {k.removesuffix(".$"): read_path(v, data, context) if k.endswith(".$") else fill(v, data, context)
                for k, v in template.items()}
    return template


class Run:
    """One execution. ``row`` is the answer of the lookup query; None is a NULL (no VarCharValue)."""

    def __init__(self, asl: dict, row: list, start_input=None, fail: str | None = None):
        self.row, self.fail = row, fail
        self.visited: list[str] = []
        self.before_diagnose = None
        self.queries: list[str] = []
        self.diagnose_payload = None
        context = {"Execution": {"StartTime": NOW}}
        data, name = {} if start_input is None else start_input, asl["StartAt"]
        while True:
            self.visited.append(name)
            state = asl["States"][name]
            if state["Type"] in TERMINAL_TYPES:
                self.status, self.output = state["Type"], data
                return
            if state["Type"] == "Choice":
                hit = [c for c in state["Choices"] if read_path(c["Variable"], data, context) == c["StringEquals"]]
                name = hit[0]["Next"] if hit else state["Default"]
                continue
            if name == "Diagnose":
                self.before_diagnose = json.dumps(data)
            query = state["Type"] == "Parallel"
            arguments = fill(statement_of(state) if query else state["Parameters"], data, context)
            if state["Type"] == "Pass":
                data = arguments
            else:
                try:
                    if name == self.fail:
                        raise RuntimeError("task failed")
                    result = self.call("query" if query else state["Resource"], arguments)
                except PathMissing:
                    raise
                except Exception as exc:  # what States.ALL catches
                    data = {**data, "error": {"Error": type(exc).__name__, "Cause": str(exc)}}
                    name = state["Catch"][0]["Next"]
                    continue
                data = {**data, state["ResultPath"][2:]: fill(state["ResultSelector"], result, context)}
            name = state["Next"]

    def call(self, resource: str, arguments: dict) -> dict:
        arguments = json.loads(json.dumps(arguments))
        if resource == "query":  # what the branch of a query state returns: a list of one
            self.queries.append(arguments["QueryString"])
            return [{"QueryExecution": {"QueryExecutionId": f"q{len(self.queries)}"}}]
        if resource.endswith("getQueryResults"):
            assert arguments["QueryExecutionId"] == "q1", "both reads are of the lookup"
            cells = [{} if v is None else {"VarCharValue": v} for v in self.row]
            return {"ResultSet": {"Rows": [{"Data": [{"VarCharValue": "header"}] * 4}, {"Data": cells}]}}
        payload = arguments["Payload"]
        if arguments["FunctionName"].endswith("rl-data-fn-diagnose"):
            self.diagnose_payload = payload
            return {"Payload": diagnose_handler(payload)}
        assert payload["action"] == "render"
        return {"Payload": {"sql": render_sql(payload["kind"], payload)}}


STALE = ["1", "drill_results", "2026-12-23T09:00:00Z", "1800"]


def test_a_fresh_source_ends_without_a_write(asl):
    run = Run(asl, ["0", "", "", ""])
    assert run.status == "Succeed" and run.visited[-1] == "Fresh"
    assert len(run.queries) == 1 and "StaleResult" not in run.visited


def test_a_fresh_answer_never_depends_on_the_empty_columns(asl):
    """Even NULLs there, which have no VarCharValue, cannot kill the execution."""
    assert Run(asl, ["0", None, None, None]).visited[-1] == "Fresh"


def test_a_stale_source_is_recorded_then_labelled_and_the_execution_succeeds(asl):
    run = Run(asl, STALE)
    assert run.status == "Succeed" and run.visited[-1] == "FindingRecorded"
    assert run.output["diagnosis"] == {"label": "upstream_outage", "table": "rl_ops.ops_batches",
                                       "column": "landed_at", "rule": "freshness_window_exceeded"}
    assert run.diagnose_payload == {"freshness": {"source": "drill_results", "last_landed_at": "2026-12-23T09:00:00Z",
                                                  "age_seconds": "1800", "window_seconds": WINDOW}}
    assert len(run.queries) == 2 and run.queries[1].startswith("INSERT INTO rl_ops.ops_dq_results")
    assert not any(label in run.before_diagnose for label in LABELS), "the state data names no class before the diagnoser"
    assert not any(label in sql for sql in run.queries for label in LABELS)


def test_the_start_of_the_execution_decides_what_is_stale_and_the_write_time_is_recorded(asl):
    lookup, finding = Run(asl, STALE).queries
    assert "TIMESTAMP '2026-12-23 09:30:00.123000'" in lookup
    assert "'2026-12-23' AS dt" in finding and "09:30:00" not in finding and "current_timestamp" in finding


@pytest.mark.parametrize("now", ["2026-12-23T09:30:00Z", "2026-12-23T09:30:00.1Z", "2026-12-23T09:30:00.123456Z"])
def test_the_renderer_takes_a_start_time_with_or_without_a_fraction(now):
    render_sql("freshness_lookup", {"now": now, "window_seconds": WINDOW, "sources": ["drill_results"]})


def test_the_schedule_input_never_reaches_the_state(asl):
    run = Run(asl, STALE, start_input={"label": "upstream_outage", "now": "1970-01-01T00:00:00Z"})
    assert "label" not in json.loads(run.before_diagnose) and json.loads(run.before_diagnose)["now"] == NOW


@pytest.mark.parametrize("count", ["", "00", "none", "-1"])
def test_an_odd_count_without_a_source_fails_instead_of_passing_as_fresh(asl, count):
    run = Run(asl, [count, "", "", ""])
    assert run.status == "Fail" and len(run.queries) == 1, "no finding is written for a source without a name"


def test_an_error_anywhere_fails_the_execution(asl, tasks):
    for name in [*tasks, *queries(asl)]:
        run = Run(asl, STALE, fail=name)
        assert run.status == "Fail" and run.visited[-2:] == [name, "Failed"]
