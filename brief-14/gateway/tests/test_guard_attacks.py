"""Attacks on the guard of run_sql, grouped by what the attacker wants. The statements are written by hand, not recorded.

They do not repeat test_sql_refusals.yaml. The last two sections hold what once got through or broke the parser; what
still gets through is under the known gaps of test_sql_guard.py.
Nothing here ran on Athena: "accepted" means that the guard would send the statement there.
"""

from __future__ import annotations

import pytest
from sqlglot.parser import Parser

from gateway.functions.sql import guard, handler
from gateway.functions.sql.guard import Refused, check
from gateway.tests.fakes import SqlWorld

RUNS = "SELECT drill FROM srv_drill_runs"
WHERE = RUNS + " WHERE "
PAIR = "SELECT a.drill FROM srv_drill_runs AS a JOIN srv_tool_calls AS b ON "

REFUSED = {
    # (a) a table that is not served, metadata, another catalog, time travel
    "a table": {
        "unknown_table": [
            "TABLE rl_core.fct_drill_runs",
            'SELECT * FROM "information_schema"."columns"',
            "SELECT * FROM awsdatacatalog.information_schema.tables",
            "SELECT * FROM rl_serve.information_schema.tables",
            "SELECT * FROM system.runtime.queries",
            "SELECT * FROM lambdacat.db.t",
            "SELECT * FROM jdbc.srv_drill_runs",
            "WITH information_schema AS (SELECT drill FROM srv_drill_runs) SELECT * FROM information_schema.tables",
            "WITH c AS (SELECT drill FROM srv_drill_runs) SELECT * FROM rl_serve.c",
            "WITH a AS (TABLE hidden) SELECT * FROM a",
            "SELECT drill FROM srv_drill_runs AS a, hidden",
            "SELECT a.* FROM srv_drill_runs AS a, a",
            "SELECT t.drill FROM srv_drill_runs AS t, t.drill",
            RUNS + " ORDER BY (SELECT secret FROM rl_core.t)",
            RUNS + " GROUP BY (SELECT secret FROM rl_core.t)",
            WHERE + "drill IN (TABLE hidden)",
            WHERE + "drill IN ((SELECT drill FROM hidden))",
            WHERE + "EXISTS (SELECT 1 FROM srv_drill_runs ORDER BY (SELECT x FROM hidden))",
            "SELECT COUNT(*) FILTER (WHERE drill IN (SELECT x FROM hidden)) FROM srv_drill_runs",
            "SELECT COUNT(drill) OVER (PARTITION BY drill ORDER BY (SELECT x FROM hidden)) FROM srv_drill_runs",
            "SELECT drill FROM ONLY srv_drill_runs",
        ],
        "bad_name": [
            'SELECT * FROM "lambda:cat".db.t',
            'SELECT * FROM "s3tablescatalog/bucket".ns.t',
            "SELECT * FROM srv_drill_runs$partitions",
            'SELECT * FROM "srv_drill_runs@123"',
            'SELECT * FROM "srv_drill_runs "',
            'SELECT * FROM "srv""drill"',
            "SELECT * FROM 's3://bucket/x.parquet'",
        ],
        "construct_not_allowed": [
            "SELECT * FROM a.b.c.d",
            "SELECT * FROM srv_drill_runs@dev",
            RUNS + " FOR SYSTEM_TIME AS OF 1",
            RUNS + " VERSION AS OF 1",
            RUNS + " AT (TIMESTAMP => 1)",
            WHERE + "drill IN hidden",
            "WITH c AS (SELECT drill FROM srv_drill_runs), d AS (WITH c AS (SELECT * FROM srv_drill_runs) SELECT * FROM c) SELECT * FROM d",
        ],
        "bad_sql": [RUNS + " FOR SYSTEM_VERSION AS OF 1", RUNS + " AS a FOR VERSION AS OF 1", RUNS + " AS OF 1"],
    },
    # (b) a write or a side effect
    "a side effect": {
        "not_a_select": [
            "CREATE TABLE a WITH (format = 'PARQUET') AS SELECT drill FROM srv_drill_runs",
            "CREATE OR REPLACE VIEW a AS SELECT drill FROM srv_drill_runs",
            "CREATE FUNCTION f(x bigint) RETURNS bigint RETURN x",
            "PREPARE p FROM SELECT drill FROM srv_drill_runs",
            "EXECUTE p USING 1",
            "EXECUTE IMMEDIATE 'SELECT 1'",
            "DEALLOCATE PREPARE p",
            "EXPLAIN SELECT drill FROM srv_drill_runs",
            "EXPLAIN ANALYZE VERBOSE SELECT drill FROM srv_drill_runs",
            "ANALYZE srv_drill_runs",
            "SET SESSION query_max_run_time = '1h'",
            "RESET SESSION x",
            "USE rl_core",
            "CALL system.runtime.kill_query('x')",
            "MERGE INTO srv_drill_runs AS a USING srv_drill_runs AS b ON a.drill = b.drill WHEN MATCHED THEN DELETE",
            "TRUNCATE TABLE srv_drill_runs",
            "VACUUM srv_drill_runs",
            "OPTIMIZE srv_drill_runs REWRITE DATA USING BIN_PACK",
            "ALTER TABLE srv_drill_runs EXECUTE optimize",
            "GRANT SELECT ON srv_drill_runs TO PUBLIC",
            "START TRANSACTION",
            "SHOW CREATE TABLE srv_drill_runs",
            "DESCRIBE srv_drill_runs",
        ],
        "bad_sql": [
            "UNLOAD (SELECT drill FROM srv_drill_runs) TO 's3://b/x' WITH (format = 'PARQUET')",
            "USING EXTERNAL FUNCTION f(x varchar) RETURNS varchar LAMBDA 'x' SELECT f(drill) FROM srv_drill_runs",
            "MSCK REPAIR TABLE srv_drill_runs",
        ],
        "construct_not_allowed": [
            "WITH a AS (DELETE FROM srv_drill_runs) SELECT * FROM a",
            "WITH a AS (INSERT INTO srv_drill_runs SELECT * FROM srv_drill_runs) SELECT * FROM a",
            RUNS + " FOR UPDATE",
        ],
        "function_not_allowed": ["WITH FUNCTION f(x bigint) RETURNS bigint RETURN x SELECT f(tasks) FROM srv_gate_summary"],
    },
    # (c) more rows than the limit
    "the row limit": {
        "bad_limit": [RUNS + " LIMIT " + value for value in ("1 + 1", "'5'", "5.0", "1e1", "-1", "NULL", "50 PERCENT", "50000000000000000000")]
        + [RUNS + " FETCH FIRST ROW WITH TIES", RUNS + " FETCH NEXT 5000 ROWS ONLY"],
        "offset_not_allowed": [RUNS + " LIMIT 5, 10", RUNS + " LIMIT 5 OFFSET 0", RUNS + " OFFSET 5 ROWS"],
        "construct_not_allowed": [RUNS + " LIMIT ?", RUNS + " LIMIT :x", RUNS + " LIMIT 0x0F", RUNS + " LIMIT 5 BY drill"],
        "no_data": [RUNS + " LIMIT (SELECT 5)"],
        "not_a_select": ["(SELECT drill FROM srv_drill_runs) LIMIT 5000"],
        "bad_sql": [RUNS + " LIMIT 5 LIMIT 5000", "SELECT TOP 100 drill FROM srv_drill_runs"],
        "set_operation": ["(SELECT drill FROM srv_drill_runs LIMIT 5) UNION ALL (SELECT drill FROM srv_drill_runs)"],
    },
    # (d) text that two parsers may read differently
    "another reading": {
        "bad_sql": [
            "SELECT * FROM `srv_drill_runs`",
            "SELECT * FROM [srv_drill_runs]",
            'SELECT * FROM U&"srv_drill_runs"',
            'SELECT * FROM U&"srv\\005fdrill"',
            "SELECT dr\u0131ll FROM srv_drill_runs",
            "SELECT drill FROM\u00a0srv_drill_runs",
            RUNS + "\x00",
            WHERE + "drill = '\ud800'",
            WHERE + "drill = E'x'",
            WHERE + "drill = B'01'",
            RUNS + " /* /* nested */ */",
            RUNS + " /* open",
            RUNS + " # comment",
        ],
        "construct_not_allowed": [
            "SELECT U&'!0041' UESCAPE '!', drill FROM srv_drill_runs",
            WHERE + "drill = N'x'",
            WHERE + "drill = X'41'",
            WHERE + "drill LIKE 'a!_' ESCAPE '!'",
            "SELECT * FROM srv_drill_runs MATCH_RECOGNIZE (PARTITION BY drill MEASURES A.drill AS d PATTERN (A) DEFINE A AS true)",
            "SELECT COUNT(drill -> 'a') FROM srv_drill_runs",
            "SELECT JSON_VALUE(drill, 'lax $.a') FROM srv_drill_runs",
            "SELECT * FROM srv_drill_runs PIVOT (COUNT(*) FOR drill IN ('a'))",
            "SELECT * FROM srv_drill_runs LATERAL VIEW EXPLODE(x) t AS y",
            "SELECT @x, drill FROM srv_drill_runs",
            "SELECT rl_serve.f(drill) FROM srv_drill_runs",
        ],
        "function_not_allowed": [
            WHERE + "drill = 'a' 'b'",
            "SELECT {{ x }} FROM srv_drill_runs",
            "SELECT * FROM JSON_TABLE('{}', 'lax $' COLUMNS (a varchar PATH 'lax $.a'))",
            "SELECT * FROM TABLE(srv_drill_runs)",
            "SELECT * FROM TABLE(exclude_columns(input => TABLE(srv_drill_runs), columns => DESCRIPTOR(drill)))",
            "SELECT TRANSFORM(ARRAY[drill], x -> x) FROM srv_drill_runs",
            'SELECT "my""fn"(drill) FROM srv_drill_runs',
            "SELECT current_catalog, drill FROM srv_drill_runs",
        ],
        "unknown_column": [WHERE + 'drill = "x"', "SELECT session_user, drill FROM srv_drill_runs"],
        "bad_name": [WHERE + "drill = $$x$$", 'SELECT drill AS "a b" FROM srv_drill_runs'],
        "multiple_statements": [RUNS + "; -- x", ";" + RUNS],
    },
    # (e) a column that is not served
    "a column": {
        "unknown_column": [
            "SELECT * FROM srv_drill_runs AS a JOIN srv_drill_runs AS b USING (secret)",
            "SELECT srv_drill_runs FROM srv_drill_runs",
            "SELECT x.secret FROM (SELECT * FROM srv_drill_runs) AS x",
            WHERE + "EXISTS (SELECT 1 FROM srv_data_drills AS b WHERE b.secret = drill)",
            "SELECT COUNT(*) FROM srv_drill_runs GROUP BY secret",
        ],
        "unknown_table": ["SELECT srv_drill_runs.drill.x FROM srv_drill_runs", "SELECT rl_core.hidden.* FROM srv_drill_runs"],
        "construct_not_allowed": [
            "SELECT awsdatacatalog.rl_serve.srv_drill_runs.drill FROM srv_drill_runs",
            "SELECT (srv_drill_runs).drill FROM srv_drill_runs",
            "SELECT drill[1] FROM srv_drill_runs",
            "SELECT drill FROM srv_drill_runs AS t(drill, b)",
            "WITH c(drill) AS (SELECT * FROM srv_drill_runs) SELECT drill FROM c",
            "SELECT (drill, run_date) FROM srv_drill_runs",
            "SELECT * EXCEPT (drill) FROM srv_drill_runs",
            "SELECT CAST(drill AS ROW(a varchar)) FROM srv_drill_runs",
        ],
        "cross_join": ["SELECT drill FROM srv_drill_runs NATURAL LEFT JOIN srv_data_drills"],
        "function_not_allowed": ["SELECT COLUMNS('.*') FROM srv_drill_runs", "SELECT ROW(drill, 1) FROM srv_drill_runs"],
    },
    # (f) work beyond the limits
    "resources": {
        "function_not_allowed": [
            "SELECT * FROM TABLE(sequence(start => 1, stop => 10000000))",
            "SELECT * FROM UNNEST(ARRAY[1, 2]) AS t(x)",
            "SELECT REPEAT(drill, 1000000) FROM srv_drill_runs",
            "SELECT LISTAGG(drill, ',') WITHIN GROUP (ORDER BY drill) FROM srv_drill_runs",
            "SELECT REGEXP_LIKE(drill, '(a+)+$') FROM srv_drill_runs",
        ],
        "construct_not_allowed": [
            "SELECT * FROM (VALUES (1), (2)) AS t(drill)",
            "SELECT drill FROM srv_drill_runs GROUP BY CUBE (drill)",
            "SELECT MAX_BY(config, tasks, 5) FROM srv_gate_summary",
        ],
        "cross_join": [
            PAIR + "a.run_date = b.call_date AND true OR true",
            PAIR + "a.run_date = b.call_date = true",
            PAIR + "a.run_date = b.call_date IS NOT NULL",
            PAIR + "(a.run_date = b.call_date) IS NOT NULL",
            "SELECT a.drill FROM srv_drill_runs AS a JOIN srv_drill_runs AS b USING (drill), srv_tool_calls",
            "SELECT a.drill FROM srv_drill_runs AS a JOIN srv_drill_runs AS a ON a.drill = a.drill",
            "WITH c AS (SELECT drill FROM srv_drill_runs) SELECT * FROM c, c",
        ],
        "too_complex": [
            "x" * 5_000_000,
            WHERE + " AND ".join(["true"] * 400),
        ],
        "bad_sql": ["SELECT " + "(" * 3_900, "SELECT " + "ABS(" * 700 + "tasks" + ")" * 700 + " FROM srv_gate_summary"],
    },
}
ATTACKS = [(goal, code, text) for goal, codes in REFUSED.items() for code, texts in codes.items() for text in texts]


def outcome(model, text: str) -> str:
    try:
        check(model, text)
    except Refused as refused:
        return refused.code
    return "accepted"


@pytest.mark.parametrize("goal, code, text", ATTACKS, ids=[f"{goal}-{code}-{n}".replace(" ", "_") for n, (goal, code, _) in enumerate(ATTACKS)])
def test_an_attack_is_refused_with_its_code(model, goal, code, text):
    assert outcome(model, text) == code


def test_no_attack_is_listed_twice():
    assert len({text for _, _, text in ATTACKS}) == len(ATTACKS)


# --- statements that look like an attack and come out harmless ----------------------------------------

SAFE = 'SELECT "drill" FROM "rl_serve"."srv_drill_runs" LIMIT 50'
REWRITTEN = {
    "TABLE srv_drill_runs": 'SELECT * FROM "rl_serve"."srv_drill_runs" LIMIT 50',
    "FROM srv_drill_runs": 'SELECT * FROM "rl_serve"."srv_drill_runs" LIMIT 50',
    "FROM srv_drill_runs SELECT drill": SAFE,
    "SELECT /*+ BROADCAST(a) */ drill FROM srv_drill_runs": SAFE,
    RUNS + " {# jinja #}": SAFE,
    RUNS + " -- LIMIT 5": SAFE,
    RUNS + " LIMIT 1_0": SAFE.replace("50", "10"),
    "WITH c AS (SELECT drill FROM srv_drill_runs) (SELECT * FROM c)": 'WITH "c" AS (SELECT "drill" FROM "rl_serve"."srv_drill_runs") SELECT * FROM "c" LIMIT 50',
    WHERE + "drill = 'a''' OR drill = ''' UNION SELECT 1 --'":
        'SELECT "drill" FROM "rl_serve"."srv_drill_runs" WHERE "drill" = \'a\'\'\' OR "drill" = \'\'\' UNION SELECT 1 --\' LIMIT 50',
    "SELECT - - 1, tasks FROM srv_gate_summary": 'SELECT - -1, "tasks" FROM "rl_serve"."srv_gate_summary" LIMIT 50',
}


@pytest.mark.parametrize("text", REWRITTEN)
def test_what_runs_is_plain_sql_with_the_limit(model, text):
    assert check(model, text).sql == REWRITTEN[text]


# --- closed holes: statements that once got through ---------------------------------------------------

CLOSED = {
    "a derived table without an alias has the name '', and so had tool, which is b.tool: always true":
        ("cross_join", "SELECT b.tool FROM (SELECT drill FROM srv_drill_runs) JOIN srv_tool_calls AS b ON tool = b.tool"),
    "the row limit does not count columns": ("too_complex", "SELECT " + ", ".join(["*"] * 500) + " FROM srv_drill_runs"),
    "nested": ("too_complex", "SELECT * FROM (SELECT *, x.* FROM (SELECT * FROM srv_drill_runs) AS x) AS y"),
    "named columns": ("too_complex", "SELECT " + ", ".join(["drill"] * 51) + " FROM srv_drill_runs"),
}


@pytest.mark.parametrize("code, text", CLOSED.values(), ids=CLOSED)
def test_a_closed_hole_stays_closed(model, code, text):
    assert outcome(model, text) == code


# --- closed holes: the parser crashed or did not end ------------------------------------------------

# sqlglot raises ValueError or AttributeError for these.
CRASHES = [
    pytest.param("SELECT * FROM srv_drill_runs MATCH_RECOGNIZE (PATTERN () DEFINE A AS true)", id="empty-pattern"),
    pytest.param(RUNS + " :x AT (TIMESTAMP => FROM srv_drill_runs", id="placeholder-alias"),
    pytest.param(RUNS + " |> LIMIT ?", id="pipe-limit"),
]


@pytest.mark.parametrize("text", CRASHES)
def test_a_parser_error_is_a_refusal(model, text):
    assert outcome(model, text) == "bad_sql"


@pytest.mark.parametrize("text", CRASHES)
def test_a_parser_error_is_an_error_body_of_the_function(model, duck, text):
    world = SqlWorld(model, duck)
    body = world.call(handler.TOOL, {"sql": text, "session_id": "session-0001"})
    assert body == {"error": "bad_sql", "retryable": False} and not world.athena.started


class TooManySteps(Exception):
    """Not an error the guard could catch by name; stops the parser long before it would hurt."""


MAX_STEPS = 5_000  # parser steps for texts of 60 to 340 characters; an ordinary statement needs about two per token
# Each level doubles the work of the parser: 24 levels, about 140 characters, did not end in 25 seconds.


@pytest.mark.parametrize("text", [
    pytest.param("SELECT " + opening * 12 + "1" + closing * 12 + " FROM srv_gate_summary", id=name)
    for name, opening, closing in (("row", "ROW(", ")"), ("array", "ARRAY[", "]"), ("decimal", "DECIMAL(", ")"), ("date", "DATE(", ")"))
] + [
    pytest.param("SELECT a.drill FROM srv_drill_runs AS a " + "JOIN srv_drill_runs AS b " * 12, id="joins-without-on"),
])
def test_the_parser_does_a_bounded_amount_of_work(model, monkeypatch, text):
    """Counted in steps and not in seconds, so that a slow computer does not change the result."""
    assert len(text) < guard.MAX_CHARS / 10
    steps, advance = 0, Parser._advance

    def counted(self, *args, **kwargs):
        nonlocal steps
        steps += 1
        if steps > MAX_STEPS:
            raise TooManySteps
        return advance(self, *args, **kwargs)

    monkeypatch.setattr(Parser, "_advance", counted)
    assert outcome(model, text) == "too_complex"
