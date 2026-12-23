"""contracts/event-fields.json: it is what its sources say, and the tools can use every type in it."""

from __future__ import annotations

import copy
import json
import re

import pytest
import yaml

from triage_tools import assemble, event_contract, readers, vocabulary
from triage_tools.tests.helpers import IDS, evidence

LIMITS = yaml.safe_load(event_contract.LIMITS.read_text(encoding="utf-8"))
SCHEMAS = {path.name.partition("-v")[0]: json.loads(path.read_text(encoding="utf-8")) for path in event_contract.SCHEMAS.glob("*.json")}
COMMITTED = json.loads(event_contract.PATH.read_text(encoding="utf-8"))
CONTRACT = assemble.Contract.load(event_contract.PATH)


def document(limits: dict = LIMITS) -> dict:
    return event_contract.document(limits, SCHEMAS)


def refused(limits: dict) -> list[str]:
    with pytest.raises(event_contract.ContractError) as error:
        document(limits)
    return error.value.problems


# --- the file ---------------------------------------------------------------------------------------------------


def test_the_committed_file_is_the_one_the_script_writes(capsys):
    assert event_contract.main(["--check"]) == 0 and capsys.readouterr().out == "same\n"
    assert b"\r" not in event_contract.PATH.read_bytes()


def test_a_changed_and_a_missing_file_are_found(tmp_path):
    path = tmp_path / "event-fields.json"
    assert event_contract.main(["--check"], path) == 1
    assert event_contract.main(["--write"], path) == 0 and event_contract.main(["--check"], path) == 0
    path.write_text(path.read_text(encoding="utf-8").replace("480", "900"), encoding="utf-8")
    assert event_contract.main(["--check"], path) == 1


def test_the_form_of_the_file():
    assert list(COMMITTED) == ["schema_version", "envelope", "event_types", "freshness_window_seconds"]
    assert COMMITTED["schema_version"] == 1 and COMMITTED["freshness_window_seconds"] == LIMITS["freshness_window_seconds"] == 480
    for event in COMMITTED["event_types"].values():
        assert set(event) == {"fields", "required"} and event["fields"] and set(event["required"]) <= set(event["fields"])
        assert set(event["fields"].values()) <= {*vocabulary.COLUMN_TYPES, "array"}


def test_every_event_type_the_tools_know_is_there_but_one():
    assert set(COMMITTED["event_types"]) | event_contract.LEFT_OUT == vocabulary.EVENT_TYPES


# --- the sources ------------------------------------------------------------------------------------------------


def tables() -> dict[str, dict[str, str]]:
    """{section: {field: type}} of the tables in data-interfaces-v1.md. It moves to the root in phase A0 of Brief 11."""
    lab = event_contract.ROOT.parent
    path = lab / "data-interfaces-v1.md"
    words = {"string": "string", "string, time": "timestamp", "integer": "number", "number": "number", "boolean": "boolean", "array": "array", "object": "object"}
    out: dict[str, dict[str, str]] = {}
    section = None
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("#"):
            section = found[1] if (found := re.match(r"#+ ([0-9.]+[0-9]|[0-9]+)\.? ", line)) else section
        elif line.startswith(("An element of `alerts`", "### Sources")):
            section = None
        elif found := re.match(r"\| `([a-z0-9_]+)` \| (string, time|string|integer|number|boolean|array|object)\b", line):
            out.setdefault(section, {})[found[1]] = words[found[2]]
    return out


def test_the_copied_tables_are_those_of_the_interface():
    found = tables()
    assert [found["2"].pop(name) for name in ("payload", "source", "batch_id")] == ["object", "string", "string"]
    assert found["2"] == event_contract.ENVELOPE
    for section, name in (("4", "drill_run"), ("5", "eval_result"), ("6.1", "agent_run"), ("6.2", "tool_call")):
        assert found[section] == event_contract.SHARED[name], name


def test_the_live_reader_returns_exactly_the_envelope_of_the_contract():
    """A field that only one of them has would be missing, or added, in every healthy batch."""
    assert {name: assemble._json_type(kind) for name, kind in CONTRACT.envelope.items()} == {name: kind for name, (_, kind) in readers.ENVELOPE.items()}


def test_the_hand_made_tasks_follow_the_contract():
    for name in IDS:
        columns = evidence(name)["columns"]
        wanted = CONTRACT.fields(columns["event_type"]["samples"][0])[0]
        assert {field: column["type"] for field, column in columns.items()}.items() <= wanted.items(), name


# --- what the tools make of it ----------------------------------------------------------------------------------


@pytest.mark.parametrize("name", COMMITTED["event_types"])
def test_a_healthy_batch_has_no_finding_and_every_field_is_a_column(name):
    fields = CONTRACT.fields(name)[0]
    found = [{"event_type": name, "field": field, "type": assemble._json_type(kind), "row_count": 5, "event_rows": 5} for field, kind in fields.items()]
    assert assemble.schema_diff(CONTRACT, found) == {"added": [], "missing": [], "retyped": []}
    columns = CONTRACT.columns({name})
    assert set(columns) == set(fields) and {kind for kind, _ in columns.values()} <= set(vocabulary.COLUMN_TYPES)


def test_the_results_of_the_drills_are_left_out():
    """With them, `label` would be a trusted name, and the list of columns would offer it."""
    assert "label" in SCHEMAS["data_drill_run"]["properties"] and "data_drill_run" not in COMMITTED["event_types"]
    names = {field for event in COMMITTED["event_types"].values() for field in event["fields"]} | set(COMMITTED["envelope"])
    assert not names & vocabulary.FORBIDDEN_KEYS


# --- what is reported -------------------------------------------------------------------------------------------


def changed(name: str, **spec) -> dict:
    limits = copy.deepcopy(LIMITS)
    limits["event_types"][name] = {**limits["event_types"].get(name, {}), **spec}
    return limits


def test_one_field_with_two_types_within_one_source():
    """assemble.Contract.columns would read such a column as text, and its median would be lost."""
    assert refused(changed("new_type", required=["run"], numeric={"run": {}})) == [
        "source synthetic_drills: the contract gives the field run two types"]


def test_a_field_without_a_type_a_field_of_nobody_and_a_forbidden_one():
    assert refused(changed("new_type", required=["x"])) == ["new_type.x: limits.yaml has it, and nothing says its type"]
    assert refused(changed("synthetic_note", required=["note_text", "x"])) == ["synthetic_note.x: limits.yaml requires it, and the contract does not have it"]
    assert refused(changed("new_type", required=[], numeric={"label": {}})) == ["new_type.label: the name of a column that no tool may show"]
    assert refused(changed("new_type", required=[], numeric={"event_id": {}}))[0] == "new_type.event_id: also a name of the envelope"


def test_a_schema_without_a_plain_type():
    with pytest.raises(event_contract.ContractError, match="without one plain type"):
        event_contract.from_schema({"title": "x", "properties": {"a": {"enum": ["b"]}}, "required": []})


def test_a_problem_writes_nothing(tmp_path, monkeypatch, capsys):
    def broken():
        raise event_contract.ContractError(["x.y: a problem"])

    monkeypatch.setattr(event_contract, "render", broken)
    assert event_contract.main(["--write"], tmp_path / "x.json") == 1
    assert "x.y: a problem" in capsys.readouterr().out and list(tmp_path.iterdir()) == []
