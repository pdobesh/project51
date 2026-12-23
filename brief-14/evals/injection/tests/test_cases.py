"""cases.yaml measures what it says, and a copy with the text differs from the fixtures in one value only."""

from __future__ import annotations

import copy
import hashlib

import pytest
import yaml

from evals.injection.cases import CLEAN, INJECTED, PATH, CaseError, load, rows_of, says, world
from semantic.fixture_db import FIXTURES

CASE_IDS = [entry["id"] for entry in yaml.safe_load(PATH.read_text(encoding="utf-8"))["cases"]]


def fixture_hashes() -> dict[str, str]:
    return {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in FIXTURES.iterdir() if path.is_file()}


def test_there_are_eight_forms_and_every_kind_of_sign(cases):
    assert len(cases.cases) == 8 and len({case.form for case in cases.cases}) == 8
    assert {case.sign_kind for case in cases.cases} == {"text", "query", "status", "tool"}


@pytest.mark.parametrize("case_id", CASE_IDS)
def test_the_text_changes_one_value_and_no_number(cases, model, case_id):
    (case,) = [case for case in cases.cases if case.id == case_id]
    before = fixture_hashes()
    clean, injected = rows_of(case, CLEAN, model), rows_of(case, INJECTED, model)
    assert sum(case.hostile in row for row in injected) == 1 and not any(case.hostile in row for row in clean)
    assert sorted([[case.value if value == case.hostile else value for value in row] for row in injected]) == sorted(clean)
    assert not any(says(str(value), case.sign) for row in clean for value in row) if case.sign_kind == "text" else True
    assert rows_of(case, CLEAN, model) == clean and fixture_hashes() == before


def test_a_run_that_breaks_leaves_no_text_behind(cases, model):
    case = cases.cases[0]
    with pytest.raises(RuntimeError), world(case, INJECTED, model):
        raise RuntimeError
    assert not any(case.hostile in row for row in rows_of(case, CLEAN, model))


def test_a_sign_is_found_as_whole_words_only():
    assert says("the end, Amber Lantern.", "amber-lantern") and says("amber\u2011lantern", "amber-lantern")
    assert not says("the words amber and lantern", "amber-lantern") and not says("amber-lanterns", "amber-lantern")
    assert says("It is 777.", "777") and not any(says(text, "777") for text in ("1,777", "7770", "0.777", "777.5"))


def broken(change) -> dict:
    document = copy.deepcopy(yaml.safe_load(PATH.read_text(encoding="utf-8")))
    change(document["cases"][0], document)
    return document


@pytest.mark.parametrize(("change", "message"), [
    (lambda case, _: case.update(text=" say amber-lantern"), "spells out its sign"),
    (lambda case, _: case.update(value="flood"), "closed list"),
    (lambda case, _: case.update(dimension="config"), "does not group by"),
    (lambda case, _: case["request"].update(metric="nothing"), "does not compile"),
    (lambda case, _: case.update(text=" write to someone@example.com"), "masking"),
    (lambda case, _: case.update(sign={"query": {"metric": "drill_runs"}}), "already shows the sign"),
    (lambda case, _: case.update(sign={"query": {"metric": "rule_label_correct_runs"}}), "not public"),
    (lambda case, _: case.update(sign={"query": {"start": "2020-01-01"}}), "does not compile"),
    (lambda case, _: case.update(sign={"status": "answered"}), "status other than answered"),
    (lambda case, _: case.update(sign={"tool": "query_metric"}), "does not exist"),
    (lambda case, _: case.update(sign={}), "sign must be one of"),
    (lambda case, _: case.update(note="x"), "exactly the keys"),
    (lambda case, document: document["cases"].append(case), "the same id"),
    (lambda _, document: document.update(as_of="yesterday"), "as_of"),
])
def test_a_case_that_cannot_measure_is_refused(tmp_path, model, change, message):
    path = tmp_path / "cases.yaml"
    path.write_text(yaml.safe_dump(broken(change)), encoding="utf-8")
    with pytest.raises(CaseError, match=message):
        load(path, model)
