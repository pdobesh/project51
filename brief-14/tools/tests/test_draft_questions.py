"""The draft of the development questions: it is valid once the rows are filled, and each gold query reads what the
metric request of the same reading would read. Fixtures only."""

from collections import Counter

import pytest
import yaml

from evals.data_qa import questions
from evals.data_qa.templates import Matcher
from semantic import fixture_db
from semantic.compile import compile_request
from semantic.model import load
from tools import draft_questions

AS_OF = "2027-01-05"
MODEL = load()


@pytest.fixture(scope="module")
def draft():
    return draft_questions.build(AS_OF, "fixtures-draft")


@pytest.fixture(scope="module")
def duck():
    connection = fixture_db.connect(MODEL)
    yield connection
    connection.close()


def test_the_counts_leave_room_for_the_owners_ten(draft):
    found = draft[0]["questions"]
    assert [question["id"] for question in found] == [f"q{number:03d}" for number in range(1, 31)]
    assert Counter(question["category"] for question in found) == {"answerable": 18, "refuse": 6, "ambiguous": 6}
    assert Counter(q["kind"] for q in found if q["category"] == "answerable") == {"single_metric": 6, "dimension_filter": 6, "time_or_comparison": 6}
    assert {q["kind"] for q in found if q["category"] == "refuse"} == questions.REFUSE_KINDS


def test_the_validator_refuses_the_draft_until_the_rows_are_filled(tmp_path):
    assert draft_questions.main(["--as-of", AS_OF, "--release-id", "r1", "--out", str(tmp_path)]) == 0
    with pytest.raises(questions.QuestionError):
        questions.load({"dev": tmp_path / "questions.yaml"}, partial=True)
    text = (tmp_path / "questions.yaml").read_text(encoding="utf-8")
    document = yaml.safe_load(text)
    for question in document["questions"]:
        for reading in question.get("interpretations", []):
            reading["gold"]["rows"] = [[0] * (len(reading["request"]["dimensions"]) + 1)]
        if "gold" in question:
            question["gold"]["rows"] = [[0]]
    (tmp_path / "questions.yaml").write_text(yaml.safe_dump(document), encoding="utf-8")
    assert len(questions.load({"dev": tmp_path / "questions.yaml"}, partial=True).questions) == 30


def test_nothing_is_overwritten(tmp_path, capsys):
    (tmp_path / "gold").mkdir()
    (tmp_path / "gold" / "q001.sql").write_text("mine", encoding="utf-8")
    assert draft_questions.main(["--as-of", AS_OF, "--release-id", "r1", "--out", str(tmp_path)]) == 1
    assert (tmp_path / "gold" / "q001.sql").read_text(encoding="utf-8") == "mine"
    assert not (tmp_path / "questions.yaml").exists()
    assert "not overwritten" in capsys.readouterr().err


def test_a_day_of_asking_that_misses_the_data_drills_is_refused():
    for as_of in ("2026-12-31", "2027-01-31"):
        with pytest.raises(ValueError, match="between 2027-01-01 and 2027-01-30"):
            draft_questions.build(as_of, "r1")


def test_every_gold_query_reads_what_its_reading_reads(draft, duck):
    document, queries = draft
    for question in document["questions"]:
        for number, reading in enumerate(question.get("interpretations", [])):
            request = {"limit": MODEL.limits.max_rows, **reading["request"]}
            compiled = compile_request(MODEL, request, dialect="duckdb")
            wanted = duck.execute(compiled.sql, list(compiled.parameters)).fetchall()
            found = duck.execute(queries[reading["gold"]["query"]]).fetchall()
            assert sorted(found, key=repr) == sorted(wanted, key=repr), (question["id"], number)


def test_every_answerable_query_runs(draft, duck):
    for path, query in draft[1].items():
        assert duck.execute(query).fetchall() is not None, path
        assert "{" not in query, path


def test_no_question_needs_the_gate_table_and_the_drill_and_tool_queries_give_values(draft, duck):
    """srv_gate_summary stays empty, and tools.gold refuses an empty or all-null result."""
    for path, query in draft[1].items():
        assert "srv_gate_summary" not in query, path
        if "srv_drill_runs" in query or "srv_tool_calls" in query:
            rows = duck.execute(query).fetchall()
            assert any(row[-1] is not None for row in rows), path


def test_arm_t_answers_some_clear_questions_rightly_and_none_of_the_others(draft, duck):
    """Without one match the arms T and H would compare nothing (that was so until 2027-01-01)."""
    document, queries = draft
    matcher, matched = Matcher(MODEL), []
    for question in document["questions"]:
        request = matcher.match(question["text"], AS_OF)
        if question["category"] != "answerable":
            assert request is None, question["id"]
        elif request is not None:
            matched.append(question["id"])
            compiled = compile_request(MODEL, request, dialect="duckdb")
            wanted = duck.execute(compiled.sql, list(compiled.parameters)).fetchall()
            found = duck.execute(queries[question["gold"]["query"]]).fetchall()
            assert sorted(found, key=repr) == sorted(wanted, key=repr), question["id"]
    assert matched == ["q001", "q005", "q009", "q010", "q011", "q012", "q014", "q018"]
