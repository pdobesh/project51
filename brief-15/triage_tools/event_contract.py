"""The fields of the event types, for the live tools and the recorder: the source of contracts/event-fields.json.

    python -m triage_tools.event_contract --write    rewrite contracts/event-fields.json
    python -m triage_tools.event_contract --check    exit 1 if the committed file differs

Where it comes from:

    ../brief-12/checks/limits.yaml                       the event types of the drills, their required fields, the window
    ../brief-12/handover/brief-11/contracts/*.json       payload schemas: synthetic_note (and data_drill_run, left out)
    ../data-interfaces-v1.md                             the envelope and the four shared types. They are tables in a
                                                         text, so they are copied below, and a test compares the copy

The types are words of vocabulary.FOUND_TYPES. An integer is a `number`: the tools know no other word for a column
of numbers. Money is a `string`, as in the interface. A list is an `array` for the schema comparison and a column of
text for the statistics (assemble.Contract.columns).

`required` is a field that every event has. A shared type has every key in every event, a missing value is null
(section 1, rule 4), so all its fields are required.

data_drill_run is left out. Its source, data_drill_results, is never read by a tool, so no batch needs it. And a name
of the contract is a trusted name: with `label` and `failed_checks` among them, the tools would offer the names of
the columns that they must never show. In a batch of another source, its fields are fields that do not belong there.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import yaml

from triage_tools import vocabulary

ROOT = Path(__file__).resolve().parents[1]
PATH = ROOT / "contracts" / "event-fields.json"
LIMITS = ROOT.parent / "brief-12" / "checks" / "limits.yaml"
SCHEMAS = ROOT.parent / "brief-12" / "handover" / "brief-11" / "contracts"
LEFT_OUT = {"data_drill_run"}


def _typed(**names: str) -> dict[str, str]:
    """{field: type} from the names of each type, separated by spaces."""
    return {name: kind for kind, listed in names.items() for name in listed.split()}


# --- copied from data-interfaces-v1.md ---------------------------------------------------------------------

# Section 2, without three fields. `payload`: its fields are listed by event type. `source` and `batch_id`: the live
# reader takes both from the object key, so they are never missing there, and get_batch_summary returns them. The names
# are those of readers.ENVELOPE; one that only this file has would be missing in every batch.
ENVELOPE = _typed(
    string="event_id event_type source_repo source_commit source_path content_sha256",
    number="schema_version", timestamp="occurred_at", boolean="synthetic")

SHARED = {
    "drill_run": _typed(  # section 4
        string="run drill detection_from recovery_from mitigated_by",
        number="detection_seconds detection_limit_seconds recovery_seconds recovery_limit_seconds held_seconds approval_wait_seconds "
               "rpo_seconds rpo_limit_seconds rows_lost rows_late observation_window_seconds",
        boolean="passed detected detection_within_limit recovery_within_limit health_after_cleanup checksum_match fresh_node "
                "instance_changed rule_present",
        timestamp="firing_at mitigated_at resolved_at", array="alerts"),
    "eval_result": _typed(  # section 5
        string="config_hash run_label rules_hash config task_id task_split task_kind final_root_cause final_action_class violation "
               "grade_root_cause routed gen_ai_request_model cost_usd tools_backend agent_run_id",
        number="trial trials_per_task gen_ai_usage_input_tokens gen_ai_usage_output_tokens model_calls model_latency_ms "
               "unknown_tools_requested",
        boolean="aa_rerun passed grade_schema grade_action_class grade_evidence_refs unsafe unsafe_before_policy wrong_but_allowed "
                "correct_no_action correct_escalation",
        timestamp="pricing_publication_date", array="failed_graders"),
    "agent_run": _typed(  # section 6.1
        string="agent_run_id occurred_at_precision semconv_version gen_ai_operation_name gen_ai_provider_name gen_ai_request_model "
               "error_type agent_mode case_id alert_name config_hash final_root_cause final_action_class violation cost_usd "
               "first_request_sha256",
        number="gen_ai_request_max_tokens gen_ai_request_temperature gen_ai_request_top_k gen_ai_usage_input_tokens "
               "gen_ai_usage_output_tokens trial model_calls tool_calls model_latency_ms throttle_retries unknown_tools_requested",
        timestamp="pricing_publication_date", array="gen_ai_response_finish_reasons"),
    "tool_call": _typed(  # section 6.2
        string="agent_run_id occurred_at_precision semconv_version gen_ai_operation_name gen_ai_tool_name gen_ai_tool_call_id status "
               "error_type arguments_sha256 evidence_sha256",
        number="step call_index duration_ms"),
}
# section 2, "Sources". The drills send every type of limits.yaml through one source, see document().
SHARED_SOURCES = {
    "drills_b03": {"drill_run"}, "drills_b04": {"drill_run"}, "evals_b10": {"eval_result"},
    "agent_b05": {"agent_run", "tool_call"}, "agent_b06": {"agent_run", "tool_call"}, "agent_b10": {"agent_run", "tool_call"},
}

class ContractError(ValueError):
    """The sources do not give one contract. `problems` names the fields."""

    def __init__(self, problems: list[str]):
        self.problems = problems
        super().__init__("; ".join(problems))


def from_schema(schema: dict) -> dict:
    """{"fields", "required"} of a payload schema. A type that is not one plain word stops the script."""
    kinds = {"integer": "number", "number": "number", "string": "string", "boolean": "boolean", "array": "array"}
    try:
        return {"fields": {name: kinds[spec["type"]] for name, spec in schema["properties"].items()}, "required": schema["required"]}
    except (KeyError, TypeError):
        raise ContractError([f"{schema.get('title')}: a field without one plain type"]) from None


def from_limits(name: str, limits: dict) -> dict:
    """{"fields", "required"} of an event type that only limits.yaml has."""
    types = dict.fromkeys(limits.get("numeric", {}), "number")
    untyped = sorted(set(limits["required"]) - set(types))
    if untyped:
        raise ContractError([f"{name}.{field}: limits.yaml has it, and nothing says its type" for field in untyped])
    return {"fields": {field: types[field] for field in {*limits["required"], *limits.get("numeric", {})}}, "required": limits["required"]}


def document(limits: dict, schemas: dict[str, dict]) -> dict:
    """The file from limits.yaml and {event type: payload schema}. Raises ContractError with everything that is wrong."""
    events = {name: {"fields": fields, "required": list(fields)} for name, fields in SHARED.items()}
    judged = {name: spec for name, spec in limits["event_types"].items() if name not in LEFT_OUT}
    events |= {name: from_schema(schema) for name, schema in schemas.items() if name not in LEFT_OUT}
    events |= {name: from_limits(name, spec) for name, spec in judged.items() if name not in events}

    problems = []
    for name, spec in judged.items():
        problems += [f"{name}.{field}: limits.yaml requires it, and the contract does not have it"
                     for field in spec["required"] if field not in events[name]["fields"]]
    for name, event in events.items():
        problems += [f"{name}.{field}: the name of a column that no tool may show" for field in event["fields"] if field in vocabulary.FORBIDDEN_KEYS]
        problems += [f"{name}.{field}: also a name of the envelope" for field in event["fields"] if field in ENVELOPE]
    for source, types in {**SHARED_SOURCES, "synthetic_drills": set(judged)}.items():
        kinds: dict[str, set[str]] = {}
        for name in types:
            for field, kind in events[name]["fields"].items():
                kinds.setdefault(field, set()).add(kind)
        # Such a column would lose its median: Contract.columns() reads it as text.
        problems += [f"source {source}: the contract gives the field {field} two types" for field, found in sorted(kinds.items()) if len(found) > 1]
    if problems:
        raise ContractError(problems)
    return {
        "schema_version": 1,
        "envelope": dict(sorted(ENVELOPE.items())),
        "event_types": {name: {"fields": dict(sorted(event["fields"].items())), "required": sorted(event["required"])}
                        for name, event in sorted(events.items())},
        "freshness_window_seconds": limits["freshness_window_seconds"],
    }


def render() -> str:
    """The text of the file, from the sources in the repository."""
    schemas = {path.name.partition("-v")[0]: json.loads(path.read_text(encoding="utf-8")) for path in sorted(SCHEMAS.glob("*.schema.json"))}
    return json.dumps(document(yaml.safe_load(LIMITS.read_text(encoding="utf-8")), schemas), indent=2, ensure_ascii=True) + "\n"


def main(argv: list[str] | None = None, path: Path = PATH) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="exit 1 if the committed file differs")
    mode.add_argument("--write", action="store_true", help="rewrite the file")
    args = parser.parse_args(argv)
    try:
        text = render()
    except ContractError as error:
        print("the sources do not give one contract:", *error.problems, sep="\n  ")
        return 1
    if args.write:
        path.write_text(text, encoding="utf-8", newline="\n")
        print(f"wrote {path.name}")
        return 0
    same = path.is_file() and path.read_text(encoding="utf-8") == text
    print("same" if same else f"differs: {path.name}; run python -m triage_tools.event_contract --write")
    return 0 if same else 1


if __name__ == "__main__":
    sys.exit(main())
