"""tools/check_athena_sql.py: what it accepts, and the whole project through it."""

from __future__ import annotations

import re

import pytest

sqlglot = pytest.importorskip("sqlglot")

from tools import check_athena_sql as check  # noqa: E402

DBT = check.ROOT / "dbt"


@pytest.mark.parametrize("sql", [
    "select json_extract_scalar(payload, '$.a') as a, \"$path\" as p from \"db\".\"rl_raw\".\"events\"",
    "select 'median(x) and a::b' as harmless -- quantile_cont(x)",
    "select 1 from read_ndjson('fixtures/ops/ops_batches.ndjson')",
])
def test_athena_sql_passes(sql):
    assert check.problem(sql) is None


@pytest.mark.parametrize("sql, reason", [
    ("select a, from where", "parse"), ("select 1; select 2", "2 statements"), ("", "0 statements"),
    ("select quantile_cont(x, 0.5) from t", "DuckDB only"), ("select x::int from t", "DuckDB only"),
    ("select strptime(x, '%Y') from t", "DuckDB only"), ("select * from read_json('a')", "DuckDB only"),
])
def test_other_sql_fails(sql, reason):
    assert reason in (check.problem(sql) or "")


@pytest.mark.parametrize("values", [[5], [1, 2], [3, 1, 2], [100, 130, 7, 9], [None, 4, None, 8, 1], [None], [0.5, 0.25, 7.75, 3, 3]])
@pytest.mark.parametrize("p", ["0.5", "0.95"])
def test_the_exact_percentile_of_athena_equals_duckdb(values, p):
    """The Athena text, translated by sqlglot, runs on DuckDB. It checks the formula, not Athena."""
    duckdb = pytest.importorskip("duckdb")
    macro = (DBT / "macros" / "xdb" / "xdb_percentile.sql").read_text(encoding="utf-8")
    athena = re.search(r"== 'athena' -%\}(.*?)\{%- else", macro, re.DOTALL).group(1).replace("{{ expr }}", "x").replace("{{ p }}", p)
    rows = ", ".join(f"({'null' if v is None else v})" for v in values)
    sql = sqlglot.transpile(f"select {athena} as r from (values {rows}) as t (x)", read="athena", write="duckdb")[0]
    expected = duckdb.sql(f"select quantile_cont(cast(x as double), {p}) from (values {rows}) as t (x)").fetchall()[0][0]
    assert duckdb.sql(sql).fetchall()[0][0] == (None if expected is None else pytest.approx(expected))


def test_every_compiled_model_and_data_test_is_athena_sql(tmp_path):
    pytest.importorskip("dbt.adapters.duckdb")
    files = check.compiled(check.compile_project(tmp_path))
    models = {name.split(".")[2] for name, (kind, _) in files.items() if kind == "model"}
    assert models == {path.stem for path in (DBT / "models").rglob("*.sql")}
    assert {name: why for name, (_, sql) in files.items() if (why := check.problem(sql))} == {}
    events = files["model.rl_data.stg_events"][1]
    assert '"$path"' in events and "from_iso8601_timestamp(occurred_at)" in events and "not in (select event_id" in events
