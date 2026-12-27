"""Hashes, reading from Git, the rules that stop a collector, and that no model text leaves it.

The source repositories are not needed: small ones are made here. With RL_SOURCE_CLONES=<folder with the
clones> the last test also collects from the real pins and compares every byte with fixtures/raw/.
"""

from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import os
import subprocess
from pathlib import Path

import pytest

from collectors import agent_runs, common, drills, evals
from collectors.collect import collect_source
from collectors.common import CollectError, GitRepo, batches, canonical_json, load_sources
from collectors.synthetic import make_evals

SECRET = make_evals.MODEL_TEXT
RUN = "2026-12-16-oom-kill-1"
B03_COMMIT = "e38527147aa252bf2e23ff77c53b0c9bd0ff3d39"  # of the worked example, also after the pin moves
# The real file of the worked example, data-interfaces-v1.md section 3.4, with text where the collector drops it.
OOM_KILL = {
    "schema": 1, "run": RUN, "drill": "oom-kill", "t_inject": "2026-12-16T20:22:27.453Z",
    "killed_at": "2026-12-16T20:22:26Z", "t_mitigated": "2026-12-16T20:24:08.923Z", "mitigated_by": "cleaned",
    "alerts": {"AppPodRestarting": {
        "pending": "2026-12-16T20:22:51.347Z", "firing": "2026-12-16T20:23:51.347Z",
        "resolved": "2026-12-16T20:25:20.000Z", "resolved_from": "history",
        "seconds": {"inject_to_firing": 83.9, "firing_to_mitigated": 17.6, "mitigated_to_resolved": 71.1},
        "checked": {"to_firing": 85.3, "to_resolved": 174.0}}},
    "expected": {"detection_seconds": {"expected": 105, "max": 180}, "resolve_seconds": {"expected": 210, "max": 300},
                 "detect_from": "killed", "resolve_from": "killed"},
    "within_max": {"detection": True, "resolve": True}, "detected": True, "resolved_in_time": True,
    "health_after_cleanup": True, "leftovers_after_cleanup": SECRET, "evidence": f"results/evidence/{RUN}/",
}
PATH = f"results/{RUN}.json"


class FakeRepo:
    """The two methods the collectors use, over a dict."""

    def __init__(self, files: dict):
        self.files = files

    def paths(self, prefix):
        return sorted(p for p in self.files if p.startswith(prefix))

    def read_json(self, paths):
        return {p: copy.deepcopy(self.files[p]) for p in paths}


def source(name: str, **changes) -> dict:
    return {**load_sources()[name], **changes}


def collect_b03(files: dict, **changes) -> list[dict]:
    src = source("drills_b03", commit=B03_COMMIT, **changes)
    objects = batches(drills.collect(src, FakeRepo(files)), src["revision"])
    return [json.loads(line) for data in objects.values() for line in data.splitlines()]


# Hashes

def test_worked_example():
    src = source("drills_b03", commit=B03_COMMIT)
    (path, data), = batches(drills.collect(src, FakeRepo({PATH: OOM_KILL})), 1).items()
    event = json.loads(data)
    assert event["event_id"] == "49d4e9fc2753172ea04a378f077fed65729d7d8517f3d4780af278da2c375869"
    assert event["batch_id"] == "6fb7179c7d808ccb"
    assert event["content_sha256"] == "7b03f6290577a962679ce080942bd9f6fe4294f3a156b7e7e49cfa8387af4e04"
    assert len(data) == 1538
    assert hashlib.sha256(data).hexdigest() == "2486328c267efdc32fa6a44743326fe2eca47bf2000f5e6aeef54786feef2f78"
    assert path == "source=drills_b03/dt=2026-12-16/batch=6fb7179c7d808ccb/events.ndjson"


def test_same_functions_as_brief_12():
    path = common.ROOT.parent / "brief-12" / "ops" / "events.py"
    spec = importlib.util.spec_from_file_location("brief_12_events", path)
    theirs = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(theirs)
    event = collect_b03({PATH: OOM_KILL})[0]
    assert theirs.HASH_EXCLUDED_FIELDS == common.HASH_EXCLUDED_FIELDS
    assert theirs.content_sha256(event) == common.content_sha256(event) == event["content_sha256"]
    assert theirs.canonical_json({"b": "\u010d", "a": 1.0}) == canonical_json({"b": "\u010d", "a": 1.0})


def test_revision_changes_only_the_batch():
    old, new = collect_b03({PATH: OOM_KILL})[0], collect_b03({PATH: OOM_KILL}, revision=2)[0]
    assert {k for k in old if old[k] != new[k]} == {"batch_id"}


@pytest.mark.parametrize("value, text", [("0.0004639050", "0.000463905"), ("0", "0"), ("0.00002", "0.00002"), ("100", "100")])
def test_money(value, text):
    assert common.money(value) == text


# Reading from Git

def git(repo: Path, *args: str) -> str:
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}
    identity = ["-c", "user.name=test", "-c", "user.email=test@example.com", "-c", "core.autocrlf=false"]
    return subprocess.run(["git", "-C", str(repo), *identity, *args], check=True, capture_output=True, text=True, env=env).stdout.strip()


def test_pinned_commit_moved_pin_crlf_and_repeat(tmp_path):
    clone = tmp_path / "project43"
    file = clone / PATH
    (clone / "results/evidence/x").mkdir(parents=True)
    (clone / "results/evidence/x/a.json").write_bytes(b"not JSON, never read")
    text = json.dumps(OOM_KILL, indent=2) + "\n"
    file.write_bytes(text.encode())
    git(clone, "init", "-q")
    git(clone, "add", "-A")
    git(clone, "commit", "-q", "-m", "one")
    first = git(clone, "rev-parse", "HEAD")
    file.write_bytes(text.replace("\n", "\r\n").encode())
    git(clone, "commit", "-q", "-a", "-m", "the same record with CRLF")
    second = git(clone, "rev-parse", "HEAD")
    file.write_bytes(b"the working tree is never read")

    def run(commit):
        return collect_source(source("drills_b03", commit=commit), tmp_path)

    assert run(first) == run(first)
    old, new = (json.loads(next(iter(run(c).values()))) for c in (first, second))
    assert old["event_id"] == new["event_id"] and old["content_sha256"] == new["content_sha256"]
    assert {k for k in old if old[k] != new[k]} == {"source_commit", "batch_id"}

    with pytest.raises(CollectError, match="git ls-tree failed"):
        run("0" * 40)
    with pytest.raises(CollectError, match="is not a file"):
        GitRepo(clone, first).read_json(["results/none.json"])


# Rules that stop a collector

@pytest.mark.parametrize("change", [
    {"t_inject": None}, {"t_inject": "2026-12-16 20:22"}, {"mitigated_by": "somebody"}, {"run": "another"},
    {"drill": None}, {"detected": "yes"},
])
def test_drill_that_does_not_fit_stops(change):
    with pytest.raises(CollectError):
        collect_b03({PATH: {**OOM_KILL, **change}})


def test_missing_key_stops():
    with pytest.raises(CollectError, match="t_mitigated"):
        collect_b03({PATH: {k: v for k, v in OOM_KILL.items() if k != "t_mitigated"}})


def test_duplicate_event_id_stops():
    src = source("drills_b03")
    event = drills.collect(src, FakeRepo({PATH: OOM_KILL}))[0]
    with pytest.raises(CollectError, match="twice"):
        batches([event, event], 1)


def test_alert_without_a_value_makes_the_run_null():
    d = copy.deepcopy(OOM_KILL)
    d["alerts"]["Another"] = copy.deepcopy(d["alerts"]["AppPodRestarting"])
    d["alerts"]["Another"].update(resolved=None, resolved_from=None)
    d["alerts"]["Another"]["checked"]["to_resolved"] = None
    d["alerts"]["Another"]["seconds"]["mitigated_to_resolved"] = None
    d["within_max"]["resolve"] = False
    payload = collect_b03({PATH: d})[0]["payload"]
    assert [a["alert_name"] for a in payload["alerts"]] == ["Another", "AppPodRestarting"]
    assert (payload["recovery_seconds"], payload["resolved_at"], payload["detection_seconds"]) == (None, None, 85.3)
    assert payload["passed"] is False


# Evaluations

def evaluation() -> dict:
    return make_evals.results(make_evals.PLAN, False, "2026-12-22T09:00:00Z")


def eval_files(d: dict) -> dict:
    return {f"evals/results/{d['config']}/{d['label']}{'-aa' if d['aa'] else ''}-live.json": d}


def test_generated_files_are_current():
    folder = common.ROOT / "collectors" / "synthetic" / "evals_b10"
    committed = {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*.json")}
    assert committed == make_evals.files()


def test_live_result_replaces_the_synthetic_one():
    events = evals.collect(source("evals_b10"), FakeRepo(eval_files(evaluation())))
    assert len(events) == 72 and not any(e["synthetic"] for e in events)
    assert {e["source_path"] for e in events} == set(eval_files(evaluation()))
    by_key = {(e["payload"]["config"], e["payload"]["task_id"], e["payload"]["trial"]): e["payload"] for e in events}
    b, d_agent, d_rules, a = (by_key[k] for k in (("B", "c902", 1), ("D", "c902", 1), ("D", "c901", 1), ("A", "c901", 1)))
    assert d_agent["agent_run_id"] == b["agent_run_id"] == f"{make_evals.results(make_evals.PLAN, False, '')['config']}/c902/tool/trial1"
    assert d_agent["model_calls"] == b["model_calls"] == 2
    for rules in (d_rules, a):
        assert [rules[k] for k in ("gen_ai_request_model", "model_calls", "model_latency_ms", "agent_run_id")] == [None] * 4
        assert rules["cost_usd"] == "0"
    assert by_key["C", "c904", 2]["unknown_tools_requested"] == 1


def _change(d, what):
    if what == "replay":
        d["source"] = "replay"
    elif what == "missing trial":
        d["trials"]["B"]["c901"].pop()
    elif what == "missing task":
        del d["trials"]["B"]["c901"]
    elif what == "missing run":
        d["runs"].pop()
    elif what == "unknown violation":
        d["trials"]["B"]["c901"][0]["violation"] = "new"
    elif what == "unknown tools":
        d["tools"] = "something else"
    elif what == "unknown schema version":
        d["schema_version"] = 2


@pytest.mark.parametrize("what", ["replay", "missing trial", "missing task", "missing run", "unknown violation", "unknown tools",
                                  "unknown schema version"])
def test_evaluation_that_does_not_fit_stops(what):
    d = evaluation()
    _change(d, what)
    with pytest.raises(CollectError):
        batches(evals.collect(source("evals_b10"), FakeRepo(eval_files(d))), 1)


# Agent runs

def recording() -> dict:
    """One tool run and one single-shot run in the layout of Brief 10, with model text in every free field."""
    cfg = "cfg-" + "ab" * 6
    root = f"evals/recordings/{cfg}"

    def step(number, uses, second, error=None):
        content = [{"text": SECRET}] + [{"toolUse": {"name": n, "toolUseId": f"id_{i}", "input": {"text": SECRET}}} for i, n in enumerate(uses)]
        response = {"error": {"code": "ModelErrorException", "message": SECRET}} if error else {
            "output": {"message": {"role": "assistant", "content": content}}, "stopReason": "tool_use",
            "usage": {"inputTokens": 1000, "outputTokens": 100, "totalTokens": 1100}}
        return {"step": number, "request_sha256": "cd" * 32, "timestamp": f"2026-12-23T10:00:{second:02d}Z", "latency_ms": 500,
                "throttle_retries": 0, "redactions": {}, "response": response}

    def run(config, calls, tokens, violation, unknown=()):
        return {"config": config, "task": "c001", "trial": 1, "final": {"root_cause": "unknown", "action_class": "escalate"},
                "violation": violation, "detail": SECRET, "raw_proposal": {"summary": SECRET}, "unknown_tool_requested": list(unknown),
                "calls": calls, "input_tokens": tokens * 10, "output_tokens": tokens, "latency_ms": 500 * calls}

    results = f"evals/results/{cfg}/2026-12-23-live.json"
    return {
        f"{root}/manifest.json": {
            "complete": True, "config_hash": "ab" * 32, "model_id": "amazon.nova-lite-v1:0", "results": results,
            "inference": {"maxTokens": 2000, "temperature": 0}, "additional_model_request_fields": {"inferenceConfig": {"topK": 1}},
            "pricing": {"source": {"publication_date": "2026-12-11T20:40:13Z"},
                        "usd_per_1k_tokens": {"on_demand": {"input": "0.0000650000", "output": "0.0002600000"}}},
            "totals": {"cost_usd": "0.000182"}},
        f"{root}/c001/tool/trial1/step1.json": step(1, ["get_evidence", "get_runbook"], 1),
        f"{root}/c001/tool/trial1/step2.json": step(2, [SECRET], 5),
        f"{root}/c001/single-shot/trial1/step1.json": step(1, [], 9, error=True),
        results: {"source": "live", "runs": [run("B", 2, 200, "unknown_tool", [SECRET]), run("C", 1, 0, "model_error")]},
    }


def test_agent_recording_of_brief_10():
    events = agent_runs.collect(source("agent_b10"), FakeRepo(recording()))
    batches(events, 1)  # checks the contracts
    runs = {e["payload"]["agent_mode"]: e["payload"] for e in events if e["event_type"] == "agent_run"}
    calls = [e["payload"] for e in events if e["event_type"] == "tool_call"]
    assert runs["tool"]["cost_usd"] == "0.000182" and runs["tool"]["tool_calls"] == 3
    assert runs["tool"]["config_hash"] == "ab" * 32 and runs["tool"]["gen_ai_request_temperature"] == 0.0
    assert (runs["single-shot"]["error_type"], runs["single-shot"]["gen_ai_response_finish_reasons"]) == ("ModelErrorException", None)
    assert [(c["gen_ai_tool_name"], c["status"]) for c in calls] == [
        ("get_evidence", "not_recorded"), ("get_runbook", "not_recorded"), ("_OTHER", "not_executed")]


@pytest.mark.parametrize("change", ["tokens", "run", "step", "file", "cost"])
def test_recording_that_does_not_fit_stops(change):
    files = recording()
    root = next(p for p in files if p.endswith("manifest.json")).removesuffix("/manifest.json")
    results = files[files[f"{root}/manifest.json"]["results"]]
    if change == "tokens":
        results["runs"][0]["input_tokens"] += 1
    elif change == "run":
        results["runs"].pop()
    elif change == "step":
        del files[f"{root}/c001/tool/trial1/step1.json"]
    elif change == "file":
        files[f"{root}/c001/tool/trial1/note.txt"] = {}
    else:
        files[f"{root}/manifest.json"]["totals"]["cost_usd"] = "1"
    with pytest.raises(CollectError):
        agent_runs.collect(source("agent_b10"), FakeRepo(files))


def gateway_log() -> dict:
    return {
        "date": "2026-12-16", "case": "c001", "mode": "tool", "alert": "DatabaseBackupStale", "profile": SECRET,
        "tool_calls": [
            {"tool": "get_evidence", "arguments": {"profile": "p", "source": "case:c001"}, "endpoint": SECRET, "evidence_id": "ef" * 32},
            {"tool": "get_runbook", "arguments": {"alert": SECRET, "source": "case:c001"}, "endpoint": SECRET, "error": "not_found"}],
        "steps": [
            {"step": 1, "stop_reason": "tool_use", "tool_uses": ["get_evidence", "get_runbook"], "usage": {"input": 1, "output": 1}, "latency_ms": 5},
            {"step": 2, "stop_reason": "tool_use", "tool_uses": ["report_triage"], "usage": {"input": 1, "output": 1}, "latency_ms": 5}],
        "usage": {"input": 2, "output": 2}, "cost_usd": "0.0004639050",
        "outcome": {"final": {"root_cause": "none", "action_class": "no_action"}, "violation": None, "detail": SECRET,
                    "raw_proposal": {"summary": SECRET}},
    }


def test_gateway_log():
    path = "results/gateway/agent-c001-2026-12-16.json"
    events = agent_runs.collect(source("agent_b06"), FakeRepo({path: gateway_log()}))
    batches(events, 1)
    calls = [e["payload"] for e in events[1:]]
    assert [(c["status"], c["error_type"]) for c in calls] == [("ok", None), ("error", "not_found"), ("not_executed", None)]
    assert calls[0]["arguments_sha256"] == common.sha256_json({"profile": "p"})
    log = gateway_log()
    log["tool_calls"].reverse()
    with pytest.raises(CollectError, match="do not match"):
        agent_runs.collect(source("agent_b06"), FakeRepo({path: log}))


# No text of the model in the output

def test_no_model_text_leaves_the_collectors():
    cases = [
        ("drills_b03", drills, {PATH: OOM_KILL}),
        ("evals_b10", evals, eval_files(evaluation())),
        ("agent_b10", agent_runs, recording()),
        ("agent_b06", agent_runs, {"results/gateway/agent-c001-2026-12-16.json": gateway_log()}),
    ]
    for name, module, files in cases:
        assert SECRET in json.dumps(files), name
        output = b"".join(batches(module.collect(source(name), FakeRepo(files)), 1).values())
        assert output
        for word in (SECRET, "MODEL TEXT", "must not leave"):
            assert word.encode() not in output, name


@pytest.mark.skipif(not os.environ.get("RL_SOURCE_CLONES"), reason="needs RL_SOURCE_CLONES, the folder with the source clones")
def test_fixtures_are_the_output_for_the_pins():
    raw = common.ROOT / "fixtures" / "raw"
    collected = {}
    for src in load_sources().values():
        if src["collector"]:
            collected.update(collect_source(src, Path(os.environ["RL_SOURCE_CLONES"])))
    assert collected == {p.relative_to(raw).as_posix(): p.read_bytes() for p in raw.rglob("events.ndjson")}
