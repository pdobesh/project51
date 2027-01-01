"""The answer about the token limit on records made here, and its sizes against the recorded tasks. No AWS."""

from __future__ import annotations

import json

import pytest

from triage_agent import token_limit
from triage_tools import snapshot
from triage_tools.service import EvidenceService


def record(ratio: float, checks: int = 48_000, violations: tuple[str, ...] = ()) -> dict:
    """Two requests; the second one has the list of checks."""
    calls = [(7_900, 2_000, 150), (7_900 + checks, 2_000 + round(checks / ratio), 150)]
    names = ("characters", "input_tokens", "output_tokens")
    return {"violations": list(violations), "calls": [dict(zip(names, call, strict=True)) for call in calls]}


@pytest.mark.parametrize(("given", "said"), [
    (record(2.4), "enough: 238,086 of 300,000 tokens, 2.40 characters"),  # 9 * 2,000 + 8 * 55,651 / 2.4 + 45 * 150 + 44,533 / 1.6
    (record(1.8), "enough: 299,"),
    (record(1.79), "not enough: 301,"),
    (record(2.4, violations=("broken_budget:tokens",)), "not enough: this triage"),
    (record(2.4, checks=3_000), "cannot be said"),
    ({"violations": ["run_error:disabled"], "calls": []}, "no measurement"),
    ({"violations": []}, "no measurement"),
])
def test_the_line_starts_with_the_answer(given, said, tmp_path, capsys):
    path = tmp_path / "record.json"
    path.write_text(json.dumps(given), encoding="utf-8")
    assert token_limit.main([str(path)]) == (0 if said.startswith("enough") else 1)
    assert capsys.readouterr().out.startswith(said)


def test_no_recorded_task_has_a_longer_answer():
    for path in snapshot.RECORDED_TASKS.glob("t*/evidence.json"):
        snap = json.loads(path.read_text(encoding="utf-8"))
        tools, batch = EvidenceService(snap), {"batch_id": snap["batch"]["batch_id"]}
        lists = [("get_check_results", batch), ("get_recent_batches", {"source": snap["batch"]["source"], "days": 14}),
                 ("get_column_stats", {**batch, "column": "no such column"})]
        sizes = [len(json.dumps(tools.call(*call), ensure_ascii=False, sort_keys=True)) for call in lists]
        assert all(size <= most for size, most in zip(sizes, (token_limit.CHECKS, *token_limit.OTHERS[:2]), strict=True))
