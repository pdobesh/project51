"""Is max_tokens of limits.yaml enough for real batches? Told by one live triage, before the paid runs (docs/runbook.md, step 8).

    python -m triage_agent.token_limit RECORD      offline; prints one line; exit code 0 only when the limit is enough

RECORD is the file that `triage_agent.ask --out` wrote. The line starts with the answer:
    enough           the longest investigation in which every call brings something new fits into the limit
    not enough       it does not fit, or this triage itself ended at the limit
    cannot be said   the model never read the list of checks, so nobody knows how many characters of it make one token
    no measurement   the model was not called, or the record has no `calls`: this triage does not count

Every request sends the whole conversation again, so the investigation is longest when the longest answer comes first: the list
of checks, then one call at a time the recent batches, the names of all columns and five columns, then the proposal.
"""

from __future__ import annotations

import argparse
import itertools
import json
import sys
from pathlib import Path

from triage_agent import data_triage

# The longest answers of the tools in the 43 recorded tasks, in characters. A test compares them with the tasks.
CHECKS = 55_651
OTHERS = (3_355, 1_798, 684, 684, 684, 684, 684)
OTHERS_RATIO = 1.6  # characters per token, the least that Nova Lite counted for a tool result in Brief 6
HAS_CHECKS = 20_000  # a request that grew by more characters than this got the list of checks


def characters(request: dict) -> int:
    """How much the model reads in one request: the system prompt, the tools, each text, and a tool result as plain text."""
    total = len(request["system"][0]["text"]) + len(json.dumps(request["toolConfig"], ensure_ascii=False))
    for block in (block for message in request["messages"] for block in message["content"]):
        if "text" in block:
            total += len(block["text"])
        elif "toolResult" in block:
            total += len(block["toolResult"]["content"][0]["text"])
        else:
            total += len(json.dumps(block, ensure_ascii=False))
    return total


class Measured:
    """The model client, and in `calls` the size of every request beside the tokens that AWS counted. Numbers only."""

    def __init__(self, client):
        self._client, self.calls = client, []

    def converse(self, request: dict):
        call = self._client.converse(request)
        usage = call.response.get("usage", {})
        self.calls.append({"characters": characters(request),
                           "input_tokens": usage.get("inputTokens", 0), "output_tokens": usage.get("outputTokens", 0)})
        return call


def answer(record: dict, limit: int) -> str:
    calls = [call for call in record.get("calls", []) if call["input_tokens"]]  # an error of the model has no tokens
    if not calls:
        return "no measurement: the model was not called, or the record has no sizes"
    if "broken_budget:tokens" in record["violations"]:
        return f"not enough: this triage itself ended at the limit of {limit:,} tokens"
    steps = [(new["characters"] - old["characters"], new["input_tokens"] - old["input_tokens"]) for old, new in itertools.pairwise(calls)]
    lists = [(size, tokens) for size, tokens in steps if size > HAS_CHECKS and tokens > 0]
    if not lists:
        return "cannot be said: the model never read the list of checks"
    ratio = sum(size for size, _ in lists) / sum(tokens for _, tokens in lists)
    turns = len(OTHERS) + 2  # the list of checks and the proposal
    words = sum(call["output_tokens"] for call in calls) / len(calls)  # what the model writes in one turn is sent again too
    need = turns * calls[0]["input_tokens"] + (turns - 1) * CHECKS / ratio + words * sum(range(1, turns + 1))
    need += sum(size * times for size, times in zip(OTHERS, range(turns - 2, 0, -1), strict=True)) / OTHERS_RATIO
    return f"{'enough' if need <= limit else 'not enough'}: {need:,.0f} of {limit:,} tokens, {ratio:.2f} characters per token in the list of checks"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("record", type=Path)
    said = answer(json.loads(parser.parse_args(argv).record.read_text(encoding="utf-8")), data_triage.limits()["max_tokens"])
    print(said)
    return 0 if said.startswith("enough") else 1


if __name__ == "__main__":
    sys.exit(main())
