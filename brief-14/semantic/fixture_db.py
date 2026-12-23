"""The serving fixtures as a DuckDB database: the offline stand-in for rl_serve on Athena.

    connect(model) -> a DuckDB connection with one table per dataset, "<database>"."<table>"
    run(connection, compiled) -> the rows of a query compiled for the dialect "duckdb"

The tables are typed from the semantic file, not guessed from the CSV text, so a column that the file
calls a date is a DATE here as it is on Athena. Used by the compiler tests and by the evaluation's replay.
on_duckdb() turns the SQL compiled for Athena into text DuckDB runs, so a test can run the median of Athena too.
duckdb is imported here and nowhere else in semantic/, so the tool function's zip does not need it.
"""

from __future__ import annotations

from pathlib import Path

from semantic.compile import Compiled
from semantic.model import Model

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "serve"
DUCK_TYPES = {"string": "VARCHAR", "integer": "BIGINT", "double": "DOUBLE", "boolean": "BOOLEAN", "date": "DATE"}


def connect(model: Model, fixtures: Path = FIXTURES):
    import duckdb

    connection = duckdb.connect(":memory:")
    connection.execute(f'CREATE SCHEMA "{model.database}"')
    for dataset in model.datasets.values():
        columns = ", ".join(f"'{name}': '{DUCK_TYPES[kind]}'" for name, kind in dataset.columns.items())
        path = (fixtures / f"{dataset.table}.csv").as_posix()
        connection.execute(
            f'CREATE TABLE "{model.database}"."{dataset.table}" AS '
            f"SELECT * FROM read_csv('{path}', header = true, columns = {{{columns}}})"
        )
    return connection


def on_duckdb(athena_sql: str) -> str:
    """The same query for DuckDB: two functions have another name there, and `/` of two integers is `//`."""
    return (athena_sql.replace("ELEMENT_AT(", "LIST_EXTRACT(").replace("ARRAY_SORT(", "LIST_SORT(")
            .replace(" + 1) / 2)", " + 1) // 2)").replace(") / 2 + 1))", ") // 2 + 1))"))


def run(connection, compiled: Compiled) -> list[tuple]:
    if compiled.dialect != "duckdb":
        raise ValueError("compile with dialect='duckdb' to run on the fixtures")
    return connection.execute(compiled.sql, list(compiled.parameters)).fetchall()
