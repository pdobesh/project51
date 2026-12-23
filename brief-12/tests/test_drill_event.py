"""Result file -> payload of data_drill_run, against the contract proposed to Brief 11."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from ops.drill_event import EVENT_TYPE, SOURCE, natural_key, occurred_at, payload
from ops.render_check import load_limits
from test_results_table import GOOD, aborted, blocked_control, make_run

CONTRACTS = Path(__file__).resolve().parents[1] / "handover" / "brief-11" / "contracts"
SCHEMAS = {p.name.split("-v")[0]: json.loads(p.read_text(encoding="utf-8")) for p in CONTRACTS.glob("*.schema.json")}
DRILL = SCHEMAS[EVENT_TYPE]
RUNS = {**{name: make_run(name) for name in GOOD}, "blocked control": blocked_control(),
        **{f"aborted {name}": aborted(name) for name in GOOD}}


@pytest.mark.parametrize("name", RUNS)
def test_every_kind_of_run_gives_a_valid_payload(name):
    Draft202012Validator(DRILL).validate(payload(RUNS[name]))


@pytest.mark.parametrize("name", SCHEMAS)
def test_the_contracts_follow_the_rules_of_brief_11(name):
    """Draft of data-interfaces-v1.md, section 1: every key present, no other key, snake_case."""
    schema = SCHEMAS[name]
    Draft202012Validator.check_schema(schema)
    assert schema["additionalProperties"] is False and set(schema["required"]) == set(schema["properties"])
    assert all(re.fullmatch("[a-z][a-z0-9_]*", field) for field in [name, *schema["properties"]])


def test_only_the_note_has_free_text():
    def free(spec):
        kinds = spec.get("type", [])
        return "string" in ([kinds] if isinstance(kinds, str) else kinds) and "pattern" not in spec
    assert {(n, f) for n, s in SCHEMAS.items() for f, spec in s["properties"].items() if free(spec)} == {("synthetic_note", "note_text")}
    note = load_limits()["event_types"]["synthetic_note"]
    assert note["required"] == SCHEMAS["synthetic_note"]["required"] and note["only_source"] == "synthetic_drills"


def test_what_brief_14_needs_is_in_the_payload():
    got = payload(make_run("null_explosion", detected=41))
    assert (got["drill_class"], got["stage_as_expected"], got["detection_seconds"], got["bad_rows_published"], got["label_correct"]) == \
        ("null_explosion", True, 41.0, 0, True)
    assert got["failed_checks"] == ["completeness"] and got["detection_limit_seconds"] == 180
    assert payload(make_run("upstream_outage"))["failed_checks"] == ["freshness"]


def test_the_wait_for_the_next_build_is_in_the_payload():
    got = payload(make_run("late_data"))
    assert (got["marts_corrected_at"], got["mart_correction_seconds"]) == ("2000-01-01T00:16:40.000Z", 900.0)
    assert payload(make_run("control"))["marts_corrected_at"] is None


def test_texts_and_paths_stay_in_the_result_file():
    run = aborted("control", abort_reason="the laptop went to sleep")
    text = json.dumps(payload(run))
    assert "laptop" not in text and run["evidence"] not in text and run["key"] not in text


def test_times_and_seconds_have_one_format():
    run = make_run("control", t_landed="2026-12-23T09:30:00.123999Z", t_final="2026-12-23T09:31:00Z", seconds_to_detection=12.34)
    got = payload(run)
    assert (got["landed_at"], got["finished_at"], got["detection_seconds"]) == ("2026-12-23T09:30:00.123Z", "2026-12-23T09:31:00.000Z", 12.3)


def test_the_event_is_identified_by_its_run():
    run = make_run("control", run="20261223T093000Z-control-7")
    assert occurred_at(run) == "2026-12-23T09:30:00.000Z" and natural_key(run) == ("20261223T093000Z-control-7",)


def test_the_results_land_in_a_source_of_their_own():
    """Not among the drill batches: this payload names the class."""
    limits = load_limits()
    assert SOURCE in limits["allowed_sources"] and SOURCE != "synthetic_drills" and SOURCE not in limits["freshness_sources"]
