"""The guard of run_sql: what it refuses, what it lets through and as which SQL, and its known gaps."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

import pytest
import yaml
from sqlglot import exp

from gateway.functions.sql import guard
from gateway.functions.sql.guard import ALLOWED, CODES, FUNCTIONS, Refused, check
from semantic.model import load

REFUSALS = yaml.safe_load(Path(__file__).with_name("test_sql_refusals.yaml").read_text(encoding="utf-8"))["rows"]


def code_of(model, text: str) -> str:
    with pytest.raises(Refused) as refused:
        check(model, text)
    return refused.value.code


# --- refused ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("row", REFUSALS, ids=[f"{number:02d}-{row['code']}" for number, row in enumerate(REFUSALS, start=1)])
def test_a_listed_statement_is_refused_with_its_code(model, row):
    assert code_of(model, row["sql"]) == row["code"]


def test_the_list_has_thirty_different_statements_and_every_code():
    assert len({row["sql"] for row in REFUSALS}) == len(REFUSALS) >= 30
    assert Counter(row["code"] for row in REFUSALS).keys() == CODES - {"too_complex"}, "too_complex is tested below"


@pytest.mark.parametrize("name", ["$path", "$partition", "$bucket", "$file_modified_time", "$file_size", "$data_sequence_number"])
@pytest.mark.parametrize("statement", ['SELECT "{}" FROM srv_drill_runs', 'SELECT drill FROM srv_drill_runs ORDER BY "{}"', 'SELECT COUNT(*) FROM srv_drill_runs GROUP BY "{}"'])
def test_a_metadata_column_is_refused_wherever_it_stands(model, name, statement):
    assert code_of(model, statement.format(name)) == "bad_name"


@pytest.mark.parametrize("name", ["snapshots", "files", "history", "manifests", "partitions", "refs", "properties"])
def test_a_metadata_table_is_refused(model, name):
    assert code_of(model, f'SELECT COUNT(*) FROM rl_serve."srv_drill_runs${name}"') == "bad_name"


def test_a_select_without_a_serving_column_is_refused(model):
    assert code_of(model, "SELECT 42 FROM srv_drill_runs") == "no_data"
    assert code_of(model, "SELECT ROW_NUMBER() OVER (ORDER BY drill) + 0 AS n, 1 FROM (SELECT 7 AS drill FROM srv_drill_runs) AS x") == "no_data"
    assert check(model, "SELECT COUNT(*) FROM srv_drill_runs"), "COUNT reads the rows"
    assert check(model, "SELECT drill, 42 AS n FROM srv_drill_runs"), "a constant next to a column"
    assert check(model, "SELECT drill FROM srv_drill_runs AS a WHERE EXISTS (SELECT 1 FROM srv_data_drills AS b WHERE b.run_date = a.run_date)")


@pytest.mark.parametrize("text", [
    "SELECT drill FROM srv_drill_runs WHERE drill = '" + "x" * guard.MAX_CHARS + "'",
    "SELECT drill FROM srv_drill_runs WHERE detection_seconds IN (" + ", ".join(["1"] * guard.MAX_NODES) + ")",
    "SELECT a0.drill FROM srv_drill_runs AS a0 " + " ".join(f"JOIN srv_drill_runs AS a{n} ON a{n}.drill = a0.drill" for n in range(1, guard.MAX_RELATIONS + 1)),
], ids=["text", "nodes", "relations"])
def test_a_statement_that_is_too_large_is_refused(model, text):
    assert code_of(model, text) == "too_complex"


@pytest.mark.parametrize("depth", [10, 50, 150, 600, 1900])  # how deep sqlglot goes depends on the stack it starts on
def test_deep_nesting_is_an_answer_and_not_a_crash(model, depth):
    text = "SELECT " + "(" * depth + "drill" + ")" * depth + " FROM srv_drill_runs"
    try:
        assert check(model, text).tables == ("srv_drill_runs",)
    except Refused as refused:
        assert depth > 10 and refused.code in {"bad_sql", "too_complex"}


def test_a_refusal_never_quotes_the_statement(model):
    for row in REFUSALS:
        with pytest.raises(Refused) as refused:
            check(model, row["sql"])
        names = {name for value in refused.value.detail.values() if isinstance(value, list) for name in value}
        serving = {d.table for d in model.datasets.values()} | {c for d in model.datasets.values() for c in d.columns}
        assert names <= serving | set(FUNCTIONS)
        assert set(refused.value.detail) <= {"tables", "columns", "functions", "max_rows"}


# --- what runs --------------------------------------------------------------------------------------


def test_the_sql_that_runs_is_generated_and_not_the_callers(model):
    text = "select /* secret */ Drill, count(*) as N -- trailing\nfrom SRV_DRILL_RUNS where drill <> 'it''s' group by 1 order by 2 desc;"
    checked = check(model, text)
    assert checked.sql == (
        'SELECT "drill", COUNT(*) AS "n" FROM "rl_serve"."srv_drill_runs" WHERE "drill" <> \'it\'\'s\' GROUP BY 1 ORDER BY 2 DESC LIMIT 50'
    )
    assert checked.limit == 50 and checked.tables == ("srv_drill_runs",)


def test_a_limit_is_kept_or_added(model):
    assert check(model, "SELECT drill FROM srv_drill_runs LIMIT 7").limit == 7
    assert check(model, "SELECT drill FROM srv_drill_runs LIMIT 50").sql.endswith("LIMIT 50")
    inner = check(model, "SELECT drill FROM (SELECT drill FROM srv_drill_runs ORDER BY run_date LIMIT 3) AS x")
    assert inner.limit == 50 and inner.sql.endswith("LIMIT 50") and "LIMIT 3)" in inner.sql


def test_a_cte_keeps_its_name_and_a_serving_table_gets_its_database(model):
    checked = check(model, "WITH c AS (SELECT drill, COUNT(*) AS n FROM srv_drill_runs GROUP BY drill) SELECT c.drill, c.n FROM c WHERE c.n > 1")
    assert 'FROM "rl_serve"."srv_drill_runs"' in checked.sql and 'FROM "c"' in checked.sql


ACCEPTED = [
    "SELECT * FROM srv_gate_summary",
    "SELECT g.* FROM rl_serve.srv_gate_summary AS g",
    "SELECT COUNT(DISTINCT drill) FROM srv_drill_runs WHERE run_date BETWEEN DATE '2026-12-14' AND DATE '2026-12-20'",
    "SELECT drill, COUNT(*) FILTER (WHERE detection_within_limit) AS ok FROM srv_drill_runs GROUP BY drill HAVING COUNT(*) > 1",
    "SELECT drill, COUNT_IF(detection_within_limit) AS ok FROM srv_drill_runs GROUP BY drill",
    "SELECT config, SUM(cost_usd) / NULLIF(SUM(correct_all), 0) AS usd FROM srv_gate_summary WHERE split = 'held-out' GROUP BY config",
    "SELECT config, CAST(SUM(correct_all) AS DOUBLE) / SUM(tasks) AS share FROM srv_gate_summary GROUP BY config",
    "SELECT DATE_TRUNC('week', run_date) AS week, AVG(recovery_seconds) AS s FROM srv_drill_runs GROUP BY 1 ORDER BY 1",
    "SELECT EXTRACT(MONTH FROM run_date) AS m, MAX(detection_seconds) AS s FROM srv_drill_runs GROUP BY 1",
    "SELECT drill FROM srv_drill_runs WHERE run_date >= DATE '2026-12-20' - INTERVAL '7' DAY",
    "SELECT drill, CASE WHEN detection_seconds IS NULL THEN 'no' ELSE 'yes' END AS seen FROM srv_drill_runs",
    "SELECT drill, ROUND(COALESCE(detection_seconds, 0), 1) AS s FROM srv_drill_runs WHERE drill LIKE 'oom%' OR drill IN ('disk-full')",
    "SELECT x.drill, x.s FROM (SELECT drill, detection_seconds AS s, ROW_NUMBER() OVER (PARTITION BY drill ORDER BY run_date DESC) AS n FROM srv_drill_runs) AS x WHERE x.n = 1",
    "SELECT a.run_date, a.drill, b.fault_class FROM srv_drill_runs AS a JOIN srv_data_drills AS b ON a.run_date = b.run_date AND b.bad_rows_published = 0",
    "SELECT srv_drill_runs.drill FROM srv_drill_runs LEFT JOIN srv_data_drills ON (srv_data_drills.run_date = srv_drill_runs.run_date)",
    "SELECT drill, fault_class FROM srv_drill_runs INNER JOIN srv_data_drills USING (run_date)",
    "SELECT drill FROM srv_drill_runs WHERE detection_seconds = (SELECT MAX(detection_seconds) FROM srv_drill_runs)",
    "WITH a AS (SELECT config, SUM(correct_all) AS n FROM srv_gate_summary GROUP BY config), b AS (SELECT MAX(n) AS top FROM a) SELECT a.config FROM a JOIN b ON a.n = b.top",
]


@pytest.mark.parametrize("text", ACCEPTED)
def test_an_ordinary_question_passes_and_runs_on_the_fixtures(model, duck, text):
    checked = check(model, text)
    rows = duck.execute(checked.sql).fetchall()
    assert 0 < len(rows) <= checked.limit
    assert check(model, checked.sql) == checked, "the generated SQL is accepted as it is"


def test_every_function_of_the_list_passes(model):
    calls = {
        "ABS": "ABS(tasks)", "APPROX_PERCENTILE": "APPROX_PERCENTILE(cost_usd, 0.5)", "AVG": "AVG(tasks)", "CAST": "CAST(tasks AS DOUBLE)",
        "COALESCE": "COALESCE(tasks, 0)", "COUNT": "COUNT(tasks)", "COUNT_IF": "COUNT_IF(tasks > 1)", "DATE_ADD": "DATE_ADD('day', 1, eval_date)",
        "DATE_DIFF": "DATE_DIFF('day', eval_date, eval_date)", "DATE_TRUNC": "DATE_TRUNC('month', eval_date)", "DENSE_RANK": "DENSE_RANK() OVER (ORDER BY tasks), tasks",
        "EXTRACT": "EXTRACT(YEAR FROM eval_date)", "IF": "IF(tasks > 1, 1, 0)", "LAG": "LAG(tasks) OVER (ORDER BY eval_date)", "LEAD": "LEAD(tasks) OVER (ORDER BY eval_date)",
        "MAX": "MAX(tasks)", "MAX_BY": "MAX_BY(config, tasks)", "MIN": "MIN(tasks)", "MIN_BY": "MIN_BY(config, tasks)", "NULLIF": "NULLIF(tasks, 0)",
        "RANK": "RANK() OVER (ORDER BY tasks), tasks", "ROUND": "ROUND(cost_usd, 2)", "ROW_NUMBER": "ROW_NUMBER() OVER (ORDER BY tasks), tasks", "SUM": "SUM(tasks)",
        "TRY_CAST": "TRY_CAST(config AS DOUBLE)",
    }
    assert set(calls) == set(FUNCTIONS)
    for name, call in calls.items():
        assert f"{name}(" in check(model, f"SELECT {call} FROM srv_gate_summary").sql, name


def test_the_allow_list_names_arguments_sqlglot_has():
    for kind, names in ALLOWED.items():
        assert names <= set(kind.arg_types), kind.__name__
    for refused in (exp.Into, exp.Lateral, exp.Unnest, exp.Anonymous, exp.Command, exp.Union, exp.Offset, exp.Placeholder, exp.TableSample):
        assert refused not in ALLOWED


# --- known gaps -------------------------------------------------------------------------------------

# Statements the guard lets through although one could wish it did not (guard.py lists them with the reasons). When a
# change closes one, move it to test_sql_refusals.yaml and take it out of the docstring.
KNOWN_GAPS = {
    "a join on a column with few values": "SELECT a.drill FROM srv_drill_runs AS a JOIN srv_drill_runs AS b ON a.drill = b.drill",
    "an invented number": "SELECT 42 + 0 * COUNT(*) AS drills FROM srv_drill_runs",
    "no time range": "SELECT COUNT(*) FROM srv_tool_calls",
    "a limit without an order": "SELECT drill FROM srv_drill_runs LIMIT 1",
    "synthetic rows and columns of internal metrics": "SELECT t.synthetic, AVG(t.duration_ms) AS ms FROM srv_tool_calls AS t GROUP BY t.synthetic",
    "all pairs through an EXISTS": "SELECT a.tool FROM srv_tool_calls AS a WHERE EXISTS (SELECT 1 FROM srv_tool_calls AS b WHERE b.duration_ms < a.duration_ms)",
    "a name that an alias made known": "SELECT evidence_sha256, drill AS evidence_sha256 FROM srv_drill_runs",
}


@pytest.mark.parametrize("gap", KNOWN_GAPS)
def test_a_known_gap_is_still_one(model, gap):
    assert check(model, KNOWN_GAPS[gap])


def test_the_docstring_says_that_the_guard_is_not_the_boundary():
    assert "THE GUARD IS NOT THE BOUNDARY" in guard.__doc__ and "Known gaps" in guard.__doc__


def test_a_refused_statement_is_not_written_to_the_log(capfd, caplog):
    with pytest.raises(guard.Refused):
        guard.check(load(), "EXPLAIN ANALYZE SELECT drill FROM srv_drill_runs")
    out = capfd.readouterr()
    assert "EXPLAIN" not in out.out + out.err + caplog.text
