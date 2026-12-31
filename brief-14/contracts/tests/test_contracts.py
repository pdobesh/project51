"""The contracts against the two files they have to agree with: the semantic file and the tests of the dbt models.

datacontract-cli is not needed here and not installed in this environment; ci/contracts.sh runs it.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from contracts.check import FOLDER, REPO, SUFFIX, major
from semantic.model import load

SERVE_MODELS = REPO.parent / "brief-11" / "dbt" / "models" / "serve"  # the models a deployment builds
TYPES = {  # type in the semantic file -> (logicalType, physicalType in Athena)
    "string": ("string", "string"),
    "integer": ("integer", "bigint"),
    "double": ("number", "double"),
    "boolean": ("boolean", "boolean"),
    "date": ("date", "date"),
}


def read(path: Path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


CONTRACTS = {path.name.removesuffix(SUFFIX): read(path) for path in sorted((REPO / FOLDER).iterdir())}
DATASETS = {dataset.table: dataset for dataset in load().datasets.values()}
MODELS = {model["name"]: model for model in read(SERVE_MODELS / "serve.yml")["models"]}

every_table = pytest.mark.parametrize("table", sorted(DATASETS))


def columns(table: str) -> list[dict]:
    return CONTRACTS[table]["schema"][0]["properties"]


def dbt_tests(table: str) -> dict[str, dict[str, dict]]:
    """Column -> name of a dbt test -> its settings, {} for a test that is only a name."""
    return {
        column["name"]: {name: settings for test in column.get("data_tests", [])
                         for name, settings in (test.items() if isinstance(test, dict) else [(test, {})])}
        for column in MODELS[table]["columns"]
    }


def test_one_contract_per_serving_table():
    # iterdir() above also finds a file with another ending, which the check would not lint.
    assert set(CONTRACTS) == set(DATASETS) == set(MODELS)
    assert len({contract["id"] for contract in CONTRACTS.values()}) == len(CONTRACTS)


@every_table
def test_head_of_the_contract(table):
    contract = CONTRACTS[table]
    assert (contract["apiVersion"], contract["kind"], contract["status"]) == ("v3.1.0", "DataContract", "active")
    assert contract["id"] == f"rl_serve.{table}"
    assert major((REPO / FOLDER / f"{table}{SUFFIX}").read_text(encoding="utf-8")) == 1
    assert contract["team"]["name"] == "aws-reliability-lab" and "members" not in contract["team"]
    assert contract["description"]["purpose"] and contract["description"]["limitations"]
    [schema] = contract["schema"]
    assert (schema["name"], schema["physicalName"], schema["physicalType"]) == (table, table, "table")


@every_table
def test_columns_order_and_types_are_the_ones_of_the_semantic_file(table):
    found = [(column["name"], column["logicalType"], column["physicalType"]) for column in columns(table)]
    assert found == [(name, *TYPES[type_]) for name, type_ in DATASETS[table].columns.items()]


@every_table
def test_required_is_what_dbt_tests_for_null(table):
    tested = dbt_tests(table)
    for column in columns(table):
        assert column.get("required", False) is ("not_null" in tested.get(column["name"], {})), column["name"]


@every_table
def test_value_lists_are_the_ones_dbt_tests(table):
    tested = dbt_tests(table)
    for column in columns(table):
        rules = column.get("quality", [])
        dbt_test = tested.get(column["name"], {}).get("accepted_values")
        if dbt_test is None:
            assert rules == [], column["name"]
            continue
        [rule] = rules
        # Without a name the tool pairs the rules of two versions by position.
        assert rule["name"] == f"{column['name']}_is_known"
        assert (rule["type"], rule["metric"], rule["mustBe"]) == ("library", "invalidValues", 0)
        assert rule["arguments"] == {"validValues": dbt_test["arguments"]["values"]}


@every_table
def test_an_open_list_is_a_warning_in_dbt_and_in_the_contract(table):
    """An open list must not stop a build, and its contract says that another value can appear."""
    tested = dbt_tests(table)
    for column in columns(table):
        for rule in column.get("quality", []):
            severity = tested[column["name"]]["accepted_values"].get("config", {}).get("severity", "error")
            assert rule["severity"] == {"warn": "warning", "error": "error"}[severity.lower()], column["name"]
            is_open = rule["severity"] == "warning"
            assert ("Another value can appear" in rule["description"]) is is_open, column["name"]
            assert ("a value that is not in the list below" in " ".join(column["description"].split())) is is_open, column["name"]


@every_table
def test_partition_columns_are_the_ones_of_the_model(table):
    [text] = re.findall(r"serve_partitions\(\[(.*?)\]\)", (SERVE_MODELS / f"{table}.sql").read_text(encoding="utf-8"))
    expected = [re.sub(r"^(?:day|month)\((.*)\)$", r"\1", part) for part in re.findall(r"'([^']+)'", text)]
    marked = [column for column in columns(table) if column.get("partitioned")]
    assert [column["name"] for column in sorted(marked, key=lambda c: c["partitionKeyPosition"])] == expected
    assert sorted(column["partitionKeyPosition"] for column in marked) == list(range(1, len(marked) + 1))


@every_table
def test_every_column_says_what_it_means_and_when_it_is_null(table):
    for column in columns(table):
        text = column["description"]
        assert text.endswith("."), column["name"]
        assert column.get("required", False) or re.search(r"\bNull\b", text), f"{column['name']} can be null; say when"


@every_table
def test_the_promised_lag(table):
    [sla] = CONTRACTS[table]["slaProperties"]
    assert (sla["property"], sla["value"], sla["unit"]) == ("latency", 1, "d")
    assert sla["element"] == f"{table}.{DATASETS[table].time_column}"
    for words in ("Approved by the owner", "rl_stg.stg_events", "only while the lab runs", "no schedule"):
        assert words in sla["description"], words


def test_what_a_consumer_must_not_do_is_in_the_contract():
    said = {table: contract["description"]["limitations"] for table, contract in CONTRACTS.items()}
    assert "Never add up cost_usd over configurations" in said["srv_gate_summary"]
    assert "Do not compare seconds between drills" in said["srv_drill_runs"]
    assert "never count or add up real and synthetic rows together" in said["srv_tool_calls"]


def test_files_hold_no_account_address_or_link():
    for path in (REPO / FOLDER).iterdir():
        data = path.read_bytes()
        assert b"\r" not in data, path.name
        assert not re.search(rb"[0-9]{12}|@|https?://|arn:", data), path.name
