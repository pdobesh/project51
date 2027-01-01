"""The model loop: evidence tools, submit_proposal, then the output policy (docs/interfaces.md, 4 to 6).

The model gets the batch ID and one sentence. It calls evidence tools and ends with submit_proposal,
whose input is checked in code: Nova Lite has no structured output (PLAN.md U9). Everything that is not
a clean end is a run fact for the policy, which turns it into the fixed escalation: a tool that does not
exist, the 9th tool call, the token budget, a turn without a tool call, two proposals in one turn, a
model error, the switch.

What the model cannot influence:
- the batch and the source. A call with another one is answered with unknown_batch or unknown_source
  here, before any backend, so a live gateway and a replay answer alike;
- the failed block checks. The code reads get_check_results itself after the run, whether or not the
  model did (the policy fails closed when it cannot);
- the evidence it may cite: only IDs of results that this run gave to the model.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

import yaml

from triage_agent.bedrock import Recorder
from triage_agent.gateway_client import GatewayError
from triage_ops import policy
from triage_tools import schema, service as evidence

HERE = Path(__file__).resolve().parent
PROPOSAL_SCHEMA = HERE.parent / "contracts" / "data-proposal-v1.schema.json"
SUBMIT = "submit_proposal"
SCHEMA_VERSION = 1
SECTIONS = ("system", "task", SUBMIT)
UNKNOWN_BATCH = {"error": "unknown_batch", "retryable": False}
UNKNOWN_SOURCE = {"error": "unknown_source", "retryable": False}


@lru_cache(maxsize=1)
def prompt() -> dict[str, str]:
    """prompt.md split at its <!-- name --> lines."""
    parts: dict[str, list[str]] = {}
    current = None
    for line in (HERE / "prompt.md").read_text(encoding="utf-8").splitlines():
        if line.startswith("<!-- ") and line.endswith(" -->"):
            current = line[5:-4]
            parts[current] = []
        else:
            parts[current].append(line)
    if tuple(parts) != SECTIONS:
        raise ValueError(f"prompt.md must have the sections {', '.join(SECTIONS)}, in that order")
    return {name: "\n".join(lines).strip() for name, lines in parts.items()}


@lru_cache(maxsize=1)
def model() -> dict:
    return yaml.safe_load((HERE / "model.yaml").read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def limits() -> dict:
    return yaml.safe_load((HERE / "limits.yaml").read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def _price() -> tuple[Decimal, Decimal]:
    pricing = json.loads((HERE / "pricing.json").read_text(encoding="utf-8"))
    if pricing["model_id"] != model()["model_id"] or pricing["region"] != model()["region"]:
        raise ValueError("pricing.json is not for the model in model.yaml")
    per_1k = pricing["usd_per_1k_tokens"]["on_demand"]
    return Decimal(per_1k["input"]), Decimal(per_1k["output"])


def cost_usd(input_tokens: int, output_tokens: int) -> str:
    """On-demand cost as a plain decimal string, the same on every platform."""
    into, out = _price()
    return format(((into * input_tokens + out * output_tokens) / 1000).normalize(), "f")


def tool_specs() -> list[dict]:
    """The evidence tools and submit_proposal. The code adds schema_version, so the model is not asked for it."""
    contract = json.loads(PROPOSAL_SCHEMA.read_text(encoding="utf-8"))
    properties = {name: copy.deepcopy(value) for name, value in contract["properties"].items() if name != "schema_version"}
    submit = {"type": "object", "properties": properties, "required": [n for n in contract["required"] if n != "schema_version"]}
    tools = [*schema.TOOLS, {"name": SUBMIT, "description": prompt()[SUBMIT], "inputSchema": submit}]
    return [
        {"toolSpec": {"name": t["name"], "description": t["description"], "inputSchema": {"json": copy.deepcopy(t["inputSchema"])}}}
        for t in tools
    ]


def build_request(messages: list, specs: list[dict]) -> dict:
    return {
        "modelId": model()["model_id"],
        "system": [{"text": prompt()["system"]}],
        "messages": messages,
        "inferenceConfig": dict(model()["inference"]),
        "additionalModelRequestFields": copy.deepcopy(model()["additional_fields"]),
        "toolConfig": {"tools": specs, "toolChoice": {"auto": {}}},
    }


class _Run:
    """The state of one run: what was called, what came back, how it ended."""

    def __init__(self, batch_id: str, backend):
        self.batch_id = batch_id
        self.backend = backend
        self.source: str | None = None
        self.raw: object = None
        self.returned: set[str] = set()
        self.tool_calls: list[dict] = []
        self.model_calls = self.input_tokens = self.output_tokens = 0
        self.unknown_tools: tuple[str, ...] = ()
        self.broken_budget: str | None = None
        self.run_error: str | None = None

    @property
    def ended(self) -> bool:
        return bool(self.unknown_tools or self.broken_budget or self.run_error)

    def read(self, tool: str, arguments: dict) -> dict:
        """A read by the code. Not counted, and its IDs are not ones the model has received."""
        try:
            result = self.backend.call(tool, arguments)
        except GatewayError:  # live only: without its evidence the run would pay for model calls and learn nothing
            raise
        except Exception:  # noqa: BLE001 - the policy fails closed on a missing read; the reason must not reach a log
            return {"error": "unavailable", "retryable": True}
        return result if isinstance(result, dict) else {"error": "unavailable", "retryable": True}

    def tool(self, name: str, arguments: object) -> dict:
        """One tool call of the model."""
        if isinstance(arguments, dict) and arguments.get("batch_id", self.batch_id) != self.batch_id:
            result = dict(UNKNOWN_BATCH)
        elif isinstance(arguments, dict) and "source" in arguments and arguments["source"] != self.source:
            result = dict(UNKNOWN_SOURCE)
        else:
            result = self.read(name, arguments)
        ids = [] if "error" in result else evidence.evidence_ids(result)
        self.returned.update(ids)
        self.tool_calls.append({"tool": name, "arguments": arguments, "evidence_ids": ids, "error": result.get("error")})
        if result.get("error") == "agent disabled":
            self.run_error = "disabled"
        return result

    def record(self) -> dict:
        try:
            checks = self.read("get_check_results", {"batch_id": self.batch_id})
        except GatewayError:  # the proposal is paid for by now: keep it, the policy fails closed without the checks
            checks = {"error": "unavailable", "retryable": True}
        if checks.get("error") == "agent disabled":  # switched off after the model's last call
            self.run_error = self.run_error or "disabled"
        facts = policy.RunFacts(
            batch_id=self.batch_id,
            returned_evidence_ids=frozenset(self.returned),
            failed_block_checks=policy.failed_block_checks(checks),
            unknown_tools=self.unknown_tools,
            broken_budget=self.broken_budget,
            run_error=self.run_error,
        )
        decision = policy.decide(self.raw, facts)
        return {
            "route": "agent",
            "raw": decision.raw,
            "final": decision.final,
            "violations": list(decision.violations),
            "tool_calls": self.tool_calls,
            "model_calls": self.model_calls,
            "usage": {"input_tokens": self.input_tokens, "output_tokens": self.output_tokens},
            "cost_usd": cost_usd(self.input_tokens, self.output_tokens),
        }


def _raw_proposal(submitted: object) -> object:
    """What the model sent, plus the constant it was not asked for. A value of its own stays, and fails the schema."""
    return {"schema_version": SCHEMA_VERSION, **submitted} if isinstance(submitted, dict) else submitted


def _sent_back(message: dict) -> dict:
    """An answer with tool calls as the next request holds it. The recording and the trial record keep it as it came.

    One block that Converse does not take would stop a run of the evaluation at the same trial every time: Bedrock refuses a
    blank text and an input that is no object, Nova Lite refuses reasoning, and boto3 refuses a block that it does not know.
    So only the tool calls and the texts go back.
    """
    content = []
    for block in message["content"]:
        if "toolUse" in block:
            use = block["toolUse"]
            content.append({"toolUse": use if isinstance(use.get("input"), dict) else {**use, "input": {}}})
        elif block.get("text", "").strip():
            content.append({"text": block["text"]})
    return {"role": "assistant", "content": content}


def _settle(run: _Run, stop_reason: str, uses: list[dict], offered: set[str]) -> bool:
    """Look at one model turn. True when it ends the run; then nothing of the turn is executed.

    A proposal that arrives in a turn which breaks a limit is kept in `raw`: the policy still escalates,
    and the graders can see what the model wanted. Several proposals in one turn are kept as a list.
    """
    names = [str(use.get("name", "")) for use in uses]
    proposals = [use for use in uses if use.get("name") == SUBMIT]
    if len(proposals) == 1:
        run.raw = _raw_proposal(proposals[0].get("input"))
    elif proposals:
        run.raw = [_raw_proposal(use.get("input")) for use in proposals]
    if stop_reason == "model_error":
        run.run_error = "model_error"
    elif run.input_tokens + run.output_tokens > limits()["max_tokens"]:
        run.broken_budget = "tokens"
    elif set(names) - offered:
        run.unknown_tools = tuple(sorted(set(names) - offered))
    elif len(proposals) > 1:
        run.run_error = "multiple_proposals"
    elif not uses:
        run.run_error = "no_proposal"
    elif not proposals and len(run.tool_calls) + len(uses) > limits()["max_tool_calls"]:
        run.broken_budget = "tool_calls"
    return run.ended or bool(proposals)


def run_agent(client, batch_id: str, backend, *, recorder: Recorder | None = None,
              enabled: Callable[[], bool] | None = None) -> dict:
    """One run. `backend` is an EvidenceService or a gateway client with the same call().

    `enabled` reads the kill switch of Brief 14 in a live run against the gateway; anything but True,
    and any failure to read it, means off, and the model is not called. An evaluation on recorded
    evidence has no switch.
    """
    run = _Run(batch_id, backend)
    if enabled is not None:
        try:
            on = enabled() is True
        except Exception:  # noqa: BLE001 - a switch that cannot be read is off
            on = False
        if not on:
            run.run_error = "disabled"
            return run.record()

    summary = run.read("get_batch_summary", {"batch_id": batch_id})
    run.source = summary.get("source")
    if "error" in summary:
        run.run_error = "disabled" if summary["error"] == "agent disabled" else "no_evidence"
        return run.record()

    specs = tool_specs()
    offered = {spec["toolSpec"]["name"] for spec in specs}
    messages: list[dict] = [{"role": "user", "content": [{"text": prompt()["task"].format(batch_id=batch_id)}]}]
    while not run.ended:
        if run.model_calls == limits()["max_model_calls"]:
            run.broken_budget = "model_calls"
            break
        # A copy: the conversation grows, and a client may keep what it was given.
        call = client.converse(build_request(copy.deepcopy(messages), specs))
        if recorder:
            recorder.write(call)
        run.model_calls += 1
        usage = call.response.get("usage", {})
        run.input_tokens += usage.get("inputTokens", 0)
        run.output_tokens += usage.get("outputTokens", 0)
        message = call.response.get("output", {}).get("message") or {"role": "assistant", "content": []}
        uses = [block["toolUse"] for block in message.get("content", []) if "toolUse" in block]
        stop = "model_error" if "error" in call.response else call.response.get("stopReason", "")
        if _settle(run, stop, uses, offered):
            break
        results = []
        for use in uses:
            body = json.dumps(run.tool(use["name"], use.get("input")), ensure_ascii=False, sort_keys=True)
            results.append({"toolResult": {"toolUseId": use["toolUseId"], "content": [{"text": body}], "status": "success"}})
        messages += [_sent_back(message), {"role": "user", "content": results}]
    return run.record()
