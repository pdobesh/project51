"""A model with a script: one list of tool calls per turn. It stands in for Bedrock in the tests."""

from __future__ import annotations

import copy

from triage_agent.bedrock import Call, request_sha256

BATCH = "0123456789abcdef"
SOURCE = "drill_results"
CHECK_ID = f"ev:dq:distribution@{BATCH}"


def turn(*uses: tuple[str, object], tokens: tuple[int, int] = (1000, 100), text: str | None = None) -> dict:
    content = [{"text": text}] if text else []
    content += [{"toolUse": {"toolUseId": f"use-{n}", "name": name, "input": arguments}} for n, (name, arguments) in enumerate(uses)]
    return {
        "output": {"message": {"role": "assistant", "content": content}},
        "stopReason": "tool_use" if uses else "end_turn",
        "usage": {"inputTokens": tokens[0], "outputTokens": tokens[1]},
    }


def proposal(**changes) -> dict:
    """What the model sends: everything but schema_version."""
    base = {
        "batch_id": BATCH,
        "diagnosis": "unit_change",
        "culprit_table": "rl_raw.events",
        "culprit_column": "detection_seconds",
        "confidence": 0.9,
        "evidence_ids": [CHECK_ID],
        "action": "keep_quarantined",
        "summary": "The median is far above the earlier batches.",
    }
    return {**base, **changes}


class ScriptedClient:
    def __init__(self, *turns: dict):
        self.turns = list(turns)
        self.requests: list[dict] = []

    def converse(self, request: dict) -> Call:
        self.requests.append(copy.deepcopy(request))
        return Call(copy.deepcopy(self.turns.pop(0)), 5, request_sha256(request), "2026-12-23T10:00:00Z")


class Backend:
    """Answers of the evidence tools for one quarantined batch, and a log of what was asked."""

    def __init__(self, **answers):
        check = {"check_name": "distribution", "severity": "block", "failing_rows": 120, "evidence_id": CHECK_ID}
        self.answers = {
            "get_batch_summary": {"evidence_id": f"ev:batch:{BATCH}", "batch_id": BATCH, "source": SOURCE, "status": "quarantined"},
            "get_check_results": {"evidence_id": f"ev:dq:all@{BATCH}", "batch_id": BATCH, "checks": [check]},
            "get_recent_batches": {"evidence_id": "ev:athena:q-recent", "source": SOURCE, "batches": []},
            **answers,
        }
        self.asked: list[tuple[str, object]] = []

    def call(self, tool: str, arguments: object) -> dict:
        self.asked.append((tool, arguments))
        answer = self.answers[tool]
        if isinstance(answer, Exception):
            raise answer
        return copy.deepcopy(answer)
