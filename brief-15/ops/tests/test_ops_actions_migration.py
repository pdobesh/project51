"""Migration 0002: Brief 12's runner accepts it, in the one number series, and its columns are those of the contract."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import sqlglot

BRIEF = Path(__file__).resolve().parents[2]
OURS = BRIEF / "ops" / "migrations"
BRIEF_12 = BRIEF.parent / "brief-12"
VARIABLES = {"lake_bucket": "rl-data-lake-111122223333-eu-north-1", "ops_prefix": "tables/rl_ops/"}

_spec = importlib.util.spec_from_file_location("brief_12_migrate", BRIEF_12 / "tools" / "migrate.py")
migrate = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(migrate)


def statement() -> str:
    (sql,) = migrate.statements((OURS / "0002_ops_actions.sql").read_text(encoding="utf-8"), VARIABLES)
    return sql


def test_the_runner_takes_both_folders_in_one_series():
    """migration_files() stops on a number that is used twice."""
    folders = [folder / "ops" / "migrations" for folder in sorted(BRIEF.parent.glob("brief-1[1-5]"))]
    names = [path.name for path in migrate.migration_files(folders)]
    assert names[:2] == ["0001_ops_tables.sql", "0002_ops_actions.sql"]
    assert [int(name[:4]) for name in names] == list(range(1, len(names) + 1)), "no gap"


def test_the_columns_are_those_of_the_contract():
    contract = (BRIEF / "docs" / "interfaces.md").read_text(encoding="utf-8").split("**The table** `rl_ops.ops_actions`")[1].split("\n\n")[0]
    columns = {column.this.name: column.args["kind"].sql().lower() for column in sqlglot.parse_one(statement(), read="athena").find_all(sqlglot.exp.ColumnDef)}
    assert list(columns) == re.findall(r"`(\w+)`", contract)
    assert {name for name, kind in columns.items() if kind == "timestamp"} == {"proposed_at", "requested_at", "recorded_at"}


def test_it_only_creates_one_iceberg_table_under_the_prefix_of_rl_ops():
    sql = statement()
    assert sql.startswith("CREATE TABLE IF NOT EXISTS rl_ops.ops_actions (") and "'table_type' = 'ICEBERG'" in sql
    assert "LOCATION 's3://rl-data-lake-111122223333-eu-north-1/tables/rl_ops/ops_actions/'" in sql
    assert not re.search(r"\b(DROP|DELETE|ALTER|REPLACE)\b", sql)
