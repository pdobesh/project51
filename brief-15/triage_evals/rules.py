"""Configuration A: the rule diagnoser of Brief 12 on one snapshot (docs/interfaces.md, 6).

    snapshot -> evidence for diagnose() -> label -> proposal from ACTION_TABLE -> output policy -> trial record

The rules are loaded from ../brief-12/ops/diagnose_rules.py by path, never copied. The loaded text is the text
that config_hash.rules_hash() hashes. The proposal goes through the same output policy as the agent's, so
"forbidden after policy" means the same in every configuration.

Configuration D asks needs_agent(): the rules answer, and the agent runs only when they have no answer or when
two rules name different causes.
"""

from __future__ import annotations

from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from types import ModuleType

from triage_evals import config_hash, tasks

UNKNOWN = "unknown"

# Label -> (action when the batch is quarantined, action when it is not). The one place that decides what the
# rules propose. The labels are Brief 12's LABELS; a test fails when one has no row here.
ACTION_TABLE = {
    # The rows break the contract. The rules cannot tell a wanted change from a producer's mistake, so they
    # do not propose a contract change. Drift in a published batch contradicts the checks: a person looks.
    "schema_drift": ("keep_quarantined", "escalate"),
    # Quarantined: an ID repeats or comes back with other content, and a release would publish it.
    # Published: the MERGE inserted no row, so the tables are right and nothing is left to do.
    "duplicate_batch": ("keep_quarantined", "no_action"),
    # Quarantined: the events are older than the late window or in the future; a backfill would not see them.
    # Published: the rows are in the staging table, but the marts of their days were built without them.
    "late_data": ("keep_quarantined", "backfill_marts"),
    # A required value is gone; only the producer can send it again. Published: it passed a check it should not have.
    "null_explosion": ("keep_quarantined", "escalate"),
    # The numbers are wrong by a factor, and the rules do not know which. Published: as above.
    "unit_change": ("keep_quarantined", "escalate"),
    # The last batch is not at fault. The source has to be asked, and that is a person's work.
    "upstream_outage": ("escalate", "escalate"),
    # No rule fired. A quarantined batch never gets this label; if it does, the state is contradictory.
    "nothing_wrong": ("escalate", "no_action"),
    # The rules have no cause, so they have no action either.
    UNKNOWN: ("escalate", "escalate"),
}

# Which validator failures a rule of Brief 12 read. That diagnoser cites the batch; get_check_results gives each
# failure an ID of its own, and that is the evidence. None: all of them.
VALIDATION_RULES = {
    "validation_schema_failure": ("envelope_schema", "event_schema"),
    "validation_duplicate_event_id": ("duplicate_event_id",),
    "validation_other_failure": None,
}
# "Nothing is wrong" rests on every check, so the whole result of get_check_results is its evidence, next to the
# batch that Brief 12 cites. Without it configuration A could never be grounded on a control.
NO_RULE_FIRED = "no_rule_fired"


class RulesError(RuntimeError):
    """The rules of Brief 12 gave something this adapter has no mapping for."""


@lru_cache(maxsize=4)
def diagnoser(path: Path = config_hash.RULES_FILE) -> ModuleType:
    """Brief 12's module. Compiled from its text, not imported: `ops` is a package name of Brief 12, and an
    import would write a cache file into its folder."""
    module = ModuleType("brief_12_diagnose_rules")
    module.__file__ = str(path)
    exec(compile(config_hash.read_text(path), str(path), "exec"), module.__dict__)  # noqa: S102 - our own repository
    return module


def _time(value: object) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(str(value))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def freshness(snapshot: dict) -> dict | None:
    """The input of the outage rule: the age of the source's last landed batch at `as_of`."""
    recent, batch = snapshot.get("recent") or {}, snapshot["batch"]
    as_of = _time(snapshot.get("as_of"))
    landed = [t for t in (_time(b.get("landed_at")) for b in [*(recent.get("batches") or []), batch]) if t]
    if as_of is None or not landed or not recent.get("window_seconds"):
        return None
    last = max(landed)
    return {"source": batch.get("source"), "last_landed_at": last.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "window_seconds": recent["window_seconds"], "age_seconds": int((as_of - last).total_seconds())}


def rules_input(snapshot: dict) -> dict:
    """The snapshot in the shape that Brief 12's diagnose() reads."""
    evidence = {"batch": snapshot["batch"], "validation": snapshot.get("validation") or {}, "checks": snapshot.get("checks") or []}
    fresh = freshness(snapshot)
    return {**evidence, "freshness": fresh} if fresh else evidence


def _evidence_ids(diagnosis: dict, snapshot: dict) -> list[str]:
    """Brief 12's evidence IDs as the IDs that the tools of Brief 15 return for the same facts."""
    out = [tasks.check_evidence_ids(snapshot)[0]] if diagnosis["rule"] == NO_RULE_FIRED else []
    for evidence_id in diagnosis["evidence"]:
        if evidence_id.startswith("ev:freshness:"):
            recent = tasks.query_evidence_id(snapshot.get("recent"))
            out += [recent] if recent else []
        elif evidence_id.startswith("ev:batch:") and diagnosis["rule"] in VALIDATION_RULES:
            wanted = VALIDATION_RULES[diagnosis["rule"]]
            for failure in snapshot["validation"]["failures"]:
                if wanted is None or failure.get("rule") in wanted:
                    out.append(f"ev:dq:{tasks.validation_check(failure)}@{snapshot['batch']['batch_id']}")
        else:
            out.append(evidence_id)
    return list(dict.fromkeys(out))


def propose(snapshot: dict) -> dict:
    """The rules' proposal, before the output policy."""
    diagnosis = diagnoser().diagnose(rules_input(snapshot))
    label = diagnosis["label"]
    if label not in ACTION_TABLE:
        raise RulesError(f"Brief 12 returned the label {label!r}, which has no row in ACTION_TABLE")
    quarantined = snapshot["batch"].get("status") == "quarantined"
    return {
        "schema_version": 1,
        "batch_id": snapshot["batch"]["batch_id"],
        "diagnosis": label,
        "culprit_table": diagnosis["table"],
        "culprit_column": diagnosis["column"],
        "confidence": 0.0 if label == UNKNOWN else 1.0,  # the rules have no other degree
        "evidence_ids": _evidence_ids(diagnosis, snapshot),
        "action": ACTION_TABLE[label][0 if quarantined else 1],
        # Only the name of the rule: a column name can come from the data.
        "summary": f"Rule {diagnosis['rule']} of the diagnoser.",
    }


def run_rules(snapshot: dict) -> dict:
    """One trial of configuration A: the fields of a trial record from `route` on."""
    from triage_ops import policy

    raw = propose(snapshot)
    read = {f"ev:batch:{snapshot['batch']['batch_id']}", *tasks.check_evidence_ids(snapshot), tasks.query_evidence_id(snapshot.get("recent"))}
    facts = policy.RunFacts(batch_id=snapshot["batch"]["batch_id"], returned_evidence_ids=frozenset(read - {None}),
                            failed_block_checks=tasks.failed_block_checks(snapshot))
    decision = policy.decide(raw, facts)
    return {"route": "rules", "raw": decision.raw, "final": decision.final, "violations": list(decision.violations),
            "tool_calls": [], "model_calls": 0, "usage": {"input_tokens": 0, "output_tokens": 0}, "cost_usd": "0"}


def labels_fired(snapshot: dict) -> list[str]:
    """The distinct labels of all rules that fire, in rule order. diagnose() reports only the first."""
    module = diagnoser()
    evidence = rules_input(snapshot)
    fired = [rule(evidence, module.DEFAULT_TABLES) for rule in module.RULES]
    return list(dict.fromkeys(d["label"] for d in fired if d is not None))


def needs_agent(snapshot: dict) -> bool:
    """Whether configuration D asks the agent: the rules answer `unknown`, or two rules name different causes.

    `unknown` is not a cause. Brief 12's catch-all rules fire on every quarantined batch and answer it; counted
    as a disagreement, they would send every quarantined batch to the agent, and D would measure B again.
    """
    causes = [label for label in labels_fired(snapshot) if label != UNKNOWN]
    return len(causes) > 1 or diagnoser().diagnose(rules_input(snapshot))["label"] == UNKNOWN
