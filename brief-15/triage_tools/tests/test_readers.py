"""The queries of the live reader, as texts. test_athena_reader.py runs them."""

from __future__ import annotations

import re

import pytest
import sqlglot
import yaml

from triage_tools import assemble, readers, record_task, snapshot, vocabulary

BRIEF_12 = snapshot.ROOT.parent / "brief-12"
MIGRATION = BRIEF_12 / "ops" / "migrations" / "0001_ops_tables.sql"
COLUMN_QUERIES = {"column": readers.COLUMN_SQL, "history": readers.HISTORY_SQL, "values": readers.VALUES_SQL}
TEXTS = {
    "batch": readers.BATCH_SQL, "checks": readers.CHECKS_SQL, "recent": readers.RECENT_SQL, "validation": readers.VALIDATION_SQL,
    "fields": readers.FIELDS_SQL, "previous": readers.PREVIOUS_SQL,
    **{f"{name} of a field": readers.render(sql, "run", ["drill_run"]) for name, sql in COLUMN_QUERIES.items()},
    **{f"{name} of the envelope": readers.render(sql, "event_id", None) for name, sql in COLUMN_QUERIES.items()},
}


@pytest.mark.parametrize("name", TEXTS)
def test_no_query_takes_a_column_that_gives_the_label_away(name):
    """Every column is named, so a new column of a table never comes along. `stage` is a condition of one query, and
    that query takes the validator's list apart instead of returning it."""
    sql = TEXTS[name]
    assert "*" not in sql.replace("count(*)", "")
    if name == "validation":
        assert sql.count("failed_checks") == 2 and "json_parse(q.failed_checks)" in sql
        assert re.findall(r'AS "?(\w+)"?,?\n', sql.split("FROM (")[0]) == ["rule", "event_type", "field", "count", "detail"]
        sql = sql.replace("AND stage = 'validate'", "").replace("failed_checks", "")
    assert not [key for key in vocabulary.FORBIDDEN_KEYS if re.search(rf"\b{key}\b", sql)]


@pytest.mark.parametrize("name", TEXTS)
def test_every_query_reads_one_source(name):
    """Without the condition a query could return the events that name the class of every drill. Only the query that
    finds the source of a batch cannot have it, and it reads no event."""
    found = re.findall(r"FROM (rl_\w+\.\w+)\s+WHERE (.*?)(?=\n\s*\)|\nORDER BY|\Z)", TEXTS[name], re.S)
    assert len(found) == 1 == TEXTS[name].count("rl_")
    table, condition = found[0]
    assert table in ("rl_raw.events", "rl_ops.v_batch_status", "rl_ops.ops_dq_results", "rl_ops.ops_quarantine")
    assert condition.startswith("batch_id = ?" if name == "batch" else "source = ? AND ") and " OR " not in condition
    assert table != "rl_raw.events" or re.match(r"source = \? AND dt (= \?|IN \([?, ]+\))\s+AND ", condition), "or it reads every day"
    assert not any(source in TEXTS[name] for source in vocabulary.ANSWER_SOURCES)


def test_the_fields_query_reads_the_day_once():
    """Athena reads the table again for every mention of a WITH query. The limit of the workgroup is for one query, and a day has many batches."""
    found = sqlglot.parse_one(readers.FIELDS_SQL, read="trino")
    tables = [table.name for table in found.find_all(sqlglot.exp.Table)]
    assert sorted(tables) == ["batch", "events", "listed"]


def test_the_queries_ask_for_what_the_sections_read():
    assert set(assemble.BATCH) <= set(readers.BATCH_COLUMNS) and set(assemble.RECENT) <= set(readers.RECENT_COLUMNS)
    assert set(assemble.CHECK) | set(assemble.OWNER) <= set(readers.CHECK_COLUMNS)
    assert "check_name <> 'freshness'" in readers.CHECKS_SQL


def test_the_columns_are_those_of_brief_12():
    text = MIGRATION.read_text(encoding="utf-8")
    tables = {name: set(re.findall(r"^  (\w+) ", body, re.M)) for name, body in re.findall(r"CREATE TABLE IF NOT EXISTS (\S+) \((.*?)\n\)", text, re.S)}
    assert {*readers.BATCH_COLUMNS, *readers.RECENT_COLUMNS} <= tables["rl_ops.ops_batches"]
    assert set(readers.CHECK_COLUMNS) <= tables["rl_ops.ops_dq_results"]
    assert {"source", "dt", "batch_id", "stage", "failed_checks", "recorded_at"} <= tables["rl_ops.ops_quarantine"]


def test_the_envelope_is_that_of_the_contract():
    """A field that only the query has would be `added` in every batch, one that only the contract has `missing`."""
    contract = assemble.Contract.load(record_task.EVENT_FIELDS)
    assert {name: kind for name, (_, kind) in readers.ENVELOPE.items()} == {name: assemble._json_type(kind) for name, kind in contract.envelope.items()}


def test_the_history_is_as_long_as_that_of_the_check():
    limits = yaml.safe_load((BRIEF_12 / "checks" / "limits.yaml").read_text(encoding="utf-8"))
    assert readers.HISTORY_BATCHES == limits["history_batches"]


# --- the one value that gets into a text ---------------------------------------------------------------------


@pytest.mark.parametrize("name", ["", "Run", "1run", "a.b", "a b", "run'", "run') OR 1=1 --", "run\n", "$.run", "x" * 65, "žluť"])
def test_a_name_that_is_no_field_name_stays_out_of_the_query(name):
    for sql in COLUMN_QUERIES.values():
        with pytest.raises(readers.ReaderError, match="^column: wrong_name$"):
            readers.render(sql, name, ["drill_run"])


@pytest.mark.parametrize("name", ["run", "payload", "source", "batch_id", "event_id'"])
def test_a_name_that_is_not_in_the_envelope(name):
    """None means every row. As a payload field it would be empty in the rows of every other event type."""
    with pytest.raises(readers.ReaderError, match="^column: wrong_name$"):
        readers.render(readers.COLUMN_SQL, name, None)


def test_every_name_of_the_contract_can_be_asked_for():
    contract = assemble.Contract.load(record_task.EVENT_FIELDS)
    for event_type in contract.events:
        for name, (_, owners) in contract.columns({event_type}).items():
            for sql in COLUMN_QUERIES.values():
                text = readers.render(sql, name, owners)
                assert "${" not in text and text.count("contains(split(?, ','), event_type)") == (owners is not None)


@pytest.mark.parametrize("name", TEXTS)
def test_every_query_is_trino(name):
    assert len(sqlglot.parse(TEXTS[name], read="trino")) == 1
