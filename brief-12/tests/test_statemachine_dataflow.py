"""No state may read a field that some path into it leaves unset.

A JSONPath to a missing field fails the state. AWS documents that a Catch on States.ALL does not
catch States.Runtime, but not which error a missing path in Parameters raises, so assume the worst:
the execution dies on the spot, without a quarantine copy, without an ops_batches row, and inside
the locked section without releasing the lock. The graph test checks edges only, so it cannot see
this. Here every field is followed along every path, two levels deep ($.summary.blocks).

What this cannot see: a column that is NULL in an Athena result (the SQL templates guarantee
non-NULL columns) and a key missing in a Lambda's answer (the handler tests cover that).
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path

import pytest

INFRA = Path(__file__).resolve().parents[1] / "infra" / "12-ingest"
MAIN = INFRA / "statemachine.asl.json"

# Fields of the execution input a machine may rely on. The ingest machine gets an EventBridge event;
# the unpublish machine gets the two inputs of its job, any other one is started by a schedule and
# may rely on nothing.
ENTRY = {"statemachine.asl.json": {"detail": None, "time": None},
         "unpublish.asl.json": {"batch_id": None, "reason": None}}

PATH = re.compile(r"(?<!\$)\$\.([A-Za-z_]\w*)(?:\.([A-Za-z_]\w*))?")
# Keys whose value is not evaluated against the state input.
NOT_INPUT = {"ResultSelector", "ResultPath", "Comment", "Catch", "Retry", "ItemProcessor", "Iterator", "Branches", "Next", "Default"}

# A state is {field: set of known subfields, or None when the content is opaque}.
Fields = dict


def load(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    text = re.sub(r"(:\s*)\$\{\w+\}", r"\1[]", text)  # a bare placeholder is a JSON value
    return json.loads(re.sub(r"\$\{\w+\}", "x", text))


def reads(state: dict) -> set[tuple[str, str | None]]:
    found = set()

    def walk(value, key=""):
        if isinstance(value, dict):
            for k, v in value.items():
                if k not in NOT_INPUT:
                    walk(v, k)
        elif isinstance(value, list):
            for v in value:
                walk(v, key)
        elif isinstance(value, str) and (key.endswith(".$") or key in ("Variable", "ItemsPath", "InputPath")):
            found.update((m.group(1), m.group(2)) for m in PATH.finditer(value))

    walk(state)
    return found


def shape(template) -> set[str] | None:
    """Known keys of an object template ("k" and "k.$" both give k)."""
    if isinstance(template, dict):
        return {k[:-2] if k.endswith(".$") else k for k in template}
    return None


def output(state: dict, incoming: Fields) -> Fields:
    """The state data after a successful run of `state`."""
    if state["Type"] not in ("Task", "Pass", "Map", "Parallel"):
        return incoming
    template = state.get("ResultSelector")
    if template is None and state["Type"] == "Pass":
        template = state.get("Parameters", state.get("Result"))
        if template is None:
            return incoming
    path = state.get("ResultPath", "$")
    if path is None:
        return incoming
    if path == "$":
        if not isinstance(template, dict):
            return {}
        return {(k[:-2] if k.endswith(".$") else k): (None if k.endswith(".$") else shape(v)) for k, v in template.items()}
    return {**incoming, path[2:]: shape(template)}


def merge(a: Fields, b: Fields) -> Fields:
    """What is certain on both paths."""
    out = {}
    for field in a.keys() & b.keys():
        known = [s for s in (a[field], b[field]) if s is not None]
        out[field] = None if not known else set.intersection(*known)
    return out


def missing_reads(graph: dict, entry: Fields) -> dict[str, set[str]]:
    """state name -> the paths it reads that some route into it leaves unset."""
    states, start = graph["States"], graph["StartAt"]
    incoming = {start: entry}
    work = [start]
    while work:
        name = work.pop()
        state, here = states[name], incoming[name]
        nexts = []
        if "Next" in state:
            nexts.append((state["Next"], output(state, here)))
        nexts += [(c["Next"], here) for c in state.get("Choices", [])]
        if "Default" in state:
            nexts.append((state["Default"], here))
        for catch in state.get("Catch", []):
            path = catch.get("ResultPath", "$")
            error = {"Error", "Cause"}
            nexts.append((catch["Next"], {k: None for k in error} if path == "$" else {**here, path[2:]: error}))
        for target, data in nexts:
            new = merge(incoming[target], data) if target in incoming else data
            if target not in incoming or new != incoming[target]:
                incoming[target] = new
                work.append(target)

    problems: dict[str, set[str]] = {}
    for name, here in incoming.items():
        state = states[name]
        for field, sub in reads(state):
            if field not in here:
                problems.setdefault(name, set()).add(f"$.{field}")
            elif sub and here[field] is not None and sub not in here[field]:
                problems.setdefault(name, set()).add(f"$.{field}.{sub}")
        inner = [(b, here) for b in state.get("Branches", [])]
        if state["Type"] == "Map":
            selector = state.get("ItemSelector")
            inner.append((state["ItemProcessor"], {k: None for k in shape(selector) or ()}))
        for graph_, data in inner:
            for k, v in missing_reads(graph_, data).items():
                problems[f"{name}/{k}"] = v
    return problems


@pytest.mark.parametrize("path", sorted(INFRA.glob("*.asl.json")), ids=lambda p: p.name)
def test_every_read_field_is_set_on_every_path(path):
    assert missing_reads(load(path), ENTRY.get(path.name, {})) == {}


def test_the_analysis_finds_the_defect_it_was_written_for():
    """Without the defaults of Init, a failed validation and most error paths read unset fields."""
    asl = copy.deepcopy(load(MAIN))
    del asl["States"]["Init"]
    asl["StartAt"] = "Register"
    assert missing_reads(asl, ENTRY[MAIN.name]) == {
        "RenderQuarantineRow": {"$.summary"},
        "Diagnose": {"$.summary"},
        "CountLockAttempt": {"$.lock_attempts"},
        "RenderError": {"$.error", "$.error_reason", "$.lock", "$.lock_release"},
    }


def test_the_analysis_sees_subfields_and_nested_graphs():
    asl = copy.deepcopy(load(MAIN))
    asl["States"]["StageValidate"]["Next"] = "HasNoBlock"  # summary is still {} here
    branch = asl["States"]["LockedSection"]["Branches"][0]["States"]
    branch["Merge"]["Next"] = "PublishDone"                # skips the counts and the snapshot
    found = missing_reads(asl, ENTRY[MAIN.name])
    assert found["HasNoBlock"] == {"$.summary.blocks"}
    assert found["LockedSection/PublishDone"] == {"$.after", "$.snapshots"}


def test_a_merged_batch_is_recorded_even_when_the_release_fails():
    """After the merge the data is public: a failed lock release must not hide that from ops_batches."""
    release = load(MAIN)["States"]["ReleaseLock"]
    assert release["Next"] == "RenderPublished"
    catches = {e: c["Next"] for c in release["Catch"] for e in c["ErrorEquals"]}
    assert catches["States.ALL"] == "RenderPublished"


@pytest.mark.parametrize("file, outside", [
    ("statemachine.asl.json", {"sql"}),        # ResultSelector of RenderPublish
    ("unpublish.asl.json", {"sql", "found"}),  # ResultSelectors of RenderUnpublish and LookupResult
])
def test_under_the_lock_nothing_optional_is_read(file, outside):
    """A path that is missing there ends the execution with the lock held (PLAN.md D6). The next batch
    clears such a lock, but the batch itself is left without a final status."""
    asl = load(INFRA / file)
    branch, = asl["States"]["LockedSection"]["Branches"]
    inside = {s["ResultPath"][2:] for s in branch["States"].values() if s.get("ResultPath")}
    # A query state is a Parallel: what it needs from the data is what the first state inside it reads.
    readers = [s["Branches"][0]["States"][s["Branches"][0]["StartAt"]] if s["Type"] == "Parallel" else s
               for s in branch["States"].values()]
    roots = {field for state in readers for field, _ in reads(state)}
    assert roots - inside == outside
    always = {s["ResultPath"][2:] for s in asl["States"].values() if s["Type"] in ("Task", "Parallel") and "ResultSelector" in s and s.get("ResultPath")}
    assert outside <= always


@pytest.mark.parametrize("path", sorted(INFRA.glob("*.asl.json")), ids=lambda p: p.name)
def test_templatefile_can_parse_the_file(path):
    """Terraform reads every "${" and "%{" as a template, in comments too; only plain names are allowed."""
    rest = re.sub(r"\$\{\w+\}", "", path.read_text(encoding="utf-8"))
    assert "${" not in rest and "%{" not in rest


def test_an_event_delivered_twice_writes_nothing():
    """Its row would be the latest one of the batch and hide `published` in v_batch_status."""
    states = load(MAIN)["States"]
    first = states["IsNewObject"]["Choices"][0]
    assert first == {"Not": {"Variable": "$.lookup.own", "StringEquals": "0"}, "Next": "AlreadyRegistered"}
    assert states["AlreadyRegistered"]["Type"] == "Succeed"
