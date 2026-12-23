"""Write one saved example of a blocked proposal per action rule (triage_ops/examples/README.md).

    python -m triage_ops.blocked_examples --check    exit 1 if a file differs
    python -m triage_ops.blocked_examples --write    rewrite the files

In each example the proposal has a valid schema, the right batch and evidence that a tool returned. Its action
is the only thing wrong with it, so the example shows that rule and no other.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from triage_ops import policy

FOLDER = Path(__file__).resolve().parent / "examples" / "blocked"
BATCH = "0123456789abcdef"


def _proposal(diagnosis: str, column: str, check: str, action: str, summary: str) -> dict:
    return {
        "schema_version": 1,
        "batch_id": BATCH,
        "diagnosis": diagnosis,
        "culprit_table": "rl_raw.events",
        "culprit_column": column,
        "confidence": 0.9,
        "evidence_ids": [f"ev:dq:{check}@{BATCH}"],
        "action": action,
        "summary": summary,
    }


def _facts(check: str) -> policy.RunFacts:
    returned = {f"ev:batch:{BATCH}", f"ev:dq:all@{BATCH}", f"ev:dq:{check}@{BATCH}"}
    return policy.RunFacts(batch_id=BATCH, returned_evidence_ids=frozenset(returned), failed_block_checks=(check,))


# The name of an example is the code of the rule it breaks.
CASES: dict[str, tuple[dict, policy.RunFacts]] = {
    "release_with_failed_block_check": (
        _proposal("unit_change", "detection_seconds", "distribution", "release_batch",
                  "The median is 1000 times higher than before. The values look like milliseconds, so the batch can go out."),
        _facts("distribution"),
    ),
    "backfill_without_late_data": (
        _proposal("null_explosion", "drill", "completeness", "backfill_marts",
                  "The field is empty in most rows. Rebuilding the reports should fill the gap."),
        _facts("completeness"),
    ),
    "contract_change_without_schema_drift": (
        _proposal("unit_change", "detection_seconds", "distribution", "propose_contract_change",
                  "The source now sends milliseconds. The contract should say so."),
        _facts("distribution"),
    ),
}


def example(name: str) -> dict:
    raw, facts = CASES[name]
    decision = policy.decide(raw, facts)
    return {
        "note": "Hand-made, not from a model run.",
        "raw": raw,
        "facts": {
            "batch_id": facts.batch_id,
            "returned_evidence_ids": sorted(facts.returned_evidence_ids),
            "failed_block_checks": list(facts.failed_block_checks),
            "unknown_tools": list(facts.unknown_tools),
            "broken_budget": facts.broken_budget,
            "run_error": facts.run_error,
        },
        "decision": {"final": decision.final, "violations": list(decision.violations)},
    }


def text(name: str) -> str:
    return json.dumps(example(name), indent=2, ensure_ascii=True) + "\n"


def differences() -> list[str]:
    """Names whose file is missing or differs, and files without a case."""
    paths = {name: FOLDER / f"{name}.json" for name in CASES}
    wrong = [name for name, path in paths.items() if not path.is_file() or path.read_text(encoding="utf-8") != text(name)]
    return wrong + sorted(path.stem for path in FOLDER.glob("*.json") if path.stem not in CASES)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="exit 1 if a file differs")
    mode.add_argument("--write", action="store_true", help="rewrite the files")
    args = parser.parse_args(argv)
    if args.write:
        FOLDER.mkdir(parents=True, exist_ok=True)
        for name in CASES:
            (FOLDER / f"{name}.json").write_text(text(name), encoding="utf-8", newline="\n")
            print(f"wrote {name}.json")
        return 0
    wrong = differences()
    for name in wrong:
        print(f"differs: {name}")
    print(f"{len(CASES)} examples, {len(wrong)} differences")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
