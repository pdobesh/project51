"""The gold rows come from the reviewed queries on the pinned release. Fixtures only, no AWS."""

import datetime as dt
import json
import sys
from types import SimpleNamespace

import pytest
import yaml

from evals.data_qa import questions
from gateway.tests.fakes import ClientError, FakeAthena
from semantic import fixture_db
from semantic.model import load
from tools import draft_questions, gold

AS_OF = "2027-01-05"
RELEASE = "r1"


class TypedAthena(FakeAthena):
    """FakeAthena that says the type of each column, as Athena does."""

    def start_query_execution(self, ClientRequestToken, **arguments):  # noqa: N803
        assert len(ClientRequestToken) >= 32
        return super().start_query_execution(**arguments)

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
    assert kept == 0 and filled + len(errors) == 35  # 18 answerable and the 17 readings of the 6 ambiguous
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


class Interrupted(TypedAthena):
    def start_query_execution(self, **arguments):
        raise KeyboardInterrupt


@pytest.mark.parametrize(("sql", "error"), [("SELECT 1", KeyboardInterrupt), ("DROP TABLE rl_serve.srv_drill_runs", gold.GoldError)])
def test_redo_that_ends_early_leaves_no_old_rows(tmp_path, duck, sql, error):
    path = one_question(tmp_path, sql, rows=[[7]])
    with pytest.raises(error):
        gold.fill(path, Parameters(), Interrupted(duck, running=0), redo=True)
    assert yaml.safe_load(path.read_text(encoding="utf-8"))["questions"][0]["gold"]["rows"] == []


def test_a_release_during_the_run_writes_nothing(tmp_path, duck):
    path = one_question(tmp_path, "SELECT 1 AS n")
    before = path.read_text(encoding="utf-8")

    class Moving(Parameters):
        def get_parameter(self, Name):  # noqa: N803
            found = super().get_parameter(Name=Name)
            self.release = "another"
            return found

    with pytest.raises(gold.GoldError, match="changed during the run"):
        gold.fill(path, Moving(), TypedAthena(duck, running=0))
    assert path.read_text(encoding="utf-8") == before


def test_redo_does_not_keep_the_old_rows_of_a_failed_query(tmp_path, duck):
    path = one_question(tmp_path, "SELECT drill FROM rl_serve.srv_drill_runs WHERE drill = 'no such drill'", rows=[[7]])
    filled, kept, errors = gold.fill(path, Parameters(), TypedAthena(duck, running=0), redo=True)
    assert (filled, kept, len(errors)) == (0, 0, 1)
    assert yaml.safe_load(path.read_text(encoding="utf-8"))["questions"][0]["gold"]["rows"] == []


def test_a_result_of_nothing_but_null_is_reported(tmp_path, duck):
    path = one_question(tmp_path, "SELECT SUM(bad_rows_published) FROM rl_serve.srv_data_drills WHERE run_date < DATE '2000-01-01'")
    filled, _, errors = gold.fill(path, Parameters(), TypedAthena(duck, running=0))
    assert filled == 0 and "only null" in errors[0]


def botocore_error(name, base="ConnectionError"):
    """Shaped like a botocore transport error: its module and the class it comes from."""
    parent = type(base, (Exception,), {"__module__": "botocore.exceptions"})
    return type(name, (parent,), {"__module__": "botocore.exceptions"})("text with rl_serve and account 111122223333")


class Flaky(TypedAthena):
    """`failures` maps (operation, query number) to how many times that call fails first."""

    def __init__(self, duck, failures, error=None):
        super().__init__(duck, running=0)
        self.failures, self.error, self.tokens = dict(failures), error or botocore_error("SSLError"), []

    def _trip(self, operation):
        key = (operation, len(self.started) + (operation == "start"))
        if self.failures.get(key):
            self.failures[key] -= 1
            raise self.error

    def start_query_execution(self, ClientRequestToken, **arguments):  # noqa: N803
        self.tokens.append(ClientRequestToken)
        self._trip("start")
        return super().start_query_execution(ClientRequestToken, **arguments)

    def get_query_execution(self, QueryExecutionId):  # noqa: N803
        self._trip("poll")
        return super().get_query_execution(QueryExecutionId)

    def get_query_results(self, QueryExecutionId, MaxResults):  # noqa: N803
        self._trip("results")
        return super().get_query_results(QueryExecutionId, MaxResults)


def two_questions(tmp_path):
    path = one_question(tmp_path, "SELECT COUNT(*) FROM rl_serve.srv_drill_runs")
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    document["questions"].append(dict(document["questions"][0], id="q002", gold={"query": "gold/q001.sql", "rows": []}))
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return path


def rows_of(path):
    return [question["gold"]["rows"] for question in yaml.safe_load(path.read_text(encoding="utf-8"))["questions"]]


@pytest.mark.parametrize("operation", ["start", "poll", "results"])
def test_a_transport_error_is_tried_again(tmp_path, duck, operation):
    athena = Flaky(duck, {(operation, 1): gold.ATTEMPTS - 1})
    assert gold.fill(one_question(tmp_path, "SELECT COUNT(*) FROM rl_serve.srv_drill_runs"), Parameters(), athena,
                     sleep=lambda _: None) == (1, 0, [])
    assert len(set(athena.tokens)) == 1 and len(athena.started) == 1


@pytest.mark.parametrize("operation", ["start", "poll", "results"])
def test_a_lasting_error_fails_that_question_and_keeps_the_others(tmp_path, duck, operation):
    path = two_questions(tmp_path)
    athena = Flaky(duck, {(operation, 2): gold.ATTEMPTS})
    filled, _, errors = gold.fill(path, Parameters(), athena, sleep=lambda _: None)
    assert filled == 1 and len(errors) == 1 and errors[0].startswith("q002") and "SSLError" in errors[0]
    assert "rl_serve" not in errors[0] and "111122223333" not in errors[0]
    first, second = rows_of(path)
    assert first and second == []
    assert len(athena.stopped) == (operation == "poll")


def test_a_client_error_is_not_tried_again(tmp_path, duck):
    athena = Flaky(duck, {("start", 2): 1}, ClientError("AccessDeniedException"))
    path = two_questions(tmp_path)
    filled, _, errors = gold.fill(path, Parameters(), athena, sleep=lambda _: None)
    assert filled == 1 and "AccessDeniedException" in errors[0] and len(athena.tokens) == 2
    assert rows_of(path)[0]


def test_an_unreadable_release_record_is_a_message_without_the_text_of_the_error(tmp_path, duck):
    class Broken:
        def get_parameter(self, Name):  # noqa: N803
            raise botocore_error("EndpointConnectionError")

    athena = TypedAthena(duck)
    with pytest.raises(gold.GoldError, match="release record cannot be read: EndpointConnectionError$"):
        gold.fill(one_question(tmp_path, "SELECT COUNT(*) FROM rl_serve.srv_drill_runs"), Broken(), athena)
    assert athena.started == []


def test_a_fetched_row_and_a_failure_end_in_a_non_zero_exit(tmp_path, duck, monkeypatch, capsys):
    athena = Flaky(duck, {("start", 2): gold.ATTEMPTS})
    clients = {"ssm": Parameters(), "athena": athena}
    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(Session=lambda **_: SimpleNamespace(client=clients.get)))
    monkeypatch.setattr(gold, "RETRY_SECONDS", 0.0)
    path = two_questions(tmp_path)
    assert gold.main(["--profile", "p", "--file", str(path)]) == 1
    assert "1 gold results written, 0 kept, 1 failed" in capsys.readouterr().out and rows_of(path)[0]
