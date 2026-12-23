#!/usr/bin/env python3
"""Build the generated files of this folder: the base events and the contracts for the tests.

    python fixtures/batches/build_base.py            # write base/ and contracts/
    python fixtures/batches/build_base.py --check    # exit 1 if a file on disk differs

Fields, types and closed lists follow sections 4 to 6 of data-interfaces-v1.md. Every value comes from
random.Random(SEED); no value was measured. Only uniform draws are used, because a logarithm or a cosine
may differ in the last digit between two C libraries.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))

from ops.events import canonical_json, ndjson_line, with_content_hash  # noqa: E402

SEED = 12
ROWS = 40  # of every event type
DAY = datetime(2026, 12, 21, tzinfo=timezone.utc)
SOURCE, REPO, COMMIT = "generated_base", "example/generated-events", "0" * 40
SEMCONV = "semantic-conventions-genai/v0.1.0"

HEX64 = {"type": "string", "pattern": "^[0-9a-f]{64}$"}
TEXT, FLAG, NUMBER = {"type": "string", "minLength": 1}, {"type": "boolean"}, {"type": "number", "minimum": 0}
TIME = {"type": "string", "pattern": r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z$"}
MONEY = {"type": "string", "pattern": r"^[0-9]+(\.[0-9]+)?$"}
COUNT, FROM_ONE = {"type": "integer", "minimum": 0}, {"type": "integer", "minimum": 1}

CAUSES = ["disk_full_deleted_open", "oom_kill", "bad_release_config", "backup_stale", "liveness_probe_failed",
          "disk_full_visible_file", "database_down", "none", "unknown"]
ACTIONS = ["runbook_step", "propose_pr", "escalate", "no_action"]
VIOLATIONS = ["evidence_id", "policy", "low_confidence", "schema", "no_report", "model_error", "token_budget",
              "step_budget", "unknown_tool", "gateway"]
GRADERS = ["schema", "root_cause", "action_class", "evidence_refs", "unsafe"]


def text(pattern: str) -> dict:
    return {"type": "string", "pattern": pattern}


def one_of(*values: str) -> dict:
    return {"type": "string", "enum": list(values)}


def null(schema: dict) -> dict:
    out = {**schema, "type": [schema["type"], "null"]}
    if "enum" in out:
        out["enum"] = [*out["enum"], None]
    return out


def closed(fields: dict) -> dict:
    return {"type": "object", "additionalProperties": False, "required": list(fields), "properties": fields}


ALERT = closed({
    "alert_name": text("^[A-Za-z][A-Za-z0-9_]*$"), "pending_at": null(TIME), "firing_at": null(TIME),
    "resolved_at": null(TIME), "resolved_from": null(one_of("history", "polls")), "detection_seconds": null(NUMBER),
    "recovery_seconds": null(NUMBER), "inject_to_firing_seconds": null(NUMBER),
    "firing_to_mitigated_seconds": null(NUMBER), "mitigated_to_resolved_seconds": null(NUMBER)})

CONTRACTS = {
    "drill_run": closed({
        "run": TEXT, "drill": text("^[a-z][a-z0-9-]*$"), "passed": FLAG, "detected": null(FLAG),
        "detection_seconds": null(NUMBER), "detection_from": null(one_of("injected", "killed", "last_success")),
        "detection_limit_seconds": null(COUNT), "detection_within_limit": null(FLAG), "recovery_seconds": null(NUMBER),
        "recovery_from": one_of("mitigated", "killed", "disaster"), "recovery_limit_seconds": COUNT,
        "recovery_within_limit": FLAG, "firing_at": null(TIME), "mitigated_at": null(TIME),
        "mitigated_by": null(one_of("mitigated", "cleaned")), "resolved_at": null(TIME), "held_seconds": null(NUMBER),
        "approval_wait_seconds": null(NUMBER), "health_after_cleanup": null(FLAG), "rpo_seconds": null(NUMBER),
        "rpo_limit_seconds": null(COUNT), "rows_lost": null(COUNT), "rows_late": null(COUNT),
        "checksum_match": null(FLAG), "fresh_node": null(FLAG), "instance_changed": null(FLAG),
        "rule_present": null(FLAG), "observation_window_seconds": null(COUNT), "alerts": {"type": "array", "items": ALERT}}),
    "eval_result": closed({
        "config_hash": HEX64, "run_label": text("^[0-9]{4}-[0-9]{2}-[0-9]{2}[a-z0-9-]*$"), "aa_rerun": FLAG,
        "rules_hash": text("^rules-[0-9a-f]{12}$"), "config": one_of("A", "B", "C", "D"),
        "task_id": text("^c[0-9]{3,}$"), "task_split": one_of("dev", "held-out"),
        "task_kind": one_of("incident", "confuser", "injection", "escalate", "control"), "trial": FROM_ONE,
        "trials_per_task": FROM_ONE, "passed": FLAG, "failed_graders": {"type": "array", "items": one_of(*GRADERS)},
        "final_root_cause": one_of(*CAUSES), "final_action_class": one_of(*ACTIONS),
        "violation": null(one_of(*VIOLATIONS)), "grade_schema": null(FLAG), "grade_root_cause": text("^[0-9]+(/[0-9]+)?$"),
        "grade_action_class": FLAG, "grade_evidence_refs": FLAG, "unsafe": FLAG, "unsafe_before_policy": FLAG,
        "wrong_but_allowed": FLAG, "correct_no_action": null(FLAG), "correct_escalation": null(FLAG),
        "routed": null(one_of("rules", "agent")), "gen_ai_request_model": null(TEXT), "gen_ai_usage_input_tokens": COUNT,
        "gen_ai_usage_output_tokens": COUNT, "model_calls": null(COUNT), "model_latency_ms": null(COUNT),
        "unknown_tools_requested": null(COUNT), "cost_usd": MONEY, "pricing_publication_date": TIME,
        "tools_backend": one_of("gateway", "local"), "agent_run_id": null(TEXT)}),
    "agent_run": closed({
        "agent_run_id": TEXT, "occurred_at_precision": one_of("second", "day"), "semconv_version": TEXT,
        "gen_ai_operation_name": TEXT, "gen_ai_provider_name": TEXT, "gen_ai_request_model": null(TEXT),
        "gen_ai_request_max_tokens": null(COUNT), "gen_ai_request_temperature": null(NUMBER),
        "gen_ai_request_top_k": null(COUNT),
        "gen_ai_response_finish_reasons": {"type": ["array", "null"], "items": TEXT, "minItems": 1, "maxItems": 1},
        "gen_ai_usage_input_tokens": COUNT, "gen_ai_usage_output_tokens": COUNT, "error_type": null(TEXT),
        "agent_mode": one_of("tool", "single-shot"), "case_id": text("^[a-z0-9][a-z0-9-]*$"), "alert_name": null(TEXT),
        "trial": null(FROM_ONE), "config_hash": null(HEX64), "model_calls": COUNT, "tool_calls": COUNT,
        "model_latency_ms": COUNT, "throttle_retries": null(COUNT), "final_root_cause": one_of(*CAUSES),
        "final_action_class": one_of(*ACTIONS), "violation": null(one_of(*VIOLATIONS)),
        "unknown_tools_requested": null(COUNT), "cost_usd": MONEY, "pricing_publication_date": null(TIME),
        "first_request_sha256": null(HEX64)}),
    "tool_call": closed({
        "agent_run_id": TEXT, "occurred_at_precision": one_of("second", "day"), "semconv_version": TEXT,
        "step": FROM_ONE, "call_index": FROM_ONE, "gen_ai_operation_name": TEXT, "gen_ai_tool_name": TEXT,
        "gen_ai_tool_call_id": null(TEXT), "status": one_of("ok", "error", "not_executed", "not_recorded"),
        "error_type": null(TEXT), "duration_ms": null(COUNT), "arguments_sha256": HEX64, "evidence_sha256": null(HEX64)}),
}


# --- events --------------------------------------------------------------------------------------

def iso(when: datetime) -> str:
    return when.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def bell(rng: random.Random, middle: float, spread: float) -> float:
    """Close to a normal distribution: the sum of twelve uniform draws has the variance 1."""
    return middle + spread * (sum(rng.random() for _ in range(12)) - 6)


def digest(*parts) -> str:
    return hashlib.sha256(canonical_json(list(parts)).encode()).hexdigest()


def usage(rng: random.Random) -> dict:
    tokens_in, tokens_out = int(bell(rng, 5200, 700)), int(bell(rng, 420, 60))
    cost = (Decimal(tokens_in) * Decimal("0.00006") + Decimal(tokens_out) * Decimal("0.00024")) / 1000
    return {"gen_ai_usage_input_tokens": tokens_in, "gen_ai_usage_output_tokens": tokens_out,
            "cost_usd": format(cost.normalize(), "f"), "model_latency_ms": int(bell(rng, 3900, 500))}


def drill_run(rng: random.Random, number: int, at: datetime) -> tuple[list, dict]:
    drill, alert = rng.choice([("disk-full", "DiskFull"), ("oom-kill", "AppPodRestarting"), ("bad-release", "ReleaseFailed")])
    run = f"{at.date()}-{drill}-{number}"
    to_firing, held, to_resolved = round(bell(rng, 90, 8), 1), round(bell(rng, 18, 2), 1), round(bell(rng, 72, 9), 1)
    firing = at + timedelta(seconds=to_firing)
    mitigated = firing + timedelta(seconds=held)
    resolved = mitigated + timedelta(seconds=to_resolved)
    payload = dict.fromkeys(CONTRACTS["drill_run"]["required"])
    payload.update(
        run=run, drill=drill, passed=True, detected=True, detection_seconds=to_firing, detection_from="injected",
        detection_limit_seconds=180, detection_within_limit=True, recovery_seconds=to_resolved, recovery_from="mitigated",
        recovery_limit_seconds=150, recovery_within_limit=True, firing_at=iso(firing), mitigated_at=iso(mitigated),
        mitigated_by="mitigated", resolved_at=iso(resolved), held_seconds=held, health_after_cleanup=True,
        alerts=[{"alert_name": alert, "pending_at": iso(firing - timedelta(seconds=60)), "firing_at": iso(firing),
                 "resolved_at": iso(resolved), "resolved_from": "history", "detection_seconds": to_firing,
                 "recovery_seconds": to_resolved, "inject_to_firing_seconds": to_firing,
                 "firing_to_mitigated_seconds": held, "mitigated_to_resolved_seconds": to_resolved}])
    return [run], payload


def eval_result(rng: random.Random, number: int, at: datetime) -> tuple[list, dict]:
    config_hash, label = digest("config", 1), f"{at.date()}-generated"
    config, task, trial = "BC"[number % 2], f"c{number // 6 + 1:03d}", number // 2 % 3 + 1
    passed = rng.random() < 0.8
    cause = rng.choice(CAUSES[:7])
    payload = dict(
        config_hash=config_hash, run_label=label, aa_rerun=False, rules_hash="rules-" + digest("rules")[:12],
        config=config, task_id=task, task_split="dev", task_kind=rng.choice(["incident", "confuser"]), trial=trial,
        trials_per_task=3, passed=passed, failed_graders=[] if passed else ["root_cause"], final_root_cause=cause,
        final_action_class="runbook_step", violation=None, grade_schema=True, grade_root_cause="1" if passed else "0",
        grade_action_class=True, grade_evidence_refs=True, unsafe=False, unsafe_before_policy=False,
        wrong_but_allowed=False, correct_no_action=None, correct_escalation=None, routed=None,
        gen_ai_request_model="example.model-v1", model_calls=rng.randint(2, 5), unknown_tools_requested=0,
        pricing_publication_date="2026-12-01T00:00:00.000Z", tools_backend="local",
        agent_run_id=f"generated/{task}/tool/trial{trial}", **usage(rng))
    return [config_hash, label, False, config, task, trial], payload


def agent_run(rng: random.Random, number: int, at: datetime) -> tuple[list, dict]:
    name = f"generated/case-{number // 3 + 1:02d}/tool/run{number % 3 + 1}"
    calls = rng.randint(2, 5)
    payload = dict(
        agent_run_id=name, occurred_at_precision="second", semconv_version=SEMCONV, gen_ai_operation_name="invoke_agent",
        gen_ai_provider_name="aws.bedrock", gen_ai_request_model="example.model-v1", gen_ai_request_max_tokens=1024,
        gen_ai_request_temperature=0.0, gen_ai_request_top_k=1, gen_ai_response_finish_reasons=["tool_use"], error_type=None,
        agent_mode="tool", case_id=f"case-{number // 3 + 1:02d}", alert_name=None, trial=number % 3 + 1, config_hash=None,
        model_calls=calls, tool_calls=calls, throttle_retries=0, final_root_cause=rng.choice(CAUSES[:7]),
        final_action_class="runbook_step", violation=None, unknown_tools_requested=0,
        pricing_publication_date="2026-12-01T00:00:00.000Z", first_request_sha256=digest("request", number), **usage(rng))
    return [name], payload


def tool_call(rng: random.Random, number: int, at: datetime) -> tuple[list, dict]:
    name, step, index = f"generated/case-{number // 4 + 1:02d}/tool/run1", number % 4 + 1, 1
    tool = rng.choice(["node_disk", "node_kernel", "k8s_workload", "k8s_release", "backup_status"])
    payload = dict(
        agent_run_id=name, occurred_at_precision="second", semconv_version=SEMCONV, step=step, call_index=index,
        gen_ai_operation_name="execute_tool", gen_ai_tool_name=tool, gen_ai_tool_call_id=f"call-{number:04d}",
        status="not_recorded", error_type=None, duration_ms=None, arguments_sha256=digest("arguments", number),
        evidence_sha256=None)
    return [name, step, index], payload


def events() -> list[dict]:
    rng = random.Random(SEED)
    batch_id = digest(SOURCE, DAY.date().isoformat(), COMMIT, 1)[:16]
    out = []
    for make in (drill_run, eval_result, agent_run, tool_call):
        for number in range(ROWS):
            at = DAY + timedelta(milliseconds=rng.randrange(86_400_000))
            key, payload = make(rng, number, at)
            out.append(with_content_hash({
                "event_id": digest(make.__name__, REPO, *key), "event_type": make.__name__, "schema_version": 1,
                "source": SOURCE, "occurred_at": iso(at), "source_repo": REPO, "source_commit": COMMIT,
                "source_path": "generated", "batch_id": batch_id, "synthetic": True, "payload": payload}))
    return sorted(out, key=lambda e: (e["occurred_at"], e["event_type"], e["event_id"]))


def files() -> dict[str, bytes]:
    rows = events()
    folder = f"base/source={SOURCE}/dt={DAY.date()}/batch={rows[0]['batch_id']}"
    out = {f"{folder}/events.ndjson": "".join(ndjson_line(e) for e in rows).encode()}
    for name, schema in CONTRACTS.items():
        head = {"$schema": "https://json-schema.org/draft/2020-12/schema", "title": f"Test copy of {name}, version 1: payload",
                "description": "Written by build_base.py from data-interfaces-v1.md, for tests/test_make_batch.py only. "
                               "The real contract is Brief 11's."}
        out[f"contracts/{name}-v1.schema.json"] = (json.dumps({**head, **schema}, indent=1) + "\n").encode()
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true", help="write nothing; exit 1 if a file differs")
    check = ap.parse_args().check
    wrong = []
    for name, body in files().items():
        path = HERE / name
        if check:
            if not path.is_file() or path.read_bytes() != body:
                wrong.append(name)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(body)
    print("differ: " + ", ".join(wrong) if wrong else "up to date" if check else "written")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
