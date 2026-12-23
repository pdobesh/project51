"""The migration runner on a fake Athena client, and the DDL itself (Trino parse, reserved words)."""

from __future__ import annotations

import re

import pytest
import sqlglot

from tools.migrate import MigrateError, main, migrate, migration_files, statements

VARS = {"lake_bucket": "rl-data-lake-111122223333-eu-north-1", "ops_prefix": "rl_ops/"}

# Trino reserved words that must not appear as bare column names (the ones a data engineer
# reaches for by habit).
RESERVED = {"rows", "order", "group", "table", "values", "from", "select", "where", "limit", "offset",
            "current_timestamp", "timestamp", "date", "interval", "end", "then", "case", "when", "with"}


class FakeAthena:
    def __init__(self, fail_on: int | None = None):
        self.queries: list[str] = []
        self.fail_on = fail_on
        self._polls: dict[str, int] = {}

    def start_query_execution(self, QueryString, WorkGroup, ResultConfiguration):
        assert WorkGroup == "rl-data-etl" and ResultConfiguration["OutputLocation"].startswith("s3://")
        self.queries.append(QueryString)
        return {"QueryExecutionId": f"q{len(self.queries)}"}

    def get_query_execution(self, QueryExecutionId):
        n = self._polls.get(QueryExecutionId, 0) + 1
        self._polls[QueryExecutionId] = n
        idx = int(QueryExecutionId[1:])
        if self.fail_on == idx:
            return {"QueryExecution": {"Status": {"State": "FAILED", "StateChangeReason": "boom"}}}
        state = "RUNNING" if n == 1 else "SUCCEEDED"
        return {"QueryExecution": {"Status": {"State": state}}}


def all_statements() -> list[str]:
    out = []
    for path in migration_files():
        out += statements(path.read_text(encoding="utf-8"), VARS)
    return out


def test_statements_split_and_render():
    sqls = all_statements()
    assert len(sqls) == 4
    assert sum(s.startswith("CREATE TABLE IF NOT EXISTS rl_ops.") for s in sqls) == 3
    assert sqls[-1].startswith("CREATE OR REPLACE VIEW rl_ops.v_batch_status")
    assert all("${" not in s and "--" not in s for s in sqls)
    assert "s3://rl-data-lake-111122223333-eu-north-1/rl_ops/ops_batches/" in sqls[0]


def test_ddl_parses_as_trino_and_avoids_reserved_column_names():
    for sql in all_statements():
        tree = sqlglot.parse_one(sql, read="trino")
        if sql.startswith("CREATE TABLE"):
            columns = [c.this.name for c in tree.find_all(sqlglot.exp.ColumnDef)]
            assert len(columns) >= 9, sql
            bad = [c for c in columns if c.lower() in RESERVED]
            assert not bad, f"reserved column names: {bad}"
            assert all(re.fullmatch(r"[a-z][a-z0-9_]*", c) for c in columns), columns
            assert len(set(columns)) == len(columns), "duplicate column"


def test_tables_are_iceberg_parquet():
    for sql in all_statements():
        if sql.startswith("CREATE TABLE"):
            assert "'table_type' = 'ICEBERG'" in sql and "'format' = 'parquet'" in sql


def test_ops_tables_match_the_plan():
    sqls = {re.search(r"rl_ops\.(\w+)", s).group(1): s for s in all_statements()}
    for col in ("batch_id", "object_sha256", "status", "label", "landed_at", "published_at", "snapshot_before",
                "snapshot_after", "lock_acquired_at", "lock_released_at", "recorded_at", "row_count"):
        assert re.search(rf"\b{col}\b", sqls["ops_batches"]), col
    for col in ("check_name", "event_type", "column_name", "severity", "failing_rows", "row_count", "metric_name",
                "metric_value", "limit_value"):
        assert re.search(rf"\b{col}\b", sqls["ops_dq_results"]), col
    for col in ("incoming_key", "quarantine_key", "stage", "failed_checks"):
        assert re.search(rf"\b{col}\b", sqls["ops_quarantine"]), col
    assert "label" not in sqls["ops_quarantine"], "written before the diagnoser runs"


def test_runner_waits_for_each_statement(monkeypatch):
    import tools.migrate as m
    monkeypatch.setattr(m.time, "sleep", lambda s: None)
    fake = FakeAthena()
    log: list[str] = []
    done = migrate(fake, VARS, "rl-data-etl", "s3://results/migrate/", log=log.append)
    assert [d[2] for d in done] == ["q1", "q2", "q3", "q4"]
    assert len(fake.queries) == 4 and len(log) == 4


def test_runner_stops_on_the_first_failure(monkeypatch):
    import tools.migrate as m
    monkeypatch.setattr(m.time, "sleep", lambda s: None)
    fake = FakeAthena(fail_on=2)
    with pytest.raises(MigrateError, match="q2: FAILED: boom"):
        migrate(fake, VARS, "rl-data-etl", "s3://results/migrate/", log=lambda s: None)
    assert len(fake.queries) == 2


def test_dry_run_calls_nothing():
    done = migrate(None, VARS, "rl-data-etl", "", dry_run=True, log=lambda s: None)
    assert len(done) == 4 and all(d[2] == "dry-run" for d in done)


def test_several_folders_run_in_sequence_order(tmp_path):
    other = tmp_path / "brief-15" / "ops" / "migrations"
    other.mkdir(parents=True)
    (other / "0002_ops_actions.sql").write_text("CREATE TABLE IF NOT EXISTS rl_ops.ops_actions (action_id string)\n", encoding="utf-8")
    files = migration_files([other, migration_files()[0].parent])
    assert [p.name for p in files] == ["0001_ops_tables.sql", "0002_ops_actions.sql"]
    done = migrate(None, VARS, "rl-data-etl", "", dry_run=True, log=lambda s: None, dirs=[other, files[0].parent])
    assert [d[0] for d in done] == ["0001_ops_tables.sql"] * 4 + ["0002_ops_actions.sql"]


def test_duplicate_or_malformed_sequence_stops_the_run(tmp_path):
    other = tmp_path / "m"
    other.mkdir()
    (other / "0001_again.sql").write_text("SELECT 1\n", encoding="utf-8")
    with pytest.raises(MigrateError, match="used twice"):
        migration_files([migration_files()[0].parent, other])
    (other / "0001_again.sql").unlink()
    (other / "notes.sql").write_text("SELECT 1\n", encoding="utf-8")
    with pytest.raises(MigrateError, match="NNNN_"):
        migration_files([other])


@pytest.mark.parametrize("variables", [
    {"lake_bucket": "Bad Bucket", "ops_prefix": "rl_ops/"},
    {"lake_bucket": "ok-bucket", "ops_prefix": "rl_ops"},          # prefix must end with /
    {"lake_bucket": "ok-bucket", "ops_prefix": "../x/"},
])
def test_variables_are_validated(variables):
    with pytest.raises(MigrateError):
        statements(migration_files()[0].read_text(encoding="utf-8"), variables)


def test_a_shortened_flag_is_refused(monkeypatch, capsys):
    """A permission rule that looks for --profile must not be missed by an abbreviation."""
    monkeypatch.setattr("sys.argv", ["migrate.py", "--lake-bucket", "test-lake-bucket", "--dry-run", "--prof", "someone"])
    with pytest.raises(SystemExit):
        main()
    assert "unrecognized arguments: --prof" in capsys.readouterr().err


def test_a_message_of_aws_loses_the_account():
    from tools.migrate import mask
    said = mask("User: arn:aws:sts::111122223333:assumed-role/x/y may not read s3://rl-data-lake-111122223333-eu-north-1/a")
    assert "111122223333" not in said and "arn:" not in said and "may not read" in said
