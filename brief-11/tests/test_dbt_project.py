"""Rules of the dbt project that a reader of one model would not see. Reads files only, needs no dbt."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
DBT = ROOT / "dbt"
SQL = sorted(path for folder in ("models", "macros", "tests") for path in (DBT / folder).rglob("*.sql"))
PROJECT = yaml.safe_load((DBT / "dbt_project.yml").read_text(encoding="utf-8"))
STAGING = {"drill_run": "stg_drill_runs", "eval_result": "stg_eval_results", "agent_run": "stg_agent_runs", "tool_call": "stg_tool_calls"}

# Written only by a macro in macros/xdb/: functions and types of one engine, and what decides between the engines.
ENGINE_ONLY = re.compile(
    r"\b(?:read_json\w*|read_ndjson|json_\w+|quantile_\w+|approx_\w+|percentile_\w+|median|strptime|strftime|date_format|date_parse"
    r"|from_iso8601_\w+|array_join|array_to_string|array_agg|string_agg|list_\w+|element_at|cardinality|transform|regexp_\w+|try_cast"
    r"|date_add|date_trunc|interval)\b|\$path|::|//|\btarget\.type\b|\bxdb_engine\b|\bat time zone\b", re.IGNORECASE)


def code(path: Path) -> str:
    """Without comments."""
    return re.sub(r"\{#.*?#\}|--[^\n]*", " ", path.read_text(encoding="utf-8"), flags=re.DOTALL)


def outside_xdb() -> list[Path]:
    return [path for path in SQL if path.parent.name != "xdb"]


def test_nothing_engine_specific_outside_the_xdb_macros():
    found = {path.name: hits for path in outside_xdb() if (hits := ENGINE_ONLY.findall(code(path)))}
    assert found == {}


@pytest.mark.parametrize("text", ["json_extract_scalar(payload, '$.a')", "median(x)", '"$path"', "x::int", "7 // 2", "{% if target.type == 'athena' %}"])
def test_the_guard_finds_engine_specific_sql(text):
    assert ENGINE_ONLY.search(text)


def test_columns_are_never_divided_without_the_macro():
    for path in outside_xdb():
        bare = re.sub(r"'[^'\n]*'|\"[^\"\n]*\"", "''", code(path))
        for left, right in re.findall(r"([\w.)]+)\s*/\s*([\w.(]+)", bare):
            # Brief 14 divides a double by 1000, which is the same on both engines
            assert (path.name, right) == ("srv_ingest_lag.sql", "1000"), (path.name, left, right)


def test_every_table_is_iceberg_and_has_a_unique_location():
    assert PROJECT["models"]["rl_data"]["+table_type"] == "iceberg"
    assert PROJECT["seeds"]["rl_data"]["+table_type"] == "iceberg"
    profile = (DBT / "profiles.yml").read_text(encoding="utf-8")
    assert re.search(r"^ +s3_data_naming: schema_table_unique$", profile, re.MULTILINE)
    # nothing below overrides them
    for path in [*SQL, *(DBT / "models").rglob("*.yml"), *(DBT / "seeds").rglob("*.yml")]:
        assert not re.search(r"\b(table_type|s3_data_naming|s3_tmp_table_dir)\s*[:=]", path.read_text(encoding="utf-8")), path.name


def test_no_account_and_no_credentials_in_the_profile():
    text = (DBT / "profiles.yml").read_text(encoding="utf-8")
    assert not re.search(r"[0-9]{12}", text)
    assert "env_var('RL_LAKE_BUCKET')" in text and "env_var('RL_RESULTS_BUCKET')" in text
    assert not re.search(r"access_key|session_token|aws_profile_name", text)


def test_the_macro_is_the_only_way_to_stg_events():
    direct = re.compile(r"ref\(\s*['\"]stg_events|source\(\s*['\"]rl_stg")
    assert [path.relative_to(DBT).as_posix() for path in SQL if direct.search(code(path))] == ["macros/stg_events.sql"]
    users = {path.stem for path in (DBT / "models").rglob("*.sql") if "stg_events()" in code(path)}
    assert users == {*STAGING.values(), "stg_data_drill_runs", "stg_kb_chunks"}


def test_each_staging_model_reads_its_own_type_and_none_the_free_text():
    for name in [*STAGING.values(), "stg_data_drill_runs"]:
        assert re.search(r"where event_type = '\w+'\s*$", code(DBT / "models" / "staging" / f"{name}.sql")), name
    assert "synthetic_note" not in "".join(code(path) for path in (DBT / "models").rglob("*.sql"))


@pytest.mark.parametrize("event_type", STAGING)
def test_staging_has_every_field_of_the_contract(event_type):
    schema = json.loads((ROOT / "contracts" / f"{event_type}-v1.schema.json").read_text(encoding="utf-8"))
    text = (DBT / "models" / "staging" / f"{STAGING[event_type]}.sql").read_text(encoding="utf-8")
    fields = dict(re.findall(r"'(\w+)': '(\w+)'", text))
    assert set(fields) == set(schema["properties"])
    allowed = {"boolean": {"bool"}, "integer": {"int"}, "number": {"num"}, "array": {"list", "length"}, "string": {"text", "time", "money"}}
    for name, rule in schema["properties"].items():
        kinds = rule.get("type", "string")
        kind = next(k for k in ([kinds] if isinstance(kinds, str) else kinds) if k != "null")
        assert fields[name] in allowed[kind], name


def test_core_tables_have_a_closed_list_of_columns_without_prompt_or_answer():
    columns = {}
    for model in yaml.safe_load((DBT / "models" / "core" / "core.yml").read_text(encoding="utf-8"))["models"]:
        assert "no_free_text" in model["data_tests"], model["name"]
        closed = next(test["exactly_these_columns"] for test in model["data_tests"] if isinstance(test, dict) and "exactly_these_columns" in test)
        columns[model["name"]] = closed["arguments"]["columns"]
    assert set(columns) == {path.stem for path in (DBT / "models" / "core").glob("*.sql")}
    text_like = re.compile(r"prompt|response(?!_finish_reasons)|answer|message|content(?!_sha256$)|text|summary|detail|note|proposal|payload"
                           r"|instruction|description|(arguments|request|evidence|result)$")
    assert not [(table, name) for table, names in columns.items() for name in names if text_like.search(name)]
    assert text_like.search("gen_ai_input_messages") and text_like.search("arguments") and not text_like.search("arguments_sha256")


def test_core_and_marts_have_a_contract_with_types_both_engines_know():
    models = {}
    for path in [*(DBT / "models" / "core").glob("*.yml"), *(DBT / "models" / "marts").glob("*.yml")]:
        for model in yaml.safe_load(path.read_text(encoding="utf-8"))["models"]:
            models[model["name"]] = model
    assert set(models) == {path.stem for folder in ("core", "marts") for path in (DBT / "models" / folder).glob("*.sql")}
    # A name here has to be valid in a cast on DuckDB and on Athena.
    types = {"varchar", "integer", "bigint", "double", "boolean", "timestamp", "decimal(38,18)"}
    for name, model in models.items():
        enforced = model.get("config", {}).get("contract", {}).get("enforced", False)
        assert enforced, name
        assert {column.get("data_type") for column in model["columns"]} <= types, name
        closed = [test["exactly_these_columns"] for test in model.get("data_tests", []) if "exactly_these_columns" in test]
        if closed:
            assert [column["name"] for column in model["columns"]] == closed[0]["arguments"]["columns"], name


def test_the_defaults_of_the_switches():
    assert PROJECT["vars"]["replaced_batches"] == []
    assert PROJECT["vars"]["excluded_sources"] == ["synthetic_drills"]


def test_dbt_hands_stg_events_over_together_with_the_rule_of_the_pipeline():
    """The rule on while dbt still builds the table means two writers. The rule off with dbt handed over is the way back."""
    variables = (ROOT.parent / "brief-12" / "infra" / "12-ingest" / "variables.tf").read_text(encoding="utf-8")
    rule = re.search(r'^variable "ingest_rule_enabled" \{$[^}]*?^\s*default\s*=\s*(true|false)\s*$', variables, re.MULTILINE)
    assert rule, "no default of ingest_rule_enabled found"
    assert rule[1] == "false" or PROJECT["vars"]["stg_events_external"] is True
