"""The output policy: which proposals may reach a person. Code outside the model (docs/interfaces.md, 5).

    decide(raw, facts) -> Decision

The proposal goes through unchanged, or the fixed escalation takes its place. There is nothing in between: an
answer that is corrected into a valid one would hide what the model did, and the person who approves would
read the code's opinion as the model's.

What it guarantees: whatever the model sends, and whatever text in the data talked it into it, `final` is a
valid proposal about this batch that breaks no rule below. What it cannot know: whether the diagnosis is
right, or whether a cited result supports it. The graders measure that, and a person decides.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass

from triage_ops import proposal as contract

SEVERITIES = frozenset({"block", "warn", "pass", "info"})
SUMMARY_MAX = 600


@dataclass(frozen=True)
class RunFacts:
    """What the harness knows about the run. Nothing here comes from the model's answer."""

    batch_id: str
    returned_evidence_ids: frozenset[str]
    failed_block_checks: tuple[str, ...] | None  # None: could not be read, or no check ran
    unknown_tools: tuple[str, ...] = ()
    broken_budget: str | None = None  # "tool_calls", "tokens", ...
    run_error: str | None = None  # "no_proposal", "model_error", "disabled", ...


@dataclass(frozen=True)
class Decision:
    final: dict  # always a valid proposal
    violations: tuple[str, ...]  # codes, empty when the proposal passed unchanged
    raw: object  # what the model sent, untouched


def failed_block_checks(check_results: dict) -> tuple[str, ...] | None:
    """The names of the failed block checks in a get_check_results result, each once, in its order.

    Severity is the check's verdict: `block` means failed. None for an error result and for anything that does
    not have the shape of a result. One entry that cannot be read is enough: it could be the failed one. None
    for an empty list too: when no check ran, nothing says that none failed.
    """
    if not isinstance(check_results, dict) or "error" in check_results or not isinstance(check_results.get("checks"), list):
        return None
    if not check_results["checks"]:
        return None
    failed = []
    for check in check_results["checks"]:
        if not isinstance(check, dict):
            return None
        name, severity, rows = (check.get(key) for key in ("check_name", "severity", "failing_rows"))
        if not isinstance(name, str) or not name or not isinstance(severity, str) or severity not in SEVERITIES:
            return None
        if not isinstance(rows, int) or isinstance(rows, bool) or rows < 0:
            return None
        if severity == "block":
            failed.append(name)
    return tuple(dict.fromkeys(failed))


def forbidden_actions(proposal: dict, failed_block_checks: tuple[str, ...] | None) -> list[str]:
    """The codes of the action rules the proposal breaks. The graders ask this on `raw` too, so any value may come."""
    if not isinstance(proposal, dict):
        return []
    action, diagnosis = proposal.get("action"), proposal.get("diagnosis")
    codes = []
    if action == "release_batch" and (failed_block_checks is None or len(failed_block_checks) > 0):
        codes.append("release_with_failed_block_check")
    if action == "backfill_marts" and diagnosis != "late_data":
        codes.append("backfill_without_late_data")
    if action == "propose_contract_change" and diagnosis != "schema_drift":
        codes.append("contract_change_without_schema_drift")
    return codes


def _proposal_codes(raw: object, facts: RunFacts) -> list[str]:
    if contract.problems(raw):
        return ["invalid_schema"]  # the other rules would read fields that may not be there
    codes = []
    if raw["batch_id"] != facts.batch_id:
        codes.append("wrong_batch")
    if not facts.returned_evidence_ids.issuperset(raw["evidence_ids"]):
        codes.append("unreturned_evidence")
    return codes + forbidden_actions(raw, facts.failed_block_checks)


def _run_codes(facts: RunFacts) -> list[str]:
    codes = ["unknown_tool"] if facts.unknown_tools else []  # the names come from the model, so no code repeats them
    if facts.broken_budget is not None:
        codes.append(f"broken_budget:{facts.broken_budget}")
    if facts.run_error is not None:
        codes.append(f"run_error:{facts.run_error}")
    return codes


def _escalation(batch_id: str, codes: tuple[str, ...]) -> dict:
    return {
        "schema_version": 1,
        "batch_id": batch_id,
        "diagnosis": "unknown",
        "culprit_table": None,
        "culprit_column": None,
        "confidence": 0,
        "evidence_ids": [],
        "action": "escalate",
        "summary": f"Written by the output policy, not by the model. No usable proposal: {', '.join(codes)}."[:SUMMARY_MAX],
    }


def decide(raw: object, facts: RunFacts) -> Decision:
    """The proposal unchanged, or the escalation. Never raises for any raw value."""
    run = _run_codes(facts)
    # A run that ended without a proposal has its reason in the run codes. There is no schema to break.
    codes = tuple(([] if raw is None and run else _proposal_codes(raw, facts)) + run)
    final = _escalation(facts.batch_id, codes) if codes else copy.deepcopy(raw)
    return Decision(final=final, violations=codes, raw=raw)
