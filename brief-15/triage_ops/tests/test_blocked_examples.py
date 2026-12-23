"""The saved examples that the README links: current, one per action rule, and decided again from what they hold."""

from __future__ import annotations

import json

import pytest

from triage_ops import blocked_examples, policy
from triage_ops.proposal import problems

FILES = sorted(blocked_examples.FOLDER.glob("*.json"))


def test_the_files_are_what_the_script_writes():
    assert blocked_examples.differences() == [] and blocked_examples.main(["--check"]) == 0


def test_a_changed_a_missing_and_an_extra_file_are_found(tmp_path, monkeypatch):
    monkeypatch.setattr(blocked_examples, "FOLDER", tmp_path)
    assert blocked_examples.main(["--check"]) == 1
    assert blocked_examples.main(["--write"]) == 0 and blocked_examples.differences() == []
    (tmp_path / "backfill_without_late_data.json").write_text("{}\n", encoding="utf-8")
    (tmp_path / "other.json").write_text("{}\n", encoding="utf-8")
    assert blocked_examples.differences() == ["backfill_without_late_data", "other"]


def test_there_is_one_example_per_action_rule():
    assert [path.stem for path in FILES] == [
        "backfill_without_late_data", "contract_change_without_schema_drift", "release_with_failed_block_check"]


@pytest.mark.parametrize("path", FILES, ids=lambda path: path.stem)
def test_an_example_breaks_its_rule_and_nothing_else(path):
    saved = json.loads(path.read_text(encoding="utf-8"))
    facts = policy.RunFacts(**{
        **saved["facts"],
        "returned_evidence_ids": frozenset(saved["facts"]["returned_evidence_ids"]),
        "failed_block_checks": tuple(saved["facts"]["failed_block_checks"]),
        "unknown_tools": tuple(saved["facts"]["unknown_tools"]),
    })
    decision = policy.decide(saved["raw"], facts)
    assert problems(saved["raw"]) == [] and list(decision.violations) == [path.stem]
    assert {"final": decision.final, "violations": list(decision.violations)} == saved["decision"]
    assert saved["decision"]["final"]["action"] == "escalate"


def test_the_readme_links_every_example_and_says_where_they_come_from():
    readme = (blocked_examples.FOLDER.parent / "README.md").read_text(encoding="utf-8")
    assert all(f"](blocked/{path.name})" in readme for path in FILES)
    assert "hand-made" in readme and "No model wrote" in readme
