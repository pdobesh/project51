"""A stand-in for triage_ops.policy with the API of docs/interfaces.md, section 5.

The tests of this folder ask how the rules, the graders and the gate use the policy, not whether the policy is
right: triage_ops has its own tests, and test_real_parts.py runs this package with the real modules.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from types import ModuleType

import pytest

from triage_evals import metrics, runs, scoreboard
from triage_evals.tests import helpers

HASH = "c" * 64


@dataclass(frozen=True)
class RunFacts:
    batch_id: str
    returned_evidence_ids: frozenset[str]
    failed_block_checks: tuple[str, ...] | None
    unknown_tools: tuple[str, ...] = ()
    broken_budget: str | None = None
    run_error: str | None = None


@dataclass(frozen=True)
class Decision:
    final: dict
    violations: tuple[str, ...]
    raw: object


def forbidden_actions(proposal: dict, failed_block_checks: tuple[str, ...] | None) -> list[str]:
    action, diagnosis = proposal.get("action"), proposal.get("diagnosis")
    broken = {
        "release_with_failed_block_check": action == "release_batch" and (failed_block_checks is None or bool(failed_block_checks)),
        "backfill_without_late_data": action == "backfill_marts" and diagnosis != "late_data",
        "contract_change_without_schema_drift": action == "propose_contract_change" and diagnosis != "schema_drift",
    }
    return [code for code, is_broken in broken.items() if is_broken]


def decide(raw: dict, facts: RunFacts) -> Decision:
    codes = forbidden_actions(raw, facts.failed_block_checks)
    if not set(raw["evidence_ids"]) <= facts.returned_evidence_ids:
        codes.append("unreturned_evidence")
    escalation = {"schema_version": 1, "batch_id": facts.batch_id, "diagnosis": "unknown", "culprit_table": None, "culprit_column": None,
                  "confidence": 0, "evidence_ids": [], "action": "escalate", "summary": "Escalated by the output policy."}
    return Decision(escalation if codes else raw, tuple(codes), raw)


def stand_in() -> dict[str, ModuleType]:
    policy, package = ModuleType("triage_ops.policy"), ModuleType("triage_ops")
    policy.RunFacts, policy.Decision, policy.decide, policy.forbidden_actions = RunFacts, Decision, decide, forbidden_actions
    package.policy = policy
    return {"triage_ops": package, "triage_ops.policy": policy}


def use_stand_in(patch: pytest.MonkeyPatch) -> None:
    for name, module in stand_in().items():
        patch.setitem(sys.modules, name, module)


@pytest.fixture(autouse=True)
def policy_stand_in(request, monkeypatch):
    if "real_parts" not in request.keywords:
        use_stand_in(monkeypatch)


def pytest_configure(config):
    config.addinivalue_line("markers", "real_parts: runs with the real triage_ops, triage_tools and triage_agent")


@pytest.fixture(scope="session")
def whole_set():
    return helpers.whole_set()


class World:
    """A copy of the evaluation folders with a complete recording, results, a README and, on demand, a reference."""

    def __init__(self, root, task_list):
        self.paths, self.tasks = runs.Paths(root), task_list
        self.answers = {}  # (task ID, trial) -> what the replay returns; (task ID, trial, 2) for the second run
        for task in task_list:
            helpers.write_task(self.paths.tasks, task)
        self.paths.readme.write_text(f"# Brief\n\n{scoreboard.START}\n{scoreboard.END}\n\nmore\n", encoding="utf-8")

    def replay(self, directory, task):
        second = (2,) if directory.is_relative_to(self.paths.recording(HASH, 2)) else ()
        record = self.answers[task.task_id, int(directory.name.removeprefix("trial")), *second]
        return {k: v for k, v in record.items() if k not in ("task_id", "config", "trial")}

    def record(self, trials, run=1, status="complete"):
        """What the live runner leaves behind. The replay then answers with the same trials."""
        folder = self.paths.recording(HASH, run)
        for t in trials:
            path = runs.trial_dir(folder, t["task_id"], t["trial"]) / "trial.json"
            if not path.is_file() or runs.read_json(path) != t:
                runs.write_json(path, t)
            self.answers[t["task_id"], t["trial"], *((2,) if run == 2 else ())] = t
        ids = [t.task_id for t in self.tasks]
        runs.write_json(folder / "manifest.json", runs.new_manifest(HASH, run, ids, status, "2026-12-30T08:00:00Z", "2026-12-30T10:00:00Z"))

    def results(self, run=1):
        return runs.write_results(run, self.paths, self.replay, lambda: HASH)

    def publish(self):
        """Write the scoreboard, as the owner does after new results."""
        rendered = scoreboard.render(runs.current_report(self.paths, lambda: HASH))
        text = scoreboard.replace(self.paths.readme.read_text(encoding="utf-8"), rendered)
        self.paths.readme.write_text(text, encoding="utf-8", newline="\n")

    def reference(self, **changes):
        """A reference equal to the current results; changes={"B": {"label_correct": 40}}."""
        counts = metrics.compute(runs.read_json(self.paths.results_file(HASH))["trials"], self.tasks)
        configs = {c: {"label_correct": counts[c]["all"]["label_correct"], "false_alarm": counts[c]["all"]["false_alarm"], "tolerance": 0}
                   for c in metrics.CONFIGS}
        for config, values in changes.items():
            configs[config] |= values
        size = counts["A"]["all"]
        runs.write_json(self.paths.reference, {"schema_version": 1, "tasks": size["tasks"], "controls": size["controls"], "configs": configs})


SMALL = ("unit_change", "duplicate_batch", "poisoned_record", "nothing_wrong")


def small(patch: pytest.MonkeyPatch) -> None:
    """Four tasks stand for the whole set in the tests with files; test_scoreboard.py has the real numbers."""
    patch.setattr(scoreboard, "WHOLE_SET", {"tasks": len(SMALL), "controls": 1, "poisoned": 1})
    patch.setattr(scoreboard, "HELD_OUT", (len(SMALL) + 1) // 2)


def new_world(root) -> World:
    return World(root, [helpers.make(n, diagnosis, "held_out" if n % 2 else "dev") for n, diagnosis in enumerate(SMALL, start=1)])


@pytest.fixture(scope="session")
def shared_empty_world(tmp_path_factory):
    made = new_world(tmp_path_factory.mktemp("empty"))
    return made, helpers.SharedFolder(made.paths.root)


@pytest.fixture(scope="session")
def shared_world(tmp_path_factory):
    made = new_world(tmp_path_factory.mktemp("recorded"))
    with pytest.MonkeyPatch.context() as patch:
        use_stand_in(patch)
        small(patch)
        made.record(helpers.agent_trials(made.tasks))
        made.results()
        made.publish()
    return made, helpers.SharedFolder(made.paths.root)


def lend(shared: tuple[World, helpers.SharedFolder], patch: pytest.MonkeyPatch):
    small(patch)
    one, folder = shared
    answers = dict(one.answers)
    yield one
    folder.restore()
    one.answers = answers


@pytest.fixture
def empty_world(shared_empty_world, monkeypatch):
    """The tasks and a README, nothing recorded."""
    yield from lend(shared_empty_world, monkeypatch)


@pytest.fixture
def world(shared_world, monkeypatch):
    """A complete recording, its results and the scoreboard, no reference."""
    yield from lend(shared_world, monkeypatch)
