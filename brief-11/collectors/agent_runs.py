"""Collector for the runs of the triage agent: `agent_run` events and, through tool_calls.py, `tool_call`.

Field rules: data-interfaces-v1.md, section 6. Each run is read only from the repository that made it.
Dropped on purpose: every text of the model, tool arguments, error messages, names of unknown tools,
gateway endpoint, AWS profile name.
"""

from __future__ import annotations

import re
from collections import defaultdict
from decimal import Decimal
from pathlib import PurePosixPath

from collectors import tool_calls
from collectors.common import CollectError, GitRepo, make_event, money, utc_ms

MODEL_ERROR = "ModelErrorException"  # the only code the agent records (project50: agent/bedrock.py:143)
RENAMED_VIOLATIONS = {"evidence_ref": "evidence_id"}  # renamed in Brief 6
GATEWAY_TOOLS = frozenset({"get_evidence", "get_runbook", tool_calls.REPORT})
OFFERED = {  # in single-shot mode only the report is offered
    "agent_b05": frozenset({"node_disk", "node_kernel", "k8s_workload", "k8s_release", "backup_status", tool_calls.REPORT}),
    "agent_b06": GATEWAY_TOOLS,
    "agent_b10": GATEWAY_TOOLS,
}
GATEWAY_LOG = re.compile(r"results/gateway/(agent-(?P<case>[a-z0-9]+(-[a-z0-9]+)*)-(?P<day>[0-9]{4}-[0-9]{2}-[0-9]{2}))\.json")


def offered(source: str, mode: str) -> frozenset[str]:
    return OFFERED[source] if mode == "tool" else frozenset({tool_calls.REPORT})


def _agree(where: str, **pairs) -> None:
    for name, (ours, theirs) in pairs.items():
        if ours != theirs:
            raise CollectError(f"{where}: {name} from the steps differs from the results file")


def _recorded_run(source: dict, directory: str, agent_run_id: str, case: str, mode: str, trial: int,
                  steps: list[tuple[str, dict]], manifest: dict, outcome: dict) -> tuple[list[dict], Decimal]:
    """Events of one recorded run directory and its exact cost."""
    contents = [step for _, step in steps]
    if [s["step"] for s in contents] != list(range(1, len(contents) + 1)):
        raise CollectError(f"{directory}: a step file is missing")
    calls = tool_calls.from_steps(source, agent_run_id, steps, offered(source["name"], mode))
    usage = [s["response"].get("usage", {}) for s in contents]  # a step with an error has none and counts 0
    tokens_in = sum(u.get("inputTokens", 0) for u in usage)
    tokens_out = sum(u.get("outputTokens", 0) for u in usage)
    latency = sum(s["latency_ms"] for s in contents)
    unknown = len(outcome["unknown_tool_requested"])
    _agree(directory, calls=(len(contents), outcome["calls"]), input_tokens=(tokens_in, outcome["input_tokens"]),
           output_tokens=(tokens_out, outcome["output_tokens"]), latency_ms=(latency, outcome["latency_ms"]))
    if outcome["violation"] != "token_budget":  # that check comes first and leaves the list empty
        others = sum(e["payload"]["gen_ai_tool_name"] == tool_calls.OTHER for e in calls)
        _agree(directory, unknown_tools=(others, unknown))
    prices = manifest["pricing"]["usd_per_1k_tokens"]["on_demand"]
    cost = (tokens_in * Decimal(prices["input"]) + tokens_out * Decimal(prices["output"])) / 1000
    last = contents[-1]["response"]
    error = last.get("error")
    violation = outcome["violation"]
    payload = {
        "agent_run_id": agent_run_id,
        "occurred_at_precision": "second",
        "semconv_version": tool_calls.SEMCONV_VERSION,
        "gen_ai_operation_name": "invoke_agent",
        "gen_ai_provider_name": "aws.bedrock",
        "gen_ai_request_model": manifest["model_id"],
        "gen_ai_request_max_tokens": manifest["inference"]["maxTokens"],
        "gen_ai_request_temperature": float(manifest["inference"]["temperature"]),
        "gen_ai_request_top_k": manifest["additional_model_request_fields"]["inferenceConfig"]["topK"],
        "gen_ai_response_finish_reasons": None if error else [last["stopReason"]],
        "gen_ai_usage_input_tokens": tokens_in,
        "gen_ai_usage_output_tokens": tokens_out,
        "error_type": error["code"] if error else None,
        "agent_mode": mode,
        "case_id": case,
        "alert_name": None,
        "trial": trial,
        "config_hash": manifest["config_hash"] if source["name"] == "agent_b10" else None,
        "model_calls": len(contents),
        "tool_calls": len(calls),
        "model_latency_ms": latency,
        "throttle_retries": sum(s["throttle_retries"] for s in contents),
        "final_root_cause": outcome["final"]["root_cause"],
        "final_action_class": outcome["final"]["action_class"],
        "violation": RENAMED_VIOLATIONS.get(violation, violation),
        "unknown_tools_requested": unknown,
        "cost_usd": money(cost),
        "pricing_publication_date": utc_ms(manifest["pricing"]["source"]["publication_date"]),
        "first_request_sha256": contents[0]["request_sha256"],
    }
    run = make_event(source, "agent_run", [agent_run_id], contents[0]["timestamp"], directory, payload)
    return [run, *calls], cost


def _recordings(source: dict, repo: GitRepo, root: str, step_file: re.Pattern, outcomes_of) -> list[dict]:
    """All recorded runs below `root`. `outcomes_of(manifest, results)` gives (case, mode, trial) -> outcome."""
    paths = repo.paths(f"{root}/")
    manifests = repo.read_json(p for p in paths if re.fullmatch(re.escape(root) + r"/[^/]+/manifest\.json", p))
    files = repo.read_json(p for p in paths if step_file.fullmatch(p))
    left = set(paths) - set(manifests) - set(files)
    if left:
        raise CollectError(f"{source['name']}: {min(left)} is not a file of a recording")
    results = repo.read_json(m["results"] for m in manifests.values())
    outcomes = {PurePosixPath(p).parent.name: outcomes_of(m, results[m["results"]]) for p, m in manifests.items()}
    runs: dict[tuple, list] = defaultdict(list)
    for path, content in files.items():
        found = step_file.fullmatch(path)
        runs[found["label"], found["case"], found["mode"], int(found["trial"])].append((int(found["step"]), path, content))
    expected = {(label, *key) for label, by_key in outcomes.items() for key in by_key}
    if set(runs) != expected:
        raise CollectError(f"{source['name']}: the recorded runs and the runs of the results file differ")
    events, costs = [], defaultdict(Decimal)
    for (label, case, mode, trial), found in sorted(runs.items()):
        steps = [(path, content) for _, path, content in sorted(found, key=lambda s: s[0])]
        directory = str(PurePosixPath(steps[0][0]).parent)
        got, cost = _recorded_run(source, directory, directory.removeprefix(f"{root}/"), case, mode, trial, steps,
                                  manifests[f"{root}/{label}/manifest.json"], outcomes[label][case, mode, trial])
        events += got
        costs[label] += cost
    for path, manifest in manifests.items():
        if costs[PurePosixPath(path).parent.name] != Decimal(manifest["totals"]["cost_usd"]):
            raise CollectError(f"{path}: the sum of the costs differs from totals.cost_usd")
    return events


def brief_05(source: dict, repo: GitRepo) -> list[dict]:
    step = re.compile(r"triage-agent/recordings/(?P<label>[^/]+)/(?P<case>[^/]+)/(?P<mode>tool|single-shot)"
                      r"/run(?P<trial>[0-9]+)/step(?P<step>[0-9]+)\.json")

    def outcomes(manifest: dict, results: dict) -> dict:
        # The mode `baseline` is the rules without a model, not a run of the agent.
        return {(r["case"], r["mode"], r["run"]): r for r in results["runs"] if r["mode"] != "baseline"}

    return _recordings(source, repo, "triage-agent/recordings", step, outcomes)


def brief_10(source: dict, repo: GitRepo) -> list[dict]:
    step = re.compile(r"evals/recordings/(?P<label>[^/]+)/(?P<case>[^/]+)/(?P<mode>tool|single-shot)"
                      r"/trial(?P<trial>[0-9]+)/step(?P<step>[0-9]+)\.json")

    def outcomes(manifest: dict, results: dict) -> dict:
        if results["source"] != "live" or manifest["complete"] is not True:
            raise CollectError(f"{source['name']}: the recording is not a complete live evaluation")
        modes = {"B": "tool", "C": "single-shot"}
        return {(r["task"], modes[r["config"]], r["trial"]): r for r in results["runs"]}

    return _recordings(source, repo, "evals/recordings", step, outcomes)


def brief_06(source: dict, repo: GitRepo) -> list[dict]:
    logs = repo.read_json(p for p in repo.paths("results/gateway/") if GATEWAY_LOG.fullmatch(p))
    events = []
    for path, log in logs.items():
        name = GATEWAY_LOG.fullmatch(path)
        if (name["case"], name["day"]) != (log["case"], log["date"]):
            raise CollectError(f"{path}: case or date differs from the file name")
        run_id, occurred_at, steps = name[1], f"{log['date']}T00:00:00Z", log["steps"]
        failed = steps[-1]["stop_reason"] == "model_error"
        calls = tool_calls.from_gateway_log(source, run_id, path, occurred_at, log, offered(source["name"], log["mode"]))
        violation = log["outcome"]["violation"]
        payload = {
            "agent_run_id": run_id,
            "occurred_at_precision": "day",
            "semconv_version": tool_calls.SEMCONV_VERSION,
            "gen_ai_operation_name": "invoke_agent",
            "gen_ai_provider_name": "aws.bedrock",
            "gen_ai_request_model": None,
            "gen_ai_request_max_tokens": None,
            "gen_ai_request_temperature": None,
            "gen_ai_request_top_k": None,
            "gen_ai_response_finish_reasons": None if failed else [steps[-1]["stop_reason"]],
            "gen_ai_usage_input_tokens": log["usage"]["input"],
            "gen_ai_usage_output_tokens": log["usage"]["output"],
            "error_type": MODEL_ERROR if failed else None,
            "agent_mode": log["mode"],
            "case_id": log["case"],
            "alert_name": log["alert"],
            "trial": None,
            "config_hash": None,
            "model_calls": len(steps),
            "tool_calls": len(calls),
            "model_latency_ms": sum(s["latency_ms"] for s in steps),
            "throttle_retries": None,
            "final_root_cause": log["outcome"]["final"]["root_cause"],
            "final_action_class": log["outcome"]["final"]["action_class"],
            "violation": RENAMED_VIOLATIONS.get(violation, violation),
            "unknown_tools_requested": None,
            "cost_usd": money(log["cost_usd"]),
            "pricing_publication_date": None,
            "first_request_sha256": None,
        }
        events += [make_event(source, "agent_run", [run_id], occurred_at, path, payload), *calls]
    return events


COLLECTORS = {"agent_b05": brief_05, "agent_b06": brief_06, "agent_b10": brief_10}
NO_DATA_YET = {"agent_b10"}  # Brief 10 has no recording at the pinned commit


def collect(source: dict, repo: GitRepo) -> list[dict]:
    try:
        events = COLLECTORS[source["name"]](source, repo)
    except KeyError as exc:
        raise CollectError(f"{source['name']}: the key {exc} is missing") from exc
    if not events and source["name"] not in NO_DATA_YET:
        raise CollectError(f"{source['name']}: no agent run at the pinned commit")
    return events
