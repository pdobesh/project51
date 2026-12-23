"""Tool function of the data gateway rl-data-tools, target `evidence` (docs/interfaces.md, section 8).

Lambda handler: gateway.functions.evidence.handler.lambda_handler. Role: rl-data-tool-evidence.
Environment: WORKGROUP (default rl-data-agent).

A call passes, in this order:
  1. the switch     /rl/data/agent/enabled is "true", else {"error": "agent disabled"} for every tool
  2. the arguments  sections.partial() refuses wrong ones before any query
  3. the queries    only those that this answer needs; the role can read and cannot write
  4. the service    triage_tools.service.EvidenceService, the same code that answers in a replay

An expected failure returns {"error", "retryable"}, with a code of section 4 of the interface. The function raises
only on a bug. No body holds an exception text.

Each call prints one JSON log line: the target, the tool, the outcome, the IDs of the queries it started, the batch ID,
and for `unavailable` the `problem`: the place and the rule that failed. No value from the data is in it, and no
argument that does not have the form of a batch ID, because the model writes the arguments. A start whose answer never
came has no ID to log or to stop; the workgroup's scan limit bounds what such a query costs.

The function cannot see who called: the gateway passes no identity. The Cedar policies decide that.
"""

from __future__ import annotations

import datetime as dt
import json
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from gateway.functions.evidence import sections
from gateway.functions.evidence.switch import Switch
from triage_tools import service
from triage_tools.assemble import Contract, Refused
from triage_tools.readers import Reader, ReaderError

PREFIX = "evidence___"  # the gateway names a tool <target>___<tool>
DEFAULT_WORKGROUP = "rl-data-agent"
CONTRACT = Path(__file__).resolve().parents[3] / "contracts" / "event-fields.json"


@dataclass
class Dependencies:
    """What the function reaches outside itself. Tests pass fakes; the Lambda builds the real ones once."""

    switch: Switch
    contract: Contract
    window_seconds: int
    # A reader for one call, from the seconds that call has left and the list that takes the IDs of its queries.
    reader: Callable[[Callable[[], float], list[str]], Reader]
    now: Callable[[], dt.datetime]


_DEPENDENCIES: Dependencies | None = None


def lambda_handler(event: object, context: object) -> dict:
    return serve(event, context, dependencies())


def dependencies() -> Dependencies:
    global _DEPENDENCIES
    if _DEPENDENCIES is None:
        from triage_tools.athena_reader import AthenaReader

        clients: dict[str, object] = {}

        def client(name: str) -> object:
            if name not in clients:
                import boto3
                from botocore.config import Config

                # One attempt: athena_reader.CALL_SECONDS is the longest call it plans with. botocore's `max_attempts` does
                # not count the first attempt, `total_max_attempts` does.
                clients[name] = boto3.client(name, config=Config(connect_timeout=2, read_timeout=4, retries={"mode": "standard", "total_max_attempts": 1}))
            return clients[name]

        workgroup = os.environ.get("WORKGROUP", DEFAULT_WORKGROUP)
        _DEPENDENCIES = Dependencies(
            switch=Switch(lambda: client("ssm")),
            contract=Contract.load(CONTRACT),
            window_seconds=json.loads(CONTRACT.read_text(encoding="utf-8"))["freshness_window_seconds"],
            reader=lambda remaining, query_ids: AthenaReader(_Noted(client("athena"), query_ids), workgroup=workgroup, remaining=remaining),
            now=lambda: dt.datetime.now(dt.timezone.utc),
        )
    return _DEPENDENCIES


def serve(event: object, context: object, deps: Dependencies) -> dict:
    """One call: the result or the error body, and one log line."""
    log: dict = {"target": "evidence", "query_ids": []}
    body = _answer(event, context, deps, log)
    log["outcome"] = body.get("error", "ok")
    print(json.dumps(log, sort_keys=True))
    return body


def _answer(event: object, context: object, deps: Dependencies, log: dict) -> dict:
    if not deps.switch.enabled():
        return _error("agent disabled")
    tool = _tool_name(context)
    log["tool"] = tool if tool in service.ARGUMENTS else None
    batch_id = event.get("batch_id") if isinstance(event, dict) else None
    if isinstance(batch_id, str) and service.BATCH_ID.fullmatch(batch_id):
        log["batch_id"] = batch_id
    reader = deps.reader(lambda: context.get_remaining_time_in_millis() / 1000, log["query_ids"])
    try:
        snapshot = sections.partial(reader, deps.contract, tool, event, as_of=deps.now().strftime("%Y-%m-%dT%H:%M:%SZ"),
                                    window_seconds=deps.window_seconds)
    except sections.NotFound as missing:
        return _error(missing.code)
    except (Refused, ReaderError) as problem:  # both name a place and a rule or a code, never a value
        log["problem"] = str(problem)
        return _error("unavailable")
    return service.EvidenceService(snapshot).call(tool, event)


def _tool_name(context: object) -> str:
    """The tool the gateway asked for, from bedrockAgentCoreToolName. Empty when there is none of this target; the
    service answers unknown_tool to it, as to every other name it does not have."""
    custom = getattr(getattr(context, "client_context", None), "custom", None)
    name = custom.get("bedrockAgentCoreToolName") if isinstance(custom, dict) else None
    return name.removeprefix(PREFIX) if isinstance(name, str) and name.startswith(PREFIX) else ""


def _error(code: str) -> dict:
    return {"error": code, "retryable": service.RETRYABLE[code]}


class _Noted:
    """The Athena client, with the ID of every query it starts kept for the log line. A result names only one of the
    queries behind it, and of a query that failed the ID is all there is to look it up with."""

    def __init__(self, athena: object, query_ids: list[str]):
        self._athena, self._query_ids = athena, query_ids

    def __getattr__(self, operation: str) -> Callable:
        return getattr(self._athena, operation)

    def start_query_execution(self, **arguments) -> dict:
        started = self._athena.start_query_execution(**arguments)
        self._query_ids.append(started["QueryExecutionId"])
        return started
