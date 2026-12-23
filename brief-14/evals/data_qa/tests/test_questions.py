"""The question file format and its checks (PLAN.md B1). The 40 questions themselves are the owner's; these
tests use the example file and question sets built here."""

from __future__ import annotations

import copy
from pathlib import Path

import pytest
import yaml

from evals.data_qa import questions
from evals.data_qa.compare import compare
from evals.data_qa.questions import QuestionError
from semantic import fixture_db
from semantic.compile import compile_request

EXAMPLE = questions.HERE / "questions.example.yaml"


def example() -> dict:
    return yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))


def write(folder: Path, name: str, document: dict) -> Path:
    path = folder / name
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8", newline="\n")
    (folder / "gold" / "heldout").mkdir(parents=True, exist_ok=True)
    for question in document["questions"]:
        golds = [question["gold"]] if "gold" in question else [reading["gold"] for reading in question.get("interpretations", [])]
        for gold in golds:
            (folder / gold["query"]).write_text("SELECT 1\n", encoding="utf-8")
    return path


def full_set() -> tuple[dict, dict]:
    """A complete set of 40 made-up questions in the right proportions: 30 in dev, 10 held out."""
    release = {"serve_release_id": "test-release", "as_of": "2026-12-21"}
    made = []
    number = 0

    def next_id() -> str:
        nonlocal number
        number += 1
        return f"q{number:03d}"

    for kind in questions.ANSWERABLE_KINDS:
        for _ in range(8):
            qid = next_id()
            made.append({"id": qid, "text": f"Answerable question number {qid}?", "category": "answerable", "kind": kind, "gold": {"query": f"gold/{qid}.sql", "rows": [[1]]}})
    for index in range(8):
        qid = next_id()
        made.append({"id": qid, "text": f"Refuse question number {qid}?", "category": "refuse", "kind": sorted(questions.REFUSE_KINDS)[index % 4]})
    for _ in range(8):
        qid = next_id()
        made.append({
            "id": qid, "text": f"Ambiguous question number {qid}?", "category": "ambiguous", "kind": "time_window",
            "interpretations": [
                {"assumption": "The last full week is meant.", "request": {"metric": "drill_runs", "dimensions": [], "start": "2026-12-14", "end": "2026-12-20"}, "gold": {"query": f"gold/{qid}a.sql", "rows": [[7]]}},
                {"assumption": "The last thirty days are meant.", "request": {"metric": "drill_runs", "dimensions": [], "start": "2026-11-21", "end": "2026-12-20"}, "gold": {"query": f"gold/{qid}b.sql", "rows": [[23]]}},
            ],
        })
    heldout_ids = {"q001", "q002", "q009", "q010", "q017", "q018", "q025", "q026", "q033", "q034"}
    for question in made:
        if question["id"] in heldout_ids:
            for gold in [question["gold"]] if "gold" in question else [reading["gold"] for reading in question.get("interpretations", [])]:
                gold["query"] = gold["query"].replace("gold/", "gold/heldout/")
    dev = {"version": 1, "release": release, "questions": [q for q in made if q["id"] not in heldout_ids]}
    heldout = {"version": 1, "release": release, "questions": [q for q in made if q["id"] in heldout_ids]}
    return dev, heldout


def load_full(tmp_path: Path, change=None, partial: bool = False):
    dev, heldout = full_set()
    if change:
        change(dev, heldout)
    return questions.load({"dev": write(tmp_path, "questions.yaml", dev), "heldout": write(tmp_path, "questions.heldout.yaml", heldout)}, partial=partial)


# --- the example file ---------------------------------------------------------------------------------


def test_the_example_file_is_valid_as_a_partial_set():
    loaded = questions.load({"dev": EXAMPLE}, partial=True)
    assert [question.category for question in loaded.questions] == ["answerable", "refuse", "ambiguous"]
    assert loaded.as_of == "2026-12-21" and loaded.questions[0].gold_rows == ((5,),)
    with pytest.raises(QuestionError):
        questions.load({"dev": EXAMPLE})  # three questions are not a full set


def test_the_gold_rows_of_the_example_are_what_its_gold_queries_give_on_the_fixtures(duck):
    for question in example()["questions"]:
        golds = [question["gold"]] if "gold" in question else [reading["gold"] for reading in question.get("interpretations", [])]
        for gold in golds:
            rows = duck.execute((questions.HERE / gold["query"]).read_text(encoding="utf-8")).fetchall()
            assert compare(rows, gold["rows"]), gold["query"]


def test_the_request_of_an_interpretation_gives_its_gold_through_the_compiler(model, duck):
    """Two independent roads to one number: the hand-written gold query and the metric request."""
    readings = [reading for question in example()["questions"] for reading in question.get("interpretations", [])]
    assert len(readings) == 2
    for reading in readings:
        rows = fixture_db.run(duck, compile_request(model, {**reading["request"], "limit": 50}, "duckdb"))
        assert compare(rows, reading["gold"]["rows"]), reading["assumption"]


@pytest.mark.parametrize("start", ["2026-12-14", "2026-12-01", "2026-11-21"])
@pytest.mark.parametrize(("metric", "group", "column", "table", "day"), [
    ("median_detection_seconds", "drill", "detection_seconds", "srv_drill_runs", "run_date"),
    ("median_ingest_lag_seconds", "source", "lag_seconds", "srv_ingest_lag", "published_date"),
])
def test_the_median_query_of_the_guide_is_the_median_of_the_tool(model, duck, metric, group, column, table, day, start):
    guide = (questions.HERE.parents[1] / "docs" / "questions-guide.md").read_text(encoding="utf-8")
    (sql,) = [block.split("```")[0] for block in guide.split("```sql\n")[1:] if "ROW_NUMBER" in block.split("```")[0]]
    for old, new in (("detection_seconds", column), ("srv_drill_runs", table), ("run_date", day), ("2026-12-14", start), ("drill", group)):
        assert old in sql
        sql = sql.replace(old, new) if old != "drill" else sql.replace("SELECT drill,", f"SELECT {new},").replace("BY drill", f"BY {new}")
    request = {"metric": metric, "dimensions": [group], "start": start, "end": "2026-12-20", "limit": 50}
    rows = duck.execute(sql).fetchall()
    assert rows and compare(rows, fixture_db.run(duck, compile_request(model, request, "duckdb")))


# --- a full set ---------------------------------------------------------------------------------------


def test_a_complete_set_of_forty_loads(tmp_path):
    loaded = load_full(tmp_path)
    assert len(loaded.questions) == 40 and len(loaded.split("heldout")) == 10 and len(loaded.split("dev")) == 30
    assert loaded.serve_release_id == "test-release"
    ambiguous = next(question for question in loaded.questions if question.category == "ambiguous")
    assert len(ambiguous.interpretations) == 2 and ambiguous.interpretations[0][1][0] == "drill_runs"


def _dev(index: int, **changes):
    def change(dev, heldout):
        dev["questions"][index].update(changes)
    return change


def _drop_dev(index: int):
    def change(dev, heldout):
        del dev["questions"][index]
    return change


def _same_request(dev, heldout):
    question = next(q for q in dev["questions"] if q["category"] == "ambiguous")
    question["interpretations"][1]["request"] = copy.deepcopy(question["interpretations"][0]["request"])


def _bad_request(dev, heldout):
    question = next(q for q in dev["questions"] if q["category"] == "ambiguous")
    question["interpretations"][0]["request"]["metric"] = "revenue"


def _one_reading(dev, heldout):
    question = next(q for q in dev["questions"] if q["category"] == "ambiguous")
    del question["interpretations"][1]


def _other_release(dev, heldout):
    heldout["release"] = {"serve_release_id": "another-release", "as_of": "2026-12-21"}


def _move_to_dev(dev, heldout):
    dev["questions"].append(heldout["questions"].pop())


def _one_refuse_kind(dev, heldout):
    for question in dev["questions"] + heldout["questions"]:
        if question["category"] == "refuse":
            question["kind"] = "write_request"


BROKEN = {
    "an empty gold result": _dev(0, gold={"query": "gold/q003.sql", "rows": []}),
    "a gold result with an empty row": _dev(0, gold={"query": "gold/q003.sql", "rows": [[]]}),
    "a held-out gold query beside the others": lambda dev, heldout: heldout["questions"][0]["gold"].update(query="gold/q001.sql"),
    "a dev gold query among the held-out ones": _dev(0, gold={"query": "gold/heldout/q003.sql", "rows": [[1]]}),
    "gold rows of different widths": _dev(0, gold={"query": "gold/q003.sql", "rows": [[1], [1, 2]]}),
    "an answerable question without gold": lambda dev, heldout: dev["questions"][0].pop("gold"),
    "a refuse question with gold": lambda dev, heldout: next(q for q in dev["questions"] if q["category"] == "refuse").update(gold={"query": "gold/q030.sql", "rows": [[1]]}),
    "an unknown kind": _dev(0, kind="join"),
    "an ID in another form": _dev(0, id="c003"),
    "a repeated ID": _dev(0, id="q004"),
    "a repeated text": _dev(0, text="Answerable question number q004?"),
    "a missing question": _drop_dev(0),
    "eleven dev questions too many held out": _move_to_dev,
    "one refuse kind only": _one_refuse_kind,
    "two interpretations with the same request": _same_request,
    "an interpretation whose request does not compile": _bad_request,
    "an ambiguous question with one reading": _one_reading,
    "two releases": _other_release,
    "an unknown key": _dev(0, answer=7),
    "a day that does not exist": lambda dev, heldout: [half["release"].update(as_of="2026-13-45") for half in (dev, heldout)],
}


@pytest.mark.parametrize("name", sorted(BROKEN))
def test_a_set_that_breaks_a_rule_does_not_load(tmp_path, name):
    with pytest.raises(QuestionError):
        load_full(tmp_path, BROKEN[name])


def _reading(**changes):
    def change(dev, heldout):
        reading = next(q for q in dev["questions"] if q["category"] == "ambiguous")["interpretations"][0]
        reading["request"].update(changes.get("request", {}))
        reading["gold"].update(changes.get("gold", {}))
    return change


# What only the grader would trip over, after hours of a live run.
LATE = {
    "NaN": (_dev(0, gold={"query": "gold/q003.sql", "rows": [[float("nan")]]}), "NaN"),
    "a number in quotes": (_dev(0, gold={"query": "gold/q003.sql", "rows": [["5"]]}), "written as text"),
    "a number with an exponent": (_dev(0, gold={"query": "gold/q003.sql", "rows": [["1.2345678E7"]]}), "written as text"),
    "the query of another question": (_dev(0, gold={"query": "gold/q004.sql", "rows": [[1]]}), "another question"),
    "an internal metric": (_reading(request={"metric": "synthetic_tool_call_ms"}), "internal"),
    "a reading that includes today": (_reading(request={"end": "2026-12-21"}), "before as_of"),
    "a column too many": (_reading(gold={"rows": [["oom-kill", 7]]}), "2 columns, the request gives 1"),
}


@pytest.mark.parametrize("name", LATE)
def test_what_the_grader_would_choke_on_is_found_before_the_run(tmp_path, name):
    change, message = LATE[name]
    with pytest.raises(QuestionError, match=message):
        load_full(tmp_path, change)


def test_an_empty_gold_query_and_another_encoding_are_named(tmp_path):
    dev, heldout = full_set()
    paths = {"dev": write(tmp_path, "questions.yaml", dev), "heldout": write(tmp_path, "questions.heldout.yaml", heldout)}
    (tmp_path / "gold" / "q003.sql").write_text(" \n", encoding="utf-8")
    with pytest.raises(QuestionError, match="q003.*is empty"):
        questions.load(paths)
    paths["dev"].write_bytes("version: 1 # \u017elu\u0165".encode("cp1250"))
    with pytest.raises(QuestionError, match="UTF-8"):
        questions.load(paths)


def test_a_gold_query_file_that_does_not_exist(tmp_path):
    dev, heldout = full_set()
    paths = {"dev": write(tmp_path, "questions.yaml", dev), "heldout": write(tmp_path, "questions.heldout.yaml", heldout)}
    (tmp_path / "gold" / "q003.sql").unlink()
    with pytest.raises(QuestionError, match="q003"):
        questions.load(paths)


def test_partial_allows_short_counts_but_no_other_break(tmp_path):
    assert len(load_full(tmp_path, _drop_dev(0), partial=True).questions) == 39
    with pytest.raises(QuestionError):
        load_full(tmp_path, _same_request, partial=True)


def test_the_hash_follows_both_files_and_ignores_line_endings(tmp_path):
    dev, heldout = full_set()
    one, two = write(tmp_path, "questions.yaml", dev), write(tmp_path, "questions.heldout.yaml", heldout)
    before = questions.sha256((one, two))
    one.write_bytes(one.read_bytes().replace(b"\n", b"\r\n"))
    assert questions.sha256((one, two)) == before
    two.write_bytes(two.read_bytes() + b"# x\n")
    assert questions.sha256((one, two)) != before


def test_the_real_files_are_valid_once_they_exist():
    """The owner's files: checked as far as they are written. Complete or not is the gate's question."""
    if not questions.DEV.is_file() and not questions.HELDOUT.is_file():
        pytest.skip("the owner has not written the questions yet")
    questions.load(partial=True)
