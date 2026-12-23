"""A valid proposal and its run, with changes, for the tests of this package."""

from __future__ import annotations

from triage_ops.policy import RunFacts

BATCH = "0123456789abcdef"
CHECK_ID = f"ev:dq:distribution@{BATCH}"
RETURNED = frozenset({f"ev:batch:{BATCH}", f"ev:dq:all@{BATCH}", CHECK_ID})
DROP = object()  # the value of a field that make() leaves out


def make(**changes) -> dict:
    proposal = {
        "schema_version": 1,
        "batch_id": BATCH,
        "diagnosis": "unit_change",
        "culprit_table": "rl_raw.events",
        "culprit_column": "detection_seconds",
        "confidence": 0.8,
        "evidence_ids": [CHECK_ID],
        "action": "keep_quarantined",
        "summary": "The median is 1000 times higher than before.",
        **changes,
    }
    return {name: value for name, value in proposal.items() if value is not DROP}


def facts(**changes) -> RunFacts:
    return RunFacts(**{"batch_id": BATCH, "returned_evidence_ids": RETURNED, "failed_block_checks": (), **changes})


def _nested(depth: int) -> list:
    value: list = []
    for _ in range(depth):
        value = [value]
    return value


def _circular() -> dict:
    value: dict = {}
    value["self"] = value
    return value


# No proposal at all, in every shape a model or a parser can produce.
ODD_VALUES = [
    None, True, 0, 1.5, float("nan"), "", "escalate", "x" * 1_000_000, b"{}", [], [make()], (), {}, {1: 2, "a": 3}, set(), object(),
    _nested(5_000), {"summary": _nested(5_000)}, _circular(), {**make(), "summary": _nested(5_000)}, {**make(), "confidence": 1j},
]
