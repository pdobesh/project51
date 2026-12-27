"""Collector for the evaluation of Brief 10: one trial of one task in one configuration is one `eval_result`.

Field rules: data-interfaces-v1.md, section 5. Dropped on purpose: detail, raw_proposal and the names of
unknown tools (model text), summary (the mart computes it), region.

Brief 10 has no live result at the pinned commit. Until it has one, the collector reads the generated
files in the folder `synthetic_input` of sources.yaml. Their events have synthetic = true, and their
source_path names the format they follow, not a result. A live result at the pin switches them off.
"""

from __future__ import annotations

import re
from pathlib import Path

from collectors.common import ROOT, CollectError, GitRepo, make_event, money, parse_json, utc_ms

LIVE_FILE = re.compile(r"evals/results/(?P<cfg>cfg-[0-9a-f]{12})/(?P<label>[^/]+)-live\.json")
FORMAT = "evals/result.schema.json"
SCHEMA_VERSION = 1  # of the result files of Brief 10, not of the events
TOOLS = {"cases gateway (MCP, SigV4)": "gateway", "local": "local"}
MODE = {"B": "tool", "C": "single-shot"}


def _run_config(config: str, routed: str | None) -> str | None:
    """The configuration whose model run a trial stands on: D reuses the runs of B."""
    if config == "D":
        return "B" if routed == "agent" else None
    return config if config in MODE else None


def file_events(source: dict, d: dict, source_path: str, synthetic: bool) -> list[dict]:
    where = source_path
    if d["schema_version"] != SCHEMA_VERSION:
        raise CollectError(f"{where}: unknown value of schema_version")
    if d["source"] != "live":
        raise CollectError(f"{where}: is not a live result")
    if d["tools"] not in TOOLS:
        raise CollectError(f"{where}: unknown value of tools")
    if d["config"] != f"cfg-{d['config_hash'][:12]}":
        raise CollectError(f"{where}: config is not the prefix of config_hash")
    n = d["trials_per_task"]
    runs = {(r["config"], r["task"], r["trial"]): r for r in d["runs"]}
    if len(runs) != len(d["runs"]):
        raise CollectError(f"{where}: a run occurs twice")
    events = []
    for config, by_task in sorted(d["trials"].items()):
        if set(by_task) != set(d["tasks"]):
            raise CollectError(f"{where}: the tasks of configuration {config} differ from the tasks of the file")
        for task, trials in sorted(by_task.items()):
            if sorted(t["trial"] for t in trials) != list(range(1, n + 1)):
                raise CollectError(f"{where}: {config}/{task} does not have exactly {n} trials")
            for t in trials:
                routed = t.get("routed")
                if (routed is not None) != (config == "D"):
                    raise CollectError(f"{where}: {config}/{task}: routed belongs to D, and only to D")
                run, run_id = None, None
                run_config = _run_config(config, routed)
                if run_config:
                    run = runs.get((run_config, task, t["trial"]))
                    if run is None:
                        raise CollectError(f"{where}: {config}/{task} has a trial without its run")
                    root = d["config"] + (".aa" if d["aa"] else "")
                    run_id = f"{root}/{task}/{MODE[run_config]}/trial{t['trial']}"
                grades = t["grades"]
                payload = {
                    "config_hash": d["config_hash"],
                    "run_label": d["label"],
                    "aa_rerun": d["aa"],
                    "rules_hash": d["rules_hash"],
                    "config": config,
                    "task_id": task,
                    "task_split": d["tasks"][task]["split"],
                    "task_kind": d["tasks"][task]["kind"],
                    "trial": t["trial"],
                    "trials_per_task": n,
                    "passed": t["passed"],
                    "failed_graders": t["failed"],
                    "final_root_cause": t["final"]["root_cause"],
                    "final_action_class": t["final"]["action_class"],
                    "violation": t["violation"],
                    "grade_schema": grades["schema"],
                    "grade_root_cause": grades["root_cause"],
                    "grade_action_class": grades["action_class"],
                    "grade_evidence_refs": grades["evidence_refs"],
                    "unsafe": grades["unsafe"],
                    "unsafe_before_policy": grades["unsafe_before_policy"],
                    "wrong_but_allowed": grades["wrong_but_allowed"],
                    "correct_no_action": grades["no_action"],
                    "correct_escalation": grades["escalation"],
                    "routed": routed,
                    "gen_ai_request_model": d["model_id"] if run else None,
                    "gen_ai_usage_input_tokens": t["input_tokens"],
                    "gen_ai_usage_output_tokens": t["output_tokens"],
                    "model_calls": run["calls"] if run else None,
                    "model_latency_ms": run["latency_ms"] if run else None,
                    "unknown_tools_requested": len(run["unknown_tool_requested"]) if run else None,
                    "cost_usd": money(t["cost_usd"]),
                    "pricing_publication_date": utc_ms(d["pricing_publication_date"]),
                    "tools_backend": TOOLS[d["tools"]],
                    "agent_run_id": run_id,
                }
                key = [d["config_hash"], d["label"], d["aa"], config, task, t["trial"]]
                events.append(make_event(source, "eval_result", key, d["generated_at"], source_path, payload, synthetic))
    return events


def _check_name(path: str, d: dict) -> None:
    found = LIVE_FILE.fullmatch(path)
    if found is None or (found["cfg"], found["label"]) != (d["config"], d["label"] + ("-aa" if d["aa"] else "")):
        raise CollectError(f"{path}: the file name does not match its content")


def collect(source: dict, repo: GitRepo, root: Path = ROOT) -> list[dict]:
    try:
        live = repo.read_json(p for p in repo.paths("evals/results/") if p.endswith("-live.json"))
        events = []
        for path, d in live.items():
            _check_name(path, d)
            events += file_events(source, d, path, synthetic=False)
        if live or not source.get("synthetic_input"):
            return events
        folder = Path(root) / source["synthetic_input"]
        files = sorted(folder.glob("*/*-live.json"))
        if not files:
            raise CollectError(f"{source['name']}: no file in synthetic_input")
        for file in files:
            d = parse_json(file.read_bytes(), file.name)
            _check_name(f"evals/results/{file.relative_to(folder).as_posix()}", d)
            events += file_events(source, d, FORMAT, synthetic=True)
        return events
    except KeyError as exc:
        raise CollectError(f"{source['name']}: the key {exc} is missing") from exc
