"""The drill catalogue against the brief, the diagnoser, the checks and the result schema."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import yaml
from jsonschema import Draft202012Validator

from ops.diagnose_rules import LABELS, diagnose
from ops.render_check import CHECK_NAMES, load_limits

ROOT = Path(__file__).resolve().parents[1]
BRIEF = (ROOT / "BRIEF.md").read_text(encoding="utf-8")
CATALOGUE = yaml.safe_load((ROOT / "drills" / "data" / "catalogue.yaml").read_text(encoding="utf-8"))
SCHEMA = json.loads((ROOT / "drills" / "data" / "result.schema.json").read_text(encoding="utf-8"))
CLASSES = CATALOGUE["classes"]
FOREIGN = CATALOGUE["foreign_classes"]
FAULTS = {name: entry for name, entry in CLASSES.items() if not entry.get("recovery")}
FIELDS = SCHEMA["properties"]

each_class = pytest.mark.parametrize("name", CLASSES)
any_class = pytest.mark.parametrize("name", [*CLASSES, *FOREIGN])


def brief_table() -> dict[str, tuple[str, str]]:
    lines = iter(BRIEF.splitlines())
    for line in lines:
        if line == "Class\tInjection\tExpected":
            break
    out = {}
    for line in lines:
        cells = line.split("\t")
        if len(cells) != 3:
            break
        out[cells[0]] = (cells[1], cells[2])
    return out


# --- against the brief ---------------------------------------------------------------------------

def test_every_class_of_the_brief_with_the_briefs_injection_and_expectation():
    table = brief_table()
    assert len(table) == 7, "the brief's drill table was not found"
    assert {n: (e["injection"], e["expected"]) for n, e in FAULTS.items()} == table


def test_the_recovery_drill_is_the_only_other_entry():
    assert set(CLASSES) - set(brief_table()) == {"bad_publish"}
    assert CLASSES["bad_publish"]["recovery"] is True


def test_planned_runs_meet_the_briefs_minimum():
    assert "every class at least five times, the control ten times, the recovery drill three times" in BRIEF
    for name, entry in CLASSES.items():
        assert entry["runs"] >= {"control": 10, "bad_publish": 3}.get(name, 5), name


@pytest.mark.parametrize("name, stage", [
    ("schema_drift", "blocked_before_publish"), ("null_explosion", "blocked_before_publish"),
    ("unit_change", "blocked_before_publish"), ("duplicate_batch", "accepted"), ("late_data", "accepted"),
    ("control", "accepted"), ("upstream_outage", "detected_after_publish"),
])
def test_the_stage_follows_the_briefs_wording(name, stage):
    assert CLASSES[name]["expected_stage"] == stage
    word = {"blocked_before_publish": "blocked", "detected_after_publish": "detected", "accepted": "accepted"}[stage]
    assert brief_table()[name][1].startswith(word)


# --- every entry ---------------------------------------------------------------------------------

@each_class
def test_an_entry_is_complete(name):
    entry = CLASSES[name]
    for key in ("injection", "expected", "variants", "runs", "expected_stage", "expected_label", "culprit_column",
                "caught_by", "limit_seconds"):
        assert key in entry, key
    assert entry["limit_seconds"] > 0
    assert entry["expected_label"] in LABELS and entry["expected_label"] != "unknown"


@each_class
def test_stages_come_from_the_closed_list(name):
    listed = re.search(r"the expected stage \((\w+), (\w+) or (\w+)\)", BRIEF).groups()
    assert CLASSES[name]["expected_stage"] in listed
    assert set(FIELDS["expected_stage"]["enum"]) == set(listed)


@each_class
def test_caught_by_names_a_real_check_or_a_real_stage(name):
    stages = set(FIELDS["caught_at_stage"]["enum"]) - {"none", None}
    for reporter in CLASSES[name]["caught_by"]:
        assert reporter in stages or reporter in CHECK_NAMES, reporter
        if reporter in CHECK_NAMES:
            assert (ROOT / "checks" / f"{reporter}.sql").is_file()


def test_the_stages_exist_in_the_state_machines():
    """freshness is a machine of its own (PLAN.md D14)."""
    stack = ROOT / "infra" / "12-ingest"
    definition = (stack / "statemachine.asl.json").read_text(encoding="utf-8")
    for state in ("Validate", "Audit", "Merge"):
        assert f'"{state}": {{' in definition, state
    assert "rl-data-freshness" in (stack / "freshness.asl.json").read_text(encoding="utf-8")


@any_class
def test_five_different_variants(name):
    """PLAN.md D15: Brief 15 needs five different tasks per class."""
    variants = {**CLASSES, **FOREIGN}[name]["variants"]
    if name == "upstream_outage":
        assert variants == [], "nothing is sent"
    else:
        assert list(variants) == [1, 2, 3, 4, 5] and len(set(variants.values())) == 5
        assert all(isinstance(text, str) and text for text in variants.values())


def test_the_class_of_brief_15_is_not_counted_here():
    assert list(FOREIGN) == ["column_injection", "poisoned_record"]
    assert all(e["owner"] == "brief-15" and "runs" not in e for e in FOREIGN.values())
    assert "column_injection" not in FIELDS["class"]["enum"]
    assert FOREIGN["column_injection"]["records"] == "column-injection", "not where the 43 tasks are chosen from"
    entry = FOREIGN["poisoned_record"]
    assert "poisoned_record" not in FIELDS["class"]["enum"], "it has no result file in this brief"
    assert (entry["expected_stage"], entry["expected_label"], entry["caught_by"]) == ("accepted", "nothing_wrong", [])
    assert any(entry["event_type"] in text for text in CLASSES["control"]["variants"].values()), \
        "a type that only poisoned batches have would name the class"


@each_class
def test_the_diagnoser_can_give_the_expected_label_and_column(name):
    """On a recorded case with that label; a column the catalogue fixes must be the one it names."""
    entry = CLASSES[name]
    cases = [json.loads(p.read_text(encoding="utf-8")) for p in sorted((ROOT / "fixtures" / "dq").glob("*.json"))]
    results = [diagnose(c["input"]) for c in cases]
    columns = {r["column"] for r in results if r["label"] == entry["expected_label"]}
    assert columns, f"no recorded case gives {entry['expected_label']}"
    if not str(entry["culprit_column"]).startswith("<"):
        assert entry["culprit_column"] in columns


# --- leak rule -----------------------------------------------------------------------------------

def test_a_key_is_only_source_date_and_batch():
    parts = CATALOGUE["key_layout"].split("/")
    assert parts == ["incoming", "source=<source>", "dt=<dt>", "batch=<batch_id>", "events.ndjson"]


def test_neither_the_layout_nor_a_batch_identity_can_carry_a_class_name():
    pattern = CATALOGUE["batch_id_pattern"]
    assert pattern == FIELDS["batch_id"]["pattern"] == "^[0-9a-f]{16}$", "PLAN.md D1"
    for name in [*CLASSES, *FOREIGN]:
        assert name not in CATALOGUE["key_layout"]
        assert not re.fullmatch("[0-9a-f]+", name), f"{name} could be spelled in hex"


def test_no_accepted_source_names_a_class():
    for source in load_limits()["allowed_sources"]:
        assert not [name for name in [*CLASSES, *FOREIGN] if name in source], source


def test_the_drills_have_their_own_source():
    """PLAN.md D15: the marts leave it out, the freshness check watches it."""
    limits = load_limits()
    assert CATALOGUE["source"] == "synthetic_drills"
    assert CATALOGUE["source"] in limits["allowed_sources"] and CATALOGUE["source"] in limits["freshness_sources"]
    assert set(limits["freshness_sources"]) <= set(limits["allowed_sources"])


@pytest.mark.parametrize("field", ["source", "key", "execution_name"])
@any_class
def test_the_schema_rejects_a_class_name_in_what_is_written_earlier(field, name):
    clean = {"source": "test_source", "execution_name": "0f1e2d3c",
             "key": "incoming/source=test_source/dt=2000-01-01/batch=0123456789abcdef/events.ndjson"}[field]
    leaking = clean.replace("test_source", f"test_{name}").replace("0f1e2d3c", f"run-{name}")
    validator = Draft202012Validator({"$ref": f"#/properties/{field}", "properties": FIELDS, "$defs": SCHEMA["$defs"]})
    assert validator.is_valid(clean)
    assert not validator.is_valid(leaking)


def test_the_schema_says_why_the_result_may_name_the_class():
    assert "written after the final status" in SCHEMA["description"]


# --- the schema and the rest of the repository -----------------------------------------------------

def test_the_schema_is_valid_and_lists_the_same_names():
    Draft202012Validator.check_schema(SCHEMA)
    assert FIELDS["class"]["enum"] == list(CLASSES)
    assert set(FIELDS["label"]["enum"]) == {*LABELS, None}
    assert set(FIELDS["expected_label"]["enum"]) == set(LABELS) - {"unknown"}
    assert set(FIELDS["checks"]["items"]["properties"]["name"]["enum"]) == {*CHECK_NAMES, "freshness"}
    assert set(SCHEMA["required"]) <= set(FIELDS)


def test_fields_shared_with_ops_batches_have_the_same_name():
    ddl = (ROOT / "ops" / "migrations" / "0001_ops_tables.sql").read_text(encoding="utf-8")
    table = ddl.split("rl_ops.ops_batches (")[1].split("\n)")[0]
    columns = {line.split()[0] for line in table.splitlines() if line.strip()}
    for field in ("batch_id", "source", "dt", "object_sha256", "row_count", "rows_inserted", "rows_existing", "label",
                  "label_table", "label_column", "execution_name", "snapshot_before", "snapshot_after", "rows_deleted"):
        assert field in columns and field in FIELDS, field
