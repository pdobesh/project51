"""The state machine definition checked as a graph, without AWS.

What is proven here (the brief, "Tests without AWS"):

* every path that holds the lock releases it: from the locked section no terminal state is
  reachable without passing ``ReleaseLock`` or ``ReleaseLockOnError``;
* no path from a failed block check, or from a failed validation, reaches the merge;
* the three gates are fail-closed: their ``Default`` branch is the stop side, only an explicit
  value continues;
* the fault class is named only after the diagnoser ran: the states before ``Diagnose`` never
  read ``$.diagnosis``;
* every Task has a timeout, a retry rule and a ``ResultSelector`` (so raw results, which could
  carry rows, never enter the state);
* every ``Next`` points at a state that exists; the placeholders are exactly the documented set.

The file read is the Terraform template itself (``infra/12-ingest/statemachine.asl.json``), with
``${...}`` filled in by a regex, so the graph tested is the graph deployed.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from ops.render_sql import SETS

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "infra" / "12-ingest" / "statemachine.asl.json"

PLACEHOLDERS = {
    "validate_fn_arn": "arn:aws:lambda:eu-north-1:111122223333:function:rl-data-fn-validate",
    "diagnose_fn_arn": "arn:aws:lambda:eu-north-1:111122223333:function:rl-data-fn-diagnose",
    "workgroup": "rl-data-ingest",
    "output_location": "s3://rl-data-athena-results/ingest/",
    "locks_table": "rl-data-locks",
    "stg_db": "rl_stg",
    "stg_table": "stg_events",
    "raw_bucket": "rl-data-raw",
}

RELEASE_STATES = {"ReleaseLock", "ReleaseLockOnError"}
TERMINAL_TYPES = {"Succeed", "Fail"}

# The only keys a Lambda result may contribute to the state. Everything else stays in the Lambda.
ALLOWED_LAMBDA_RESULT_KEYS = {"batch", "sql", "ok", "failures", "failure_count", "label", "table", "column", "rule",
                              "checks", *(statement for names in SETS.values() for statement in names)}


def render(text: str) -> str:
    names = set(re.findall(r"\$\{(\w+)\}", text))
    assert names == set(PLACEHOLDERS), f"placeholders differ from the documented set: {sorted(names ^ set(PLACEHOLDERS))}"
    return re.sub(r"\$\{(\w+)\}", lambda m: PLACEHOLDERS[m.group(1)], text)


@pytest.fixture(scope="module")
def asl() -> dict:
    return json.loads(render(TEMPLATE.read_text(encoding="utf-8")))


def iter_scopes(states: dict, scope: str = ""):
    """Yield (scope_name, states_dict) for the top level and every nested graph."""
    yield scope, states
    for name, state in states.items():
        if state["Type"] == "Map":
            inner = state.get("ItemProcessor") or state.get("Iterator")
            yield from iter_scopes(inner["States"], f"{scope}/{name}")
        if state["Type"] == "Parallel":
            for i, branch in enumerate(state["Branches"]):
                yield from iter_scopes(branch["States"], f"{scope}/{name}[{i}]")


def all_tasks(asl: dict):
    for scope, states in iter_scopes(asl["States"]):
        for name, state in states.items():
            if state["Type"] == "Task":
                yield f"{scope}/{name}", state


def edges(state: dict) -> list[str]:
    out = []
    if "Next" in state:
        out.append(state["Next"])
    if "Default" in state:
        out.append(state["Default"])
    for choice in state.get("Choices", []):
        out.append(choice["Next"])
    for catch in state.get("Catch", []):
        out.append(catch["Next"])
    return out


def reachable(states: dict, start: str) -> set[str]:
    seen, stack = set(), [start]
    while stack:
        cur = stack.pop()
        if cur in seen:
            continue
        seen.add(cur)
        stack.extend(edges(states[cur]))
    return seen


# --- structure -------------------------------------------------------------------------------

def test_every_next_exists(asl):
    for scope, states in iter_scopes(asl["States"]):
        for name, state in states.items():
            for target in edges(state):
                assert target in states, f"{scope}/{name} -> {target} does not exist in its scope"
    assert asl["StartAt"] in asl["States"]


def test_every_task_has_timeout_retry_and_result_selector(asl):
    for path, task in all_tasks(asl):
        assert task.get("TimeoutSeconds", 0) > 0, f"{path}: no TimeoutSeconds"
        assert task.get("Retry"), f"{path}: no Retry"
        for rule in task["Retry"]:
            assert rule.get("MaxAttempts", 0) >= 1 and rule.get("IntervalSeconds", 0) >= 1, f"{path}: empty Retry"
        assert "ResultSelector" in task, f"{path}: no ResultSelector (raw results would enter the state)"


def test_lambda_results_carry_only_named_scalars(asl):
    for path, task in all_tasks(asl):
        if not task["Resource"].endswith(":lambda:invoke"):
            continue
        selector = task["ResultSelector"]
        keys = {k.rstrip("$").rstrip(".") for k in selector}
        assert keys <= ALLOWED_LAMBDA_RESULT_KEYS, f"{path}: unexpected result keys {keys - ALLOWED_LAMBDA_RESULT_KEYS}"
        for key, value in selector.items():
            assert key.endswith(".$") and value.startswith("$.Payload."), f"{path}: {key} must select from $.Payload"


def test_athena_writes_retry_more_than_reads(asl):
    """Writes (INSERT, MERGE) retry three times: commit conflicts. Reads twice."""
    writers = {"WriteDuplicateObject", "WriteReceived", "WriteValidated", "WriteAudited", "WritePublished",
               "WriteQuarantineRow", "WriteQuarantined", "WriteError", "RunCheck", "Merge"}
    queries = [(f"{scope}/{name}", state) for scope, states in iter_scopes(asl["States"]) for name, state in states.items()
               if state["Type"] == "Parallel" and state["Branches"][0]["StartAt"] == f"{name}Start"]
    assert len(queries) == 15
    for path, task in queries:
        name = path.rsplit("/", 1)[-1]
        attempts = max(r["MaxAttempts"] for r in task["Retry"] if "States.TaskFailed" in r["ErrorEquals"])
        if name in writers:
            assert attempts >= 3, f"{path}: a write retries at least 3 times"
            assert all(r.get("BackoffRate", 1) >= 2.0 for r in task["Retry"] if "States.TaskFailed" in r["ErrorEquals"]), f"{path}: backoff"
        else:
            assert attempts >= 2, f"{path}: a read retries at least twice"


# --- the lock --------------------------------------------------------------------------------

def test_lock_is_taken_only_before_the_locked_section(asl):
    states = asl["States"]
    assert states["AcquireLock"]["Next"] == "LockedSection"
    incoming = [n for n, s in states.items() if "LockedSection" in edges(s)]
    assert incoming == ["AcquireLock"], f"LockedSection must be entered only from AcquireLock, got {incoming}"
    assert states["LockedSection"]["Type"] == "Parallel"
    assert len(states["LockedSection"]["Branches"]) == 1


def test_every_path_from_the_locked_section_releases_the_lock(asl):
    """DFS from LockedSection over Next and Catch edges; a terminal without a release fails."""
    states = asl["States"]
    bad: list[list[str]] = []

    def walk(cur: str, path: list[str], released: bool):
        path = path + [cur]
        released = released or cur in RELEASE_STATES
        state = states[cur]
        if state["Type"] in TERMINAL_TYPES or state.get("End"):
            if not released:
                bad.append(path)
            return
        for nxt in edges(state):
            if nxt in path:  # a cycle cannot help: it never releases on its own
                continue
            walk(nxt, path, released)

    walk("LockedSection", [], False)
    assert not bad, "paths that end without releasing the lock:\n" + "\n".join(" -> ".join(p) for p in bad)


def test_the_locked_section_catches_everything_and_releases(asl):
    section = asl["States"]["LockedSection"]
    catches = section["Catch"]
    assert any("States.ALL" in c["ErrorEquals"] and c["Next"] == "ReleaseLockOnError" for c in catches)
    assert section["Next"] == "ReleaseLock"
    for release in RELEASE_STATES:
        task = asl["States"][release]
        assert task["Resource"].endswith(":dynamodb:deleteItem")
        assert task["Parameters"]["ConditionExpression"] == "holder = :me", f"{release}: deletes only our own lock"


def test_lock_acquire_waits_then_fails_without_quarantine(asl):
    states = asl["States"]
    task = states["AcquireLock"]
    assert task["Resource"].endswith(":dynamodb:putItem")
    assert "attribute_not_exists(pk)" in task["Parameters"]["ConditionExpression"]
    held = [c for c in task["Catch"] if "DynamoDB.ConditionalCheckFailedException" in c["ErrorEquals"]][0]
    assert held["Next"] == "CountLockAttempt" and states["CountLockAttempt"]["Next"] == "MayTryAgain"
    again, = states["MayTryAgain"]["Choices"]
    assert states["WaitForLock"]["Seconds"] * again["NumericLessThanEquals"] >= 600, "a held lock is waited for at least 10 minutes"
    assert states["MayTryAgain"]["Default"] == "LockTimeout"
    uncounted = {name: state for name, state in states.items() if name != "CountLockAttempt"} | {"CountLockAttempt": {"Type": "Succeed"}}
    for start in edges(states["AcquireLock"]):
        assert "AcquireLock" not in reachable(uncounted, start), "a way back that is not counted could go on for ever"
    reach = reachable(asl["States"], "LockTimeout")
    assert "RenderQuarantineRow" not in reach and "CopyToQuarantine" not in reach, "a lock timeout is an error, not a quarantine"


def test_only_an_ended_holder_loses_its_lock(asl):
    states = asl["States"]
    rules = states["HasHolderEnded"]["Choices"]
    assert {(r["StringEquals"], r["Next"]) for r in rules} == {(s, "ClearDeadLock") for s in ("FAILED", "TIMED_OUT", "ABORTED", "SUCCEEDED")}
    assert states["HasHolderEnded"]["Default"] == "WaitForLock"
    assert {n for n, s in states.items() if "ClearDeadLock" in edges(s)} == {"HasHolderEnded"}
    # The clock counts only when the holder's status could not be read.
    assert {n for n, s in states.items() if "ClearExpiredLock" in edges(s)} == {"DescribeHolder"}
    assert states["DescribeHolder"]["Next"] == "HasHolderEnded" and states["DescribeHolder"]["Catch"][0]["Next"] == "ClearExpiredLock"
    for name in ("ClearDeadLock", "ClearExpiredLock"):
        assert states[name]["Parameters"]["ConditionExpression"].startswith("holder_arn = :dead"), f"{name}: exactly the lock that was read"


# --- fail-closed gates ----------------------------------------------------------------------

def publish_side(states: dict) -> set[str]:
    return {"AcquireLock", "LockedSection"}


@pytest.mark.parametrize("gate, continue_target", [
    ("IsNewObject", "WriteReceived"),
    ("IsValid", "WriteValidated"),
    ("AllChecksRan", "RunSummary"),
    ("HasNoBlock", "RenderPublish"),
])
def test_gates_continue_only_on_an_explicit_value(asl, gate, continue_target):
    states = asl["States"]
    choice = states[gate]
    assert choice["Type"] == "Choice"
    continues = [c for c in choice["Choices"] if c["Next"] == continue_target]
    assert len(continues) == 1, f"{gate}: one explicit condition continues"
    assert {"StringEquals", "BooleanEquals", "IsPresent"} & set(continues[0]), f"{gate}: it continues on one exact value"
    for other in [choice["Default"]] + [c["Next"] for c in choice["Choices"] if c is not continues[0]]:
        assert not (reachable(states, other) & publish_side(states)), f"{gate}: {other} must never reach the publish side"


def test_no_path_from_a_failed_block_check_or_validation_to_the_merge(asl):
    states = asl["States"]
    for start in ("StageAudit", "StageValidate"):
        reach = reachable(states, start)
        assert "AcquireLock" not in reach and "LockedSection" not in reach, f"{start} reaches the publish side"
        assert "RenderQuarantineRow" in reach and "Quarantined" in reach, f"{start} must lead to quarantine"
    # And the merge is reachable only through HasNoBlock's explicit branch.
    predecessors = {n for n, s in states.items() if "AcquireLock" in edges(s)}
    assert predecessors == {"WriteAudited", "WaitForLock", "ClearDeadLock", "ClearExpiredLock"}
    for name in predecessors - {"WriteAudited"}:
        assert {n for n in states if name in reachable(states, n)} & set(edges(states["HasNoBlock"])) == {"RenderPublish"}, name
    chain = ["HasNoBlock", "RenderPublish", "WriteAudited", "AcquireLock"]
    for a, b in zip(chain, chain[1:]):
        assert b in edges(states[a]), f"{a} -> {b}"


def test_duplicate_object_ends_before_validation(asl):
    states = asl["States"]
    reach = reachable(states, "WriteDuplicateObject")
    assert "Validate" not in reach and "CopyToQuarantine" not in reach and "AcquireLock" not in reach
    assert states["DuplicateObject"]["Type"] == "Succeed"


# --- quarantine: the fault class is named only after the diagnoser --------------------------

def test_quarantine_order_copy_write_diagnose_then_status(asl):
    states = asl["States"]
    chain = ["RenderQuarantineRow", "CopyToQuarantine", "WriteQuarantineRow", "Diagnose", "RenderQuarantined", "WriteQuarantined", "Quarantined"]
    for a, b in zip(chain, chain[1:]):
        assert states[a].get("Next") == b, f"{a} -> {b}"
    assert states["CopyToQuarantine"]["Resource"].endswith(":aws-sdk:s3:copyObject")
    assert states["Quarantined"]["Type"] == "Succeed", "quarantine is a handled outcome"


def test_nothing_before_diagnose_reads_the_diagnosis(asl):
    states = asl["States"]
    after = reachable(states, states["Diagnose"]["Next"])
    for name, state in states.items():
        if name == "Diagnose" or name in after:
            continue
        text = json.dumps({k: v for k, v in state.items() if k != "Comment"})
        assert "$.diagnosis" not in text and '"label' not in text, f"{name} reads a label before the diagnoser ran"


def test_terminal_states_are_the_documented_ones(asl):
    states = asl["States"]
    succeed = {n for n, s in states.items() if s["Type"] == "Succeed"}
    fail = {n for n, s in states.items() if s["Type"] == "Fail"}
    assert succeed == {"AlreadyRegistered", "DuplicateObject", "Published", "Quarantined"}
    assert fail == {"Failed", "RegisterFailed"}


def test_rows_never_enter_the_state(asl):
    """Results of the audit are written by the query itself, not read back."""
    audit = asl["States"]["Audit"]
    assert audit["Type"] == "Map" and audit["MaxConcurrency"] == 3
    inner = (audit.get("ItemProcessor") or audit.get("Iterator"))["States"]
    assert set(inner) == {"RunCheck"}
    for path, task in all_tasks(asl):
        if task["Resource"].endswith(":athena:getQueryResults"):
            assert task["Parameters"].get("MaxResults", 999) <= 2, f"{path}: reads one result row"


def test_the_map_item_is_read_only_in_the_item_selector():
    """Step Functions gives $$.Map.Item to the ItemSelector alone; a state inside the processor fails on it, and
    no Catch takes that error. The fake of tests/asl_run.py resolves the path, so only this test sees it."""
    files = sorted((Path(__file__).resolve().parents[1] / "infra" / "12-ingest").glob("*.asl.json"))
    assert files
    for path in files:
        for block in re.split(r'"ItemProcessor"', path.read_text(encoding="utf-8"))[1:]:
            assert "$$.Map." not in block.split('"ResultPath": "$.audit_runs"')[0], path.name
