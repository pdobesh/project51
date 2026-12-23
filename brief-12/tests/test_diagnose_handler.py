"""The Lambda rl-data-fn-diagnose, called with the payloads the state machines really send.

The events are built from the ``Diagnose`` state of the definitions themselves, so a renamed field
in either machine fails here. Every recorded case of fixtures/dq/ runs three times: numbers as
numbers, numbers as strings (Athena), and through ``diagnose()`` directly for comparison.
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path

import pytest

from lambdas.diagnose.handler import EvidenceError, handler
from ops.diagnose_rules import diagnose

ROOT = Path(__file__).resolve().parents[1]
INFRA = ROOT / "infra" / "12-ingest"
CASES = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in sorted((ROOT / "fixtures" / "dq").glob("*.json"))}


def diagnose_state(name: str) -> dict:
    text = (INFRA / name).read_text(encoding="utf-8")
    text = re.sub(r"(:\s*)\$\{\w+\}", r"\1[]", text)  # a bare placeholder is a JSON value
    return json.loads(re.sub(r"\$\{\w+\}", "x", text))["States"]["Diagnose"]


INGEST = diagnose_state("statemachine.asl.json")
FRESHNESS = diagnose_state("freshness.asl.json")


def fill(template, data: dict):
    """The payload template with its "$.a.b" paths read from ``data``."""
    if not isinstance(template, dict):
        return template
    out = {}
    for key, value in template.items():
        if key.endswith(".$"):
            found = data
            for part in value.removeprefix("$.").split("."):
                found = found[part]
            out[key[:-2]] = copy.deepcopy(found)
        else:
            out[key] = fill(value, data)
    return out


def as_strings(value):
    """Every number as the string Athena returns; null and booleans stay."""
    if isinstance(value, dict):
        return {k: as_strings(v) for k, v in value.items()}
    if isinstance(value, list):
        return [as_strings(v) for v in value]
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    return value


def event_for(evidence: dict, strings: bool = False) -> dict:
    """What the state machine sends when it recorded this evidence."""
    evidence = as_strings(evidence) if strings else copy.deepcopy(evidence)
    if "freshness" in evidence:
        fresh = evidence["freshness"]
        return fill(FRESHNESS["Parameters"]["Payload"], {"stale": fresh, "window_seconds": fresh["window_seconds"]})
    batch, validation = evidence.get("batch", {}), evidence.get("validation", {})
    stage, summary = None, {}
    if batch.get("status") == "quarantined":
        # Register's summary has no status; the machine sends the stage instead.
        del batch["status"]
        stage = "audit" if validation["ok"] else "validate"
    if validation.get("ok"):  # the audit ran
        rows = [c for c in evidence["checks"] if c["severity"] in ("block", "warn")]
        summary = {"blocks": str(sum(c["severity"] == "block" for c in rows)),
                   "warns": str(sum(c["severity"] == "warn" for c in rows)),
                   "failed_checks": json.dumps(rows)}
    return fill(INGEST["Parameters"]["Payload"], {
        "register": {"batch": batch}, "quarantine_stage": stage, "validation": validation, "summary": summary})


# --- the contract with both state machines ----------------------------------------------------

@pytest.mark.parametrize("state", [INGEST, FRESHNESS], ids=["ingest", "freshness"])
def test_the_answer_has_exactly_the_fields_the_state_machine_reads(state):
    read = {path.removeprefix("$.Payload.") for path in state["ResultSelector"].values()}
    for case in CASES.values():
        assert set(handler(event_for(case["input"]))) == read


@pytest.mark.parametrize("strings", [False, True], ids=["numbers", "strings"])
@pytest.mark.parametrize("name", CASES)
def test_every_recorded_case(name, strings):
    case = CASES[name]
    result = handler(event_for(case["input"], strings))
    assert result == case["expected"]
    direct = diagnose(case["input"])
    assert result == {k: direct[k] for k in result}


def test_a_renamed_field_is_named_when_no_check_ran():
    """The skeleton demo: validation fails, the audit never runs, summary is still the {} of Init."""
    event = {
        "batch": {"batch_id": "a1b2c3d4e5f60718", "source": "drill_results", "dt": "2026-12-23", "row_count": 120},
        "stage": "validate",
        "validation": {"ok": False, "failure_count": 240, "failures": [
            {"rule": "event_schema", "event_type": "drill_run", "field": "detection_seconds", "count": 120, "detail": "required"},
            {"rule": "event_schema", "event_type": "drill_run", "field": "detection_secs", "count": 120, "detail": "additional"}]},
        "summary": {},
    }
    expected = {"label": "schema_drift", "table": "rl_raw.events", "column": "detection_seconds",
                "rule": "validation_schema_failure"}
    assert handler(event) == expected
    event["summary"] = {"blocks": "0", "warns": "0"}  # no failed_checks at all
    assert handler(event) == expected
    del event["summary"]
    assert handler(event) == expected


def test_a_quarantined_batch_is_never_nothing_wrong():
    """The payload has no status; the stage says the batch was quarantined (PLAN.md D24)."""
    for stage in ("validate", "audit"):
        event = {"batch": {"batch_id": "a1b2c3d4e5f60718"}, "stage": stage, "validation": {}, "summary": {"failed_checks": "[]"}}
        assert handler(event)["label"] == "unknown"


def test_the_event_is_not_changed():
    event = event_for(CASES["unit_change"]["input"], strings=True)
    before = copy.deepcopy(event)
    handler(event)
    assert event == before


# --- malformed input: a clear error, never a label ----------------------------------------------

CHECK = {"check_name": "completeness", "event_type": "drill_run", "column_name": "run", "severity": "block",
         "failing_rows": "108", "row_count": "120", "metric_name": "null_rate", "metric_value": "9.0E-1", "limit_value": None}
FAILURE = {"rule": "event_schema", "event_type": None, "field": "run", "count": 1}


def audit_event(**check) -> dict:
    return {"batch": {"batch_id": "a1b2c3d4e5f60718", "row_count": 120}, "stage": "audit",
            "validation": {"ok": True, "failures": []}, "summary": {"failed_checks": json.dumps([{**CHECK, **check}])}}


def freshness_event(**fields) -> dict:
    return {"freshness": {"source": "drill_results", "last_landed_at": "2026-12-23T09:00:00Z",
                          "window_seconds": 480, "age_seconds": "1510", **fields}}


def test_the_base_events_of_the_malformed_cases_are_valid():
    assert handler(audit_event())["label"] == "null_explosion"
    assert handler(freshness_event())["label"] == "upstream_outage"


@pytest.mark.parametrize("value", ["", "abc", "NaN", "Infinity", "1e999", "1_000", " 5", "5\n", "0x10", "\u0665",
                                   True, None, [], {}, float("nan"), "-1", "1.5"], ids=repr)
def test_failing_rows_must_be_a_count(value):
    with pytest.raises(EvidenceError, match=r"^summary\.failed_checks\[0\]\.failing_rows: "):
        handler(audit_event(failing_rows=value))


@pytest.mark.parametrize("field, value", [
    ("metric_value", "high"), ("metric_value", "NaN"), ("limit_value", ""), ("row_count", "-1"),
    ("severity", "fatal"), ("severity", None), ("severity", ["block"]), ("check_name", None), ("check_name", ""),
    ("column_name", 7), ("event_type", {}), ("metric_name", False)])
def test_a_bad_check_field_is_named(field, value):
    with pytest.raises(EvidenceError, match=rf"^summary\.failed_checks\[0\]\.{field}: "):
        handler(audit_event(**{field: value}))


@pytest.mark.parametrize("text", ["", " ", "not json", "[{", "{}", "null", "[1]", '"[]"', [], 5], ids=repr)
def test_unreadable_failed_checks_are_an_error_not_an_empty_list(text):
    event = audit_event()
    event["summary"]["failed_checks"] = text
    with pytest.raises(EvidenceError, match=r"^summary\.failed_checks"):
        handler(event)


@pytest.mark.parametrize("change, where", [
    ({"batch": None}, "batch"), ({"batch": []}, "batch"), ({"batch": {"batch_id": 5}}, r"batch\.batch_id"),
    ({"batch": {"row_count": "many"}}, r"batch\.row_count"), ({"stage": "publish"}, "stage"), ({"stage": ""}, "stage"),
    ({"summary": []}, "summary"), ({"summary": "[]"}, "summary"), ({"validation": []}, "validation"),
    ({"validation": {"ok": "false"}}, r"validation\.ok"), ({"validation": {"failures": None}}, r"validation\.failures"),
    ({"validation": {"failures": {}}}, r"validation\.failures"), ({"validation": {"failures": ["x"]}}, r"validation\.failures\[0\]"),
    ({"validation": {"failures": [{**FAILURE, "rule": None}]}}, r"validation\.failures\[0\]\.rule"),
    ({"validation": {"failures": [{**FAILURE, "count": "x"}]}}, r"validation\.failures\[0\]\.count")])
def test_a_bad_batch_payload_is_named(change, where):
    with pytest.raises(EvidenceError, match=rf"^{where}: "):
        handler({**audit_event(), **change})


@pytest.mark.parametrize("field, value", [
    ("age_seconds", ""), ("age_seconds", None), ("age_seconds", "old"), ("age_seconds", "Infinity"),
    ("window_seconds", ""), ("window_seconds", 0), ("window_seconds", "-480"), ("window_seconds", None),
    ("source", ""), ("source", None), ("last_landed_at", ""), ("last_landed_at", 5)])
def test_a_bad_freshness_field_is_named(field, value):
    with pytest.raises(EvidenceError, match=rf"^freshness\.{field}: "):
        handler(freshness_event(**{field: value}))


@pytest.mark.parametrize("event", [None, [], "x", {}, {"stage": "audit"}, {**audit_event(), **freshness_event()},
                                   {"batch": {}}, {"freshness": None}], ids=lambda e: json.dumps(e)[:40])
def test_an_event_of_neither_machine_is_refused(event):
    with pytest.raises(EvidenceError):
        handler(event)


# --- what leaves the function --------------------------------------------------------------------

def test_the_log_line_has_ids_counts_and_the_label_only(capsys):
    event = audit_event(column_name="secret_field", metric_name="secret_metric", metric_value="4242.5")
    event["batch"]["s3_key"] = "secret_key"
    handler(event)
    line = capsys.readouterr().out
    assert json.loads(line) == {"batch_id": "a1b2c3d4e5f60718", "source": None, "validation_failures": 0,
                                "blocks": 1, "warns": 0, "label": "null_explosion"}
    handler(freshness_event())
    assert json.loads(capsys.readouterr().out)["source"] == "drill_results"


def test_an_id_that_is_not_an_id_is_not_logged(capsys):
    event = audit_event()
    event["batch"]["batch_id"] = "free text\nsecond line"
    handler(event)
    assert json.loads(capsys.readouterr().out)["batch_id"] is None


def test_errors_never_repeat_the_value():
    """The message ends up in the log and in the execution history."""
    broken = [audit_event(failing_rows="s3cret"), audit_event(severity="s3cret"), freshness_event(age_seconds="s3cret"),
              {**audit_event(), "stage": "s3cret"}, {**audit_event(), "summary": {"failed_checks": "s3cret"}}]
    for event in broken:
        with pytest.raises(EvidenceError) as caught:
            handler(event)
        assert "s3cret" not in str(caught.value)
        assert caught.value.__cause__ is None and (caught.value.__context__ is None or caught.value.__suppress_context__)
