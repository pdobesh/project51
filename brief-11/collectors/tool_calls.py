"""`tool_call` events of the agent runs: one event per tool the model asked for.

Field rules: data-interfaces-v1.md, section 6.2. agent_runs.py reads the files and calls this module,
because both event types come from the same files and go into the same objects. Dropped on purpose:
arguments and results (only hashes), endpoints, the text next to a call.
"""

from __future__ import annotations

from collectors.common import CollectError, make_event, sha256_json

SEMCONV_VERSION = "semantic-conventions-genai/v0.1.0"
REPORT = "report_triage"  # the agent's answer in the form of a tool call; nothing executes it
OTHER = "_OTHER"


def offered_name(name: str, offered: frozenset[str]) -> str:
    """The name of a tool that was not offered is model text, so it is not stored."""
    return name if name in offered else OTHER


def _payload(agent_run_id: str, precision: str, step: int, call_index: int, name: str, call_id: str | None,
             status: str, error_type: str | None, arguments, evidence_sha256: str | None) -> dict:
    return {
        "agent_run_id": agent_run_id,
        "occurred_at_precision": precision,
        "semconv_version": SEMCONV_VERSION,
        "step": step,
        "call_index": call_index,
        "gen_ai_operation_name": "execute_tool",
        "gen_ai_tool_name": name,
        "gen_ai_tool_call_id": call_id,
        "status": status,
        "error_type": error_type,
        "duration_ms": None,  # no source records how long a tool ran
        "arguments_sha256": sha256_json(arguments),
        "evidence_sha256": evidence_sha256,
    }


def tool_uses(step: dict) -> list[dict]:
    """The toolUse blocks of one recorded step; a step with an error has no message."""
    message = step["response"].get("output", {}).get("message") or {}
    return [block["toolUse"] for block in message.get("content", []) if "toolUse" in block]


def from_steps(source: dict, agent_run_id: str, steps: list[tuple[str, dict]], offered: frozenset[str]) -> list[dict]:
    """`steps`: (path, content) of the recorded step files of one run, in order."""
    events = []
    for path, step in steps:
        for index, use in enumerate(tool_uses(step), start=1):
            name = offered_name(use["name"], offered)
            status = "not_executed" if name in (REPORT, OTHER) else "not_recorded"
            payload = _payload(agent_run_id, "second", step["step"], index, name, use["toolUseId"], status, None,
                               use["input"], None)
            events.append(make_event(source, "tool_call", [agent_run_id, step["step"], index], step["timestamp"], path, payload))
    return events


def from_gateway_log(source: dict, agent_run_id: str, path: str, occurred_at: str, log: dict,
                     offered: frozenset[str]) -> list[dict]:
    """The k-th entry of the log's `tool_calls` belongs to the k-th executed tool of its `steps`."""
    executed = iter(log["tool_calls"])
    events = []
    for step in log["steps"]:
        for index, requested in enumerate(step["tool_uses"], start=1):
            name = offered_name(requested, offered)
            error = evidence = None
            if name == OTHER:
                raise CollectError(f"{path}: the log does not hold the arguments of a tool that was not offered")
            if name == REPORT:
                status, arguments = "not_executed", log["outcome"]["raw_proposal"]
            else:
                call = next(executed, None)
                if call is None or call["tool"] != name:
                    raise CollectError(f"{path}: steps and tool_calls do not match")
                evidence, error = call.get("evidence_id"), call.get("error")
                if (evidence is None) == (error is None):
                    raise CollectError(f"{path}: a tool call needs either an evidence_id or an error")
                status = "error" if evidence is None else "ok"
                # `source` is added by the code, not asked for by the model.
                arguments = call["arguments"]
                if isinstance(arguments, dict):  # the model may send anything
                    arguments = {k: v for k, v in arguments.items() if k != "source"}
            payload = _payload(agent_run_id, "day", step["step"], index, name, None, status, error, arguments, evidence)
            events.append(make_event(source, "tool_call", [agent_run_id, step["step"], index], occurred_at, path, payload))
    if next(executed, None) is not None:
        raise CollectError(f"{path}: steps and tool_calls do not match")
    return events
