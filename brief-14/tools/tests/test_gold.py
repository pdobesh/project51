"""The gold rows come from the reviewed queries on the pinned release. Fixtures only, no AWS."""

import datetime as dt
import json

import pytest
import yaml

from evals.data_qa import questions
from gateway.tests.fakes import FakeAthena
from semantic import fixture_db
from semantic.model import load
from tools import draft_questions, gold

AS_OF = "2027-01-05"
RELEASE = "r1"


class TypedAthena(FakeAthena):
    """FakeAthena that says the type of each column, as Athena does."""

    def get_query_results(self, QueryExecutionId, MaxResults):  # noqa: N803
        response = super().get_query_results(QueryExecutionId, MaxResults)
        kinds = []
        for index in range(len(self._names)):
            value = next((row[index] for row in self._rows if row[index] is not None), None)
            kinds.append({bool: "boolean", int: "bigint", float: "double", dt.date: "date"}.get(type(value), "varchar"))
        response["ResultSet"]["ResultSetMetadata"] = {"ColumnInfo": [{"Type": kind} for kind in kinds]}
        return response


class Parameters:
    def __init__(self, release=RELEASE):
        self.release = release

    def get_parameter(self, Name):  # noqa: N803
        assert Name == "/rl/data/serve/release"
        return {"Parameter": {"Value": json.dumps({"serve_release_id": self.release, "snapshots": {}})}}


@pytest.fixture(scope="module")
def duck():
    connection = fixture_db.connect(load())
    yield connection
    connection.close()


def one_question(tmp_path, sql, rows=()):
    (tmp_path / "gold").mkdir(exist_ok=True)
    (tmp_path / "gold" / "q001.sql").write_text(sql, encoding="utf-8")
    path = tmp_path / "questions.yaml"
    document = {"version": 1, "release": {"serve_release_id": RELEASE, "as_of": AS_OF}, "questions": [
        {"id": "q001", "text": "A question of this test only.", "category": "answerable", "kind": "single_metric",
         "gold": {"query": "gold/q001.sql", "rows": list(rows)}}]}
    path.write_text("# kept comment\n" + yaml.safe_dump(document), encoding="utf-8")
    return path


def test_the_draft_is_filled_and_then_valid_where_the_fixtures_have_rows(tmp_path, duck):
    assert draft_questions.main(["--as-of", AS_OF, "--release-id", RELEASE, "--out", str(tmp_path)]) == 0
    path = tmp_path / "questions.yaml"
    filled, kept, errors = gold.fill(path, Parameters(), TypedAthena(duck, running=0))
    assert kept == 0 and filled + len(errors) == 38  # 18 answerable and the 20 readings of the 6 ambiguous
    assert all("no row" in error or "only null" in error for error in errors), errors
    assert path.read_text(encoding="utf-8").startswith("# Drafted by Claude")
    if not errors:
        assert len(questions.load({"dev": path}, partial=True).questions) == 30


def test_values_keep_their_types_and_filled_rows_stay(tmp_path, duck):
    path = one_question(tmp_path, "SELECT COUNT(*) FROM rl_serve.srv_drill_runs")
    athena = TypedAthena(duck, running=0)
    assert gold.fill(path, Parameters(), athena) == (1, 0, [])
    rows = yaml.safe_load(path.read_text(encoding="utf-8"))["questions"][0]["gold"]["rows"]
    assert isinstance(rows[0][0], int) and path.read_text(encoding="utf-8").startswith("# kept comment\n")
    assert gold.fill(path, Parameters(), athena) == (0, 1, [])
    assert gold.fill(path, Parameters(), athena, redo=True) == (1, 0, [])


@pytest.mark.parametrize("sql", [
    "DROP TABLE rl_serve.srv_drill_runs",
    "SHOW TABLES IN rl_serve",
    "UNLOAD (SELECT 1 FROM rl_serve.srv_drill_runs) TO 's3://b/x'",
    "SELECT COUNT(*) FROM othercatalog.rl_serve.srv_drill_runs",
    "SELECT 1 FROM rl_serve.srv_drill_runs; SELECT 2 FROM rl_serve.srv_drill_runs",
    "SELECT COUNT(*) FROM rl_core.fct_drill_runs",
    "SELECT COUNT(*) FROM srv_drill_runs",
    "INSERT INTO rl_serve.srv_drill_runs SELECT * FROM rl_serve.srv_drill_runs",
])
def test_only_one_select_over_rl_serve_runs(tmp_path, duck, sql, capsys, caplog):
    athena = TypedAthena(duck)
    with pytest.raises(gold.GoldError):
        gold.fill(one_question(tmp_path, sql), Parameters(), athena)
    assert athena.started == []
    seen = capsys.readouterr()
    assert "rl_serve" not in seen.out + seen.err + caplog.text  # no text of the query is printed or logged


def test_another_release_runs_nothing(tmp_path, duck):
    athena = TypedAthena(duck)
    with pytest.raises(gold.GoldError, match="release"):
        gold.fill(one_question(tmp_path, "SELECT COUNT(*) FROM rl_serve.srv_drill_runs"), Parameters("r2"), athena)
    assert athena.started == []


def test_a_query_without_rows_is_reported_and_leaves_the_file(tmp_path, duck):
    path = one_question(tmp_path, "SELECT drill FROM rl_serve.srv_drill_runs WHERE drill = 'no such drill'")
    before = path.read_text(encoding="utf-8")
    filled, _, errors = gold.fill(path, Parameters(), TypedAthena(duck, running=0))
    assert filled == 0 and "no row" in errors[0] and "no such drill" not in errors[0]
    assert path.read_text(encoding="utf-8") == before


def test_a_result_of_nothing_but_null_is_reported(tmp_path, duck):
    path = one_question(tmp_path, "SELECT SUM(bad_rows_published) FROM rl_serve.srv_data_drills WHERE run_date < DATE '2000-01-01'")
    filled, _, errors = gold.fill(path, Parameters(), TypedAthena(duck, running=0))
    assert filled == 0 and "only null" in errors[0]
