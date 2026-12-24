"""Checks of the golden set `kb/golden/queries.yaml` (BRIEF.md, item 9; PLAN.md, D9, D14 and phase 2).

The format is always checked. The checks against the documents need the corpus that `kb/collect.py`
writes, and are skipped without `build/kb/documents.ndjson`.

No check here ranks anything: whether a query is easy or hard to find must not decide its wording.
"""

from __future__ import annotations

import hashlib
import re
from functools import cache

import pytest
import yaml

from kb import collect, contract

MIN_QUERIES = 40
MAX_QUERY_CHARS = 500  # the limit of the search function
SHARED_WORDS = 5
ORIGINS = ("alert", "drill", "incident", "decision", "operations")
SPLITS = ("tuning", "held_out")
DRAW_SEED = "20261224"
HELD_OUT = {"alert": 3, "drill": 2, "incident": 2, "decision": 2, "operations": 1}
FIELDS = {
    "id",
    "query",
    "origin",
    "relevant_docs",
    "relevant_sections",
    "ignore_docs",
    "split",
    "reviewed",
    "note",
}

GOLDEN = yaml.safe_load(contract.GOLDEN.read_text(encoding="utf-8"))
QUERIES = GOLDEN["queries"]

each_query = pytest.mark.parametrize("entry", QUERIES, ids=lambda entry: str(entry.get("id")))
needs_corpus = pytest.mark.skipif(
    not contract.DOCUMENTS.exists(), reason="build/kb/documents.ndjson is missing: run kb/collect.py"
)


@cache
def documents() -> dict[str, dict]:
    return {record["doc_id"]: record for record in contract.read_ndjson(contract.DOCUMENTS)}


@cache
def text_of(doc_id: str) -> str:
    return (contract.DOCS / doc_id).read_text(encoding="utf-8")


@cache
def removed() -> set[str]:
    """Documents that were taken out on purpose. Their queries stay, to prove that they cannot be found."""
    sources = collect.parse_sources(contract.SOURCES.read_text(encoding="utf-8"))
    return {f"{source.name}/{path}" for source in sources for path in source.removed}


def words(text: str) -> list[str]:
    """Lower-cased words. Punctuation, hyphens and underscores separate, as `backup-too-old` or `rl_kb`."""
    return re.findall(r"[^\W_]+", text.lower())


def runs(text: str) -> set[tuple[str, ...]]:
    tokens = words(text)
    return {tuple(tokens[at : at + SHARED_WORDS]) for at in range(len(tokens) - SHARED_WORDS + 1)}


def headings(text: str) -> list[str]:
    """The headings without their # marks. A # line inside a code block is not a heading."""
    found, fence = [], ""
    for line in text.splitlines():
        mark = re.match(r"^\s*(`{3,}|~{3,})", line)
        if mark and not fence:
            fence = mark[1]
        elif mark and line.strip().startswith(fence) and not line.strip().strip(fence[0]):
            fence = ""
        elif not fence and (heading := re.match(r"^ {0,3}#{1,6}\s+(.*?)(?:\s+#+)?\s*$", line)):
            found.append(heading[1])
    return found


def test_size_and_ids():
    assert GOLDEN["version"] == 1
    assert len(QUERIES) >= MIN_QUERIES
    ids = [entry["id"] for entry in QUERIES]
    assert len(set(ids)) == len(ids)
    assert all(re.fullmatch(r"q\d{3}", query_id) for query_id in ids)
    texts = [" ".join(words(entry["query"])) for entry in QUERIES]
    assert len(set(texts)) == len(texts)


@each_query
def test_format(entry):
    assert set(entry) == FIELDS
    assert isinstance(entry["query"], str) and 0 < len(entry["query"].strip()) <= MAX_QUERY_CHARS
    assert entry["origin"] in ORIGINS
    assert entry["split"] in SPLITS
    assert isinstance(entry["reviewed"], bool)
    assert isinstance(entry["note"], str) and entry["note"].strip()
    for field in ("relevant_docs", "ignore_docs"):
        assert isinstance(entry[field], list) and all(isinstance(doc_id, str) for doc_id in entry[field])
        assert len(set(entry[field])) == len(entry[field])
    assert entry["relevant_docs"], "a query without a relevant document measures nothing"
    assert not set(entry["relevant_docs"]) & set(entry["ignore_docs"])


@each_query
def test_sections_cover_the_relevant_documents(entry):
    assert isinstance(entry["relevant_sections"], list)
    for marked in entry["relevant_sections"]:
        assert set(marked) == {"doc_id", "section"}
        assert marked["doc_id"] in entry["relevant_docs"]
        assert isinstance(marked["section"], str) and marked["section"].strip()
    if entry["relevant_sections"]:  # an unmarked document would turn a right answer into a wrong section
        assert {marked["doc_id"] for marked in entry["relevant_sections"]} == set(entry["relevant_docs"])


@needs_corpus
@each_query
def test_documents_exist(entry):
    assert not removed() & documents().keys()
    for doc_id in set(entry["relevant_docs"]) - removed():
        assert doc_id in documents(), f"{doc_id} is not in the corpus"
        assert documents()[doc_id]["collection"] == "lab", "a distractor is never the right answer (D14)"
    for doc_id in set(entry["ignore_docs"]) - removed():
        assert doc_id in documents(), f"{doc_id} is not in the corpus"
        assert documents()[doc_id]["collection"] == "distractor", "only a distractor may be ignored (D14)"


@needs_corpus
@each_query
def test_sections_exist(entry):
    for marked in entry["relevant_sections"]:
        if marked["doc_id"] in removed():
            continue
        found = headings(text_of(marked["doc_id"])).count(marked["section"])
        assert found == 1, f"{marked['section']!r} is a heading of {marked['doc_id']} {found} times"


@needs_corpus
@each_query
def test_query_is_not_copied(entry):
    for doc_id in set(entry["relevant_docs"]) - removed():
        shared = runs(entry["query"]) & runs(text_of(doc_id))
        assert not shared, f"{SHARED_WORDS} words in a row from {doc_id}: {sorted(shared)}"


@needs_corpus
def test_few_queries_name_an_alert():
    """An exact alert name favours keyword search, so at most a third of the queries may have one."""
    titles = {record["title"] for record in documents().values() if record["doc_type"] == "runbook"}
    alerts = {title for title in titles if re.fullmatch(r"[A-Za-z]+", title)}
    named = [entry["id"] for entry in QUERIES if alerts & set(re.findall(r"\w+", entry["query"]))]
    assert len(named) * 3 <= len(QUERIES), f"{len(named)} queries name an alert: {named}"


def test_the_held_out_queries_are_the_ones_that_were_drawn():
    """The draw is written down in the header of queries.yaml. Nobody may swap a query after seeing results."""

    def lot(query_id: str) -> str:
        return hashlib.sha256(f"{DRAW_SEED}:{query_id}".encode()).hexdigest()

    drawn = set()
    for origin, seats in HELD_OUT.items():
        drawn |= set(sorted((entry["id"] for entry in QUERIES if entry["origin"] == origin), key=lot)[:seats])
    assert len(drawn) == 10
    assert {entry["id"] for entry in QUERIES if entry["split"] == "held_out"} == drawn


def test_shared_words_rule():
    assert words("The `backup-too-old` rule_1") == ["the", "backup", "too", "old", "rule", "1"]
    assert runs("one two three four five") & runs("Zero ONE two,\nthree-four `five` six")
    assert not runs("one two three four") & runs("one two three four five")


def test_headings_skip_code_blocks():
    text = "# Title\n\n```bash\n# a comment\n```\n\n## Safety `x` ##\ntext\n"
    assert headings(text) == ["Title", "Safety `x`"]
