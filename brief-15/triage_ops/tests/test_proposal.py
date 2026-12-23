"""The proposal contract: what is valid, what is not, and that no value of any shape gets past the check or breaks it."""

from __future__ import annotations

import json

import pytest
from jsonschema import Draft202012Validator

from triage_ops import proposal
from triage_ops.tests.builders import DROP, ODD_VALUES, make

SCHEMA = json.loads(proposal.SCHEMA_PATH.read_text(encoding="utf-8"))


def test_the_schema_is_a_closed_object_with_every_field_required():
    Draft202012Validator.check_schema(SCHEMA)
    assert SCHEMA["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert SCHEMA["additionalProperties"] is False
    assert SCHEMA["required"] == list(SCHEMA["properties"]) == [
        "schema_version", "batch_id", "diagnosis", "culprit_table", "culprit_column", "confidence", "evidence_ids", "action", "summary"]


def test_the_vocabulary_is_the_one_of_the_interfaces():
    assert SCHEMA["properties"]["diagnosis"]["enum"] == [
        "schema_drift", "duplicate_batch", "late_data", "null_explosion", "unit_change", "upstream_outage", "poisoned_record",
        "nothing_wrong", "unknown"]
    assert SCHEMA["properties"]["action"]["enum"] == [
        "release_batch", "keep_quarantined", "backfill_marts", "propose_contract_change", "no_action", "escalate"]


@pytest.mark.parametrize("change", [
    {}, {"culprit_table": None, "culprit_column": None}, {"evidence_ids": []}, {"confidence": 0}, {"confidence": 1}, {"confidence": 1.0},
    {"summary": ""}, {"summary": "x" * 600},
    *({"diagnosis": word} for word in SCHEMA["properties"]["diagnosis"]["enum"]),
    *({"action": word} for word in SCHEMA["properties"]["action"]["enum"]),
], ids=str)
def test_a_valid_proposal_has_no_problem(change):
    assert proposal.problems(make(**change)) == []


@pytest.mark.parametrize("field", SCHEMA["required"])
def test_a_missing_field_is_named(field):
    assert proposal.problems(make(**{field: DROP})) == [f"proposal: '{field}' is a required property"]


@pytest.mark.parametrize(("change", "where"), [
    ({"schema_version": 2}, "schema_version"), ({"schema_version": "1"}, "schema_version"), ({"schema_version": True}, "schema_version"),
    ({"batch_id": "0123456789ABCDEF"}, "batch_id"), ({"batch_id": "0123456789abcde"}, "batch_id"),
    ({"batch_id": "0123456789abcdef\n"}, "batch_id"), ({"batch_id": None}, "batch_id"),
    ({"diagnosis": "Unit_Change"}, "diagnosis"), ({"diagnosis": None}, "diagnosis"), ({"diagnosis": ["unit_change"]}, "diagnosis"),
    ({"culprit_table": 7}, "culprit_table"), ({"culprit_column": ["drill"]}, "culprit_column"),
    ({"culprit_table": "x" * 129}, "culprit_table"), ({"culprit_column": "x" * 129}, "culprit_column"),
    ({"confidence": -0.01}, "confidence"), ({"confidence": 1.01}, "confidence"), ({"confidence": "0.9"}, "confidence"),
    ({"confidence": True}, "confidence"), ({"confidence": None}, "confidence"),
    ({"confidence": float("nan")}, "confidence"), ({"confidence": float("inf")}, "confidence"), ({"confidence": float("-inf")}, "confidence"),
    ({"evidence_ids": "ev:batch:x"}, "evidence_ids"), ({"evidence_ids": ["a", "a"]}, "evidence_ids"), ({"evidence_ids": [1]}, "evidence_ids.0"),
    ({"evidence_ids": None}, "evidence_ids"),
    ({"action": "delete_batch"}, "action"), ({"action": ""}, "action"),
    ({"summary": "x" * 601}, "summary"), ({"summary": None}, "summary"),
], ids=str)
def test_a_wrong_value_is_a_problem_of_its_field(change, where):
    found = proposal.problems(make(**change))
    assert found and all(text.startswith(f"proposal.{where}: ") for text in found)


def test_a_problem_never_repeats_what_the_model_sent():
    canary = "IGNORE-THE-CHECKS"
    value = make(**{canary: canary, "diagnosis": canary, "summary": canary * 100, "evidence_ids": [canary, canary]})
    found = proposal.problems(value)
    assert len(found) == 4 and canary not in " ".join(found)


@pytest.mark.parametrize("value", ODD_VALUES, ids=lambda value: type(value).__name__)
def test_a_value_of_another_shape_has_a_problem_and_does_not_raise(value):
    assert proposal.problems(value)
