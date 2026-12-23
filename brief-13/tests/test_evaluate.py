"""The evaluation command on a small synthetic corpus. The real golden file is never read here."""

from __future__ import annotations

import json
import re

import pytest
import yaml

from kb import contract, evaluate
from kb.chunk import chunk_document

TOPICS = {
    "lab/backup.md": ("BackupTooOld", "The backup timer stopped.", "Start the timer again."),
    "lab/target.md": ("TargetDown", "Prometheus cannot scrape the target.", "Restart the exporter."),
    "lab/disk.md": ("DiskFull", "The root filesystem is nearly full.", "Remove old images."),
    "other/disk.md": ("NodeFilesystemFull", "The filesystem of the node is full.", "Remove dangling images."),
}


def make_chunks(topics: dict = TOPICS, chunker: str = "c1") -> list[dict]:
    chunks = []
    for doc_id, (title, meaning, fix) in topics.items():
        document = {
            "doc_id": doc_id,
            "git_sha": "a" * 40,
            "content_sha256": contract.sha256_text(meaning),
            "title": title,
            "doc_type": "runbook",
            "trust": "reviewed",
            "collection": "distractor" if doc_id.startswith("other") else "lab",
            "redactions": {},
        }
        text = f"# {title}\n\n## Meaning\n\n{meaning}\n\n## Mitigate\n\n{fix}\n"
        chunks += chunk_document(document, text, chunker)
    return chunks


def item(number: int, query: str, relevant: list[str], **changes) -> dict:
    return {
        "id": f"q{number:03}",
        "query": query,
        "origin": "alert",
        "relevant_docs": relevant,
        "ignore_docs": [],
        "split": None,
        "reviewed": False,
        "note": "synthetic",
    } | changes


def golden(items: list[dict]) -> list[evaluate.Query]:
    return evaluate.parse_golden({"version": 1, "queries": items})


def small_golden() -> list[dict]:
    return [
        item(1, "backup timer stopped", ["lab/backup.md"]),
        item(2, "target down", ["lab/target.md"], relevant_sections=[{"doc_id": "lab/target.md", "section": "Meaning"}]),
        item(3, "filesystem full", ["lab/disk.md"], split="held_out"),
    ]


def final_golden() -> list[dict]:
    """40 reviewed queries, ten of them held out: the only state that is not a draft."""
    return [
        item(n, "backup timer", ["lab/backup.md"], reviewed=True, split="held_out" if n > 30 else "tuning")
        for n in range(1, 41)
    ]


# --- draft and held-out safeguards ------------------------------------------------------------------


def test_draft_until_every_query_is_reviewed_and_ten_are_held_out():
    chunks = make_chunks()
    final = final_golden()
    report = evaluate.evaluate(chunks, golden(final))
    assert not report["draft"] and "DRAFT" not in evaluate.to_markdown(report)
    assert len(report["splits"]["tuning"]["queries"]) == 30

    one_unreviewed = [*final[:-1], final[-1] | {"reviewed": False}]
    nine_held_out = [*final[:-1], final[-1] | {"split": "tuning"}]
    eleven_held_out = [final[0] | {"split": "held_out"}, *final[1:]]
    for items in (one_unreviewed, nine_held_out, eleven_held_out):
        report = evaluate.evaluate(chunks, golden(items))
        markdown = evaluate.to_markdown(report)
        assert report["draft"] and markdown.startswith("**DRAFT")
        rows = [line for line in markdown.splitlines() if line.startswith("| tuning")]
        assert rows and all("DRAFT" in row for row in rows)


def test_a_query_without_split_is_tuning_in_a_draft_and_an_error_otherwise():
    report = evaluate.evaluate(make_chunks(), golden(small_golden()))
    assert report["draft"] and report["splits"]["tuning"]["queries"] == ["q001", "q002"]
    unlabelled = final_golden()
    unlabelled[4]["split"] = None
    with pytest.raises(evaluate.EvaluationError, match="q005"):
        evaluate.evaluate(make_chunks(), golden(unlabelled))


def test_held_out_queries_are_scored_only_on_request_and_the_output_says_so():
    queries = golden(small_golden())
    default = evaluate.evaluate(make_chunks(), queries)
    assert not default["held_out_looked_at"] and "held_out" not in default["splits"]
    assert "q003" not in json.dumps(default)
    assert "The 1 held-out queries were not scored in this run." in evaluate.to_markdown(default)

    asked = evaluate.evaluate(make_chunks(), queries, held_out=True)
    assert asked["held_out_looked_at"] and asked["splits"]["held_out"]["queries"] == ["q003"]
    assert asked["splits"]["tuning"] == default["splits"]["tuning"]
    markdown = evaluate.to_markdown(asked)
    assert "The 1 held-out queries were looked at in this run." in markdown and "| held out (1, DRAFT) | bm25 |" in markdown


# --- scoring ----------------------------------------------------------------------------------------


def test_scores_of_an_external_ranking():
    chunks = make_chunks()
    ids = {(chunk["doc_id"], chunk["section"]): chunk["chunk_id"] for chunk in chunks}
    rest = [ids["other/disk.md", "Meaning"], ids["other/disk.md", "Mitigate"], ids["lab/disk.md", "Meaning"]]
    ranking = {
        "q001": [ids["lab/backup.md", "Mitigate"], *rest],
        "q002": [*rest[:2], ids["lab/target.md", "Mitigate"], ids["lab/target.md", "Meaning"]],
    }
    report = evaluate.evaluate(chunks, golden(small_golden()), {"replay": ranking})
    assert list(report["splits"]["tuning"]["arms"]) == ["random", "bm25", "replay"]
    result = report["splits"]["tuning"]["arms"]["replay"]
    assert (result["hit_at_5"]["hits"], result["hit_at_5"]["of"]) == (2, 2)
    assert (result["section_hit_at_5"]["hits"], result["section_hit_at_5"]["of"]) == (1, 1)
    assert result["mrr_at_10"]["value"] == pytest.approx((1 + 1 / 3) / 2)
    assert result["ndcg_at_5"]["value"] == pytest.approx((1 + 1 / 2) / 2)  # 1 / log2(3 + 1) = 1/2
    assert [entry["first_relevant_rank"] for entry in result["per_query"]] == [1, 3]


def test_ignored_documents_do_not_count_in_any_arm():
    chunks = make_chunks()
    strict = golden([item(1, "filesystem of the node full", ["lab/disk.md"])])
    ignoring = golden([item(1, "filesystem of the node full", ["lab/disk.md"], ignore_docs=["other/disk.md"])])
    before = evaluate.evaluate(chunks, strict)["splits"]["tuning"]["arms"]
    report = evaluate.evaluate(chunks, ignoring)
    after = report["splits"]["tuning"]["arms"]
    assert before["bm25"]["per_query"][0]["first_relevant_rank"] > 1
    assert after["bm25"]["per_query"][0]["first_relevant_rank"] == 1
    # Random: 2 relevant of 8 chunks, then of 6.
    assert before["random"]["hit_at_5"]["expected_hits"] == pytest.approx(1 - 6 / 56)  # C(6,5) / C(8,5)
    assert after["random"]["hit_at_5"]["expected_hits"] == pytest.approx(1)  # only 4 chunks are not relevant
    assert "Queries with ignored documents: q001." in evaluate.to_markdown(report)


def test_an_arm_without_sections_shows_no_section_score():
    report = evaluate.evaluate(make_chunks(chunker="doc1"), golden(small_golden()))
    arms = report["splits"]["tuning"]["arms"]
    assert arms["bm25"]["section_hit_at_5"] is None and arms["random"]["section_hit_at_5"] is None
    assert "| n/a |" in evaluate.to_markdown(report)


def test_an_unknown_section_is_reported():
    items = [item(1, "x", ["lab/disk.md"], relevant_sections=[{"doc_id": "lab/disk.md", "section": "Meanings"}])]
    assert 'has the section "Meanings" (q001)' in evaluate.to_markdown(evaluate.evaluate(make_chunks(), golden(items)))


# --- missing documents (D7) -------------------------------------------------------------------------


def test_a_relevant_document_that_is_not_indexed_is_an_error():
    without = [chunk for chunk in make_chunks() if chunk["doc_id"] != "lab/backup.md"]
    with pytest.raises(evaluate.EvaluationError, match="q001: lab/backup.md"):
        evaluate.evaluate(without, golden(small_golden()))
    with pytest.raises(evaluate.EvaluationError, match="q001"):  # another excluded document does not hide it
        evaluate.evaluate(without, golden(small_golden()), exclude_docs=["lab/disk.md"])


def test_excluded_documents_give_the_same_queries_in_both_versions():
    old = make_chunks()
    new = [chunk for chunk in old if chunk["doc_id"] != "lab/backup.md"]
    for chunks in (old, new):
        report = evaluate.evaluate(chunks, golden(small_golden()), exclude_docs=["lab/backup.md"])
        assert report["splits"]["tuning"]["queries"] == ["q002"]
        assert report["excluded_queries"] == [{"id": "q001", "documents": ["lab/backup.md"]}]
        assert "Left out because of an excluded document: q001 (lab/backup.md)." in evaluate.to_markdown(report)


# --- input checks -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"ignored_docs": []}, "unknown keys"),
        ({"origin": "guess"}, "origin"),
        ({"split": "test"}, "split"),
        ({"reviewed": "yes"}, "reviewed"),
        ({"relevant_docs": []}, "empty"),
        ({"relevant_docs": ["a", "a"]}, "twice"),
        ({"relevant_docs": "lab/backup.md"}, "list"),
        ({"ignore_docs": ["lab/backup.md"]}, "both relevant and ignored"),
        ({"query": " "}, "query is empty"),
        ({"query": "x" * 501}, "500"),
        ({"relevant_sections": [{"doc_id": "lab/disk.md", "section": "Meaning"}]}, "not in relevant_docs"),
        ({"relevant_sections": ["Meaning"]}, "bad relevant_sections"),
    ],
)
def test_golden_file_is_checked(changes, message):
    with pytest.raises(evaluate.EvaluationError, match=message):
        golden([item(1, "backup", ["lab/backup.md"]) | changes])


def test_repeated_query_id_is_refused():
    with pytest.raises(evaluate.EvaluationError, match="q001"):
        golden([item(1, "a", ["x"]), item(1, "b", ["x"])])


def test_a_broken_ranking_is_refused():
    chunks = make_chunks()
    one = chunks[0]["chunk_id"]
    queries = golden(small_golden())
    for ranking, message in (
        ({"q001": [one]}, "no list for query q002"),
        ({"q001": [one, one], "q002": []}, "repeats"),
        ({"q001": ["unknown"], "q002": []}, "not in the input"),
    ):
        with pytest.raises(evaluate.EvaluationError, match=message):
            evaluate.evaluate(chunks, queries, {"replay": ranking})
    with pytest.raises(evaluate.EvaluationError, match="already in use"):
        evaluate.evaluate(chunks, queries, {"bm25": {}})


def test_chunks_of_two_chunkers_are_refused():
    with pytest.raises(evaluate.EvaluationError, match="more than one chunker"):
        evaluate.evaluate(make_chunks() + make_chunks(chunker="doc1"), golden(small_golden()))


# --- the command ------------------------------------------------------------------------------------


@pytest.fixture
def files(tmp_path):
    chunks, queries = tmp_path / "chunks.ndjson", tmp_path / "queries.yaml"
    contract.write_ndjson(chunks, make_chunks())
    queries.write_text(yaml.safe_dump({"version": 1, "queries": small_golden()}), encoding="utf-8")
    return ["--chunks", str(chunks), "--golden", str(queries)]


def test_command_prints_one_table_and_repeats_itself(files, tmp_path, capsys):
    outputs = []
    for name in ("a.json", "b.json"):
        assert evaluate.main([*files, "--json", str(tmp_path / name)]) == 0
        outputs.append((capsys.readouterr().out, (tmp_path / name).read_bytes()))
    assert outputs[0] == outputs[1]
    printed = outputs[0][0]
    assert sum(line.startswith("|---") for line in printed.splitlines()) == 1
    assert re.search(r"\| tuning \(2, DRAFT\) \| random \| expected \d\.\d of 2 \(\d to \d\) \|", printed)
    assert "| tuning (2, DRAFT) | bm25 | 2 of 2 (16 to 100 %) | 1 of 1 (2 to 100 %) |" in printed
    assert not re.search(r"\d\.\d+ ?%", printed)  # no percentages with decimals
    assert json.loads(outputs[0][1])["draft"] is True


def test_command_takes_a_ranking_file(files, tmp_path, capsys):
    ids = [chunk["chunk_id"] for chunk in make_chunks()]
    path = tmp_path / "replay.json"
    path.write_text(json.dumps({"q001": ids, "q002": ids}), encoding="utf-8")
    assert evaluate.main([*files, "--ranking", f"titan512={path}"]) == 0
    assert "| titan512 | 2 of 2" in capsys.readouterr().out


def test_command_reports_an_error_without_a_table(files, capsys):
    with pytest.raises(SystemExit) as stop:
        evaluate.main([*files, "--exclude-doc", "lab/backup.md", "--exclude-doc", "lab/target.md"])
    assert stop.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == "" and "no tuning query" in captured.err
