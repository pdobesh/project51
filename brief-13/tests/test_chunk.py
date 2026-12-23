"""The chunker: limits, no lost text, stable IDs. All documents here are synthetic."""

from __future__ import annotations

import random
import re

import pytest

from kb import chunk, contract

ALL = list(chunk.CHUNKERS)
FENCE = "`" * 3


def document(doc_id: str = "lab/runbooks/a.md", title: str = "BackupTooOld") -> dict:
    return {
        "doc_id": doc_id,
        "git_sha": "a" * 40,
        "content_sha256": "b" * 64,
        "title": title,
        "doc_type": "runbook",
        "trust": "reviewed",
        "collection": "lab",
        "redactions": {},
    }


def split(text: str, chunker: str = "c1", title: str = "BackupTooOld") -> list[dict]:
    return chunk.chunk_document(document(title=title), text, chunker)


def body(record: dict) -> str:
    return record["text"].split("\n\n", 1)[1]


def lost_lines(text: str, records: list[dict]) -> list[str]:
    """Non-blank source lines that are in no chunk. A line that had to be cut must have all its words."""
    texts = [record["text"] for record in records]
    whole = {line.rstrip() for text in texts for line in text.split("\n")}
    headings = {heading for record in records for heading in record["text"].split("\n\n")[0].split(" > ")}
    words = set(" ".join(texts).split())
    lost = []
    for line in chunk.source_lines(text):
        heading = re.match(r"#{1,6} (.+)", line)
        if not line.strip() or line.rstrip() in whole or (heading and heading[1] in headings):
            continue
        if any(line.strip() in text for text in texts) or (len(line) > 100 and set(line.split()) <= words):
            continue
        lost.append(line)
    return lost


SAMPLE = f"""---
title: Backup Too Old
weight: 20
---

# BackupTooOld

Severity: warning.

## Meaning

The newest backup is too old.

{FENCE}bash
# not a heading
systemctl status rl-backup.timer

## not a heading either
{FENCE}

## Diagnose

### On the node

1. Look at the timer.
2. Look at the log.

| Stage | Cause |
|---|---|
| `lock` | another backup runs |

## Empty section

## Drill

~~~text
{FENCE}
# still code
~~~

---

The end.
"""


def test_records_have_exactly_the_contract_fields():
    for chunker in ALL:
        for position, record in enumerate(split(SAMPLE, chunker)):
            assert tuple(record) == contract.CHUNK_FIELDS
            assert record["position"] == position
            assert record["chunker"] == chunker
            assert record["est_tokens"] == contract.est_tokens(record["text"])
            assert record["doc_content_sha256"] == "b" * 64
            assert record["chunk_id"] == contract.chunk_id("lab/runbooks/a.md", position, record["text"], chunker)


def test_c1_splits_at_headings_and_starts_with_the_path():
    records = split(SAMPLE)
    assert [record["heading_path"] for record in records] == [
        ["BackupTooOld"],
        ["BackupTooOld", "Meaning"],
        ["BackupTooOld", "Diagnose", "On the node"],
        ["BackupTooOld", "Drill"],
    ]
    for record in records:
        assert record["text"].startswith(" > ".join(record["heading_path"]) + "\n\n")
        assert record["section"] == record["heading_path"][-1]


def test_front_matter_is_dropped_and_a_rule_at_the_top_is_not():
    assert not any("weight: 20" in record["text"] for chunker in ALL for record in split(SAMPLE, chunker))
    assert chunk.source_lines("+++\ntitle = 'x'\n+++\ntext") == ["text"]
    ruled = "---\n\nFirst part: text.\n\n---\n\nSecond part."
    assert "First part: text." in split(ruled)[0]["text"]


def test_hash_in_a_code_block_is_not_a_heading():
    record = split(SAMPLE)[1]
    assert "# not a heading\n" in record["text"] and "## not a heading either" in record["text"]
    listed = f"# T\n\n- {FENCE}sh\n  # comment\n  {FENCE}\n\n## Next\n\ntext"
    assert [record["section"] for record in split(listed, title="T")] == ["T", "Next"]


def test_an_empty_heading_goes_to_the_text_above_it():
    records = split(SAMPLE)
    assert records[2]["text"].endswith("\n\n## Empty section")
    assert not any(record["section"] == "Empty section" for record in records)


def test_a_document_without_level_one_heading_gets_its_title():
    records = split("Intro.\n\n## Impact\n\nNone.", title="NodeDown")
    assert [(record["heading_path"], record["section"]) for record in records] == [
        (["NodeDown"], ""),
        (["NodeDown", "Impact"], "Impact"),
    ]
    assert records[1]["text"] == "NodeDown > Impact\n\nNone."


@pytest.mark.parametrize("chunker", ALL)
@pytest.mark.parametrize("text", ["", "\n \n", "---\ntitle: x\n---\n", "# BackupTooOld\n\n---\n"])
def test_no_chunk_without_text(chunker, text):
    assert split(text, chunker) == []


def test_headings_only_document_keeps_its_headings():
    (record,) = split("# BackupTooOld\n\n## One\n\n## Two")
    assert record["text"] == "BackupTooOld\n\n## One\n\n## Two"


def test_long_table_is_split_between_rows_and_repeats_its_header():
    rows = [f"| `stage-{n}` | cause {n} {'x' * 90} |" for n in range(40)]
    text = "# BackupTooOld\n\n## Causes\n\nThe table:\n\n| Stage | Cause |\n|---|---|\n" + "\n".join(rows)
    records = split(text)
    assert len(records) > 3
    assert "The table:\n\n| Stage | Cause |" in records[0]["text"]  # no chunk of the introduction alone
    for record in records:
        table = body(record).split("\n")[2:] if record is records[0] else body(record).split("\n")
        assert table[:2] == ["| Stage | Cause |", "|---|---|"]
        assert all(row in rows for row in table[2:])
    found = [line for record in records for line in record["text"].split("\n") if line in rows]
    assert found == rows


def test_long_code_block_repeats_its_fence():
    code = [f"command --number {n} --padding {'y' * 60}" for n in range(40)]
    records = split(f"# BackupTooOld\n\n{FENCE}bash\n" + "\n".join(code) + f"\n{FENCE}")
    assert len(records) > 2
    for record in records:
        lines = body(record).split("\n")
        assert lines[0] == FENCE + "bash" and lines[-1] == FENCE
    assert [line for record in records for line in body(record).split("\n")[1:-1]] == code


def test_code_and_tables_that_fit_are_never_split():
    code = f"{FENCE}\n" + "\n".join(f"line {n} {'z' * 40}" for n in range(20)) + f"\n{FENCE}"
    for before in range(0, 1100, 100):
        records = split(f"# BackupTooOld\n\n{'w' * before} text\n\n{code}\n\nAfter.")
        assert sum(code in record["text"] for record in records) == 1


def test_a_single_long_line_is_cut_at_the_limit_between_words():
    words = [f"word{n}" for n in range(600)]
    records = split("# BackupTooOld\n\n" + " ".join(words))
    assert " ".join(body(record) for record in records).split() == words
    assert all(len(record["text"]) > chunk.LIMIT - 20 for record in records[:-1])
    solid = "q" * 3000
    records = split("# BackupTooOld\n\n" + solid)
    assert "".join(body(record) for record in records) == solid


def test_a_list_is_split_between_items_and_keeps_its_introduction():
    items = [f"- Do this thing number {n}, which takes\n  a second line {'v' * 60}." for n in range(11)]
    text = "# BackupTooOld\n\n" + "before " * 60 + "\n\n**What not to do**\n\n" + "\n".join(items)
    records = split(text)
    assert len(records) == 2
    assert "**What not to do**\n\n- Do this thing number 0" in records[0]["text"]
    assert body(records[1]).startswith("- Do this thing")


def test_a_very_long_heading_path_is_shortened_but_not_lost():
    long = "Heading " + " ".join(f"word{n}" for n in range(100))
    records = split(f"# {long}\n\n## Second\n\ntext\n\n## Third\n\nmore")
    assert all(len(record["text"]) <= chunk.LIMIT for record in records)
    assert lost_lines(f"# {long}", records) == []
    assert records[-1]["heading_path"] == [long, "Third"]


def _random_document(rng: random.Random) -> str:
    def words(low: int, high: int) -> str:
        return " ".join(f"w{rng.randrange(10**6)}" for _ in range(rng.randint(low, high)))

    parts = [f"# Title {words(1, 3)}"] if rng.random() < 0.8 else []
    parts.append(words(1, 5))  # a document of nothing but a title gives no chunk, see the test above
    for _ in range(rng.randint(1, 25)):
        kind = rng.choice(["heading", "heading", "text", "text", "wrapped", "list", "code", "table", "rule", "intro"])
        if kind == "heading":
            parts.append(f"{'#' * rng.randint(1, 5)} {words(1, 6)}")
        elif kind == "text":
            parts.append(words(1, 300))
        elif kind == "wrapped":
            parts.append("\n".join(words(4, 12) for _ in range(rng.randint(1, 30))))
        elif kind == "list":
            parts.append("\n".join(f"- {words(1, 30)}\n  {words(1, 10)}" for _ in range(rng.randint(1, 15))))
        elif kind == "code":
            lines = [rng.choice(["", f"# {words(1, 5)}", words(1, 20)]) for _ in range(rng.randint(1, 60))]
            parts.append("\n".join([FENCE + "sh", *lines, FENCE]))
        elif kind == "table":
            rows = [f"| {words(1, 4)} | {words(1, 60)} |" for _ in range(rng.randint(1, 20))]
            parts.append("\n".join([f"| {words(1, 2)} | {words(1, 2)} |", "|---|---|", *rows]))
        elif kind == "rule":
            parts.append("---")
        else:
            parts.append(words(1, 8) + ":")
    return rng.choice(["\n\n", "\n\n\n"]).join(parts) + "\n"


@pytest.mark.parametrize("chunker", ALL)
def test_generated_documents_lose_nothing_and_stay_under_the_limit(chunker):
    rng = random.Random(13)
    limit = chunk.DOC_LIMIT if chunker == "doc1" else chunk.LIMIT
    for number in range(60):
        text = _random_document(rng)
        title = re.match(r"# (.+)", text)
        records = split(text, chunker, title=title[1] if title else "The file name")
        assert records == split(text, chunker, title=title[1] if title else "The file name")
        assert len({record["chunk_id"] for record in records}) == len(records)
        assert all(len(record["text"]) <= limit for record in records), number
        if chunker != "doc1" or not chunk.doc_chars_cut(document(), text):
            assert lost_lines(text, records) == [], number
        if chunker == "c1":
            for record in records:
                assert record["text"].startswith(" > ".join(record["heading_path"])[: chunk.MAX_HEAD - 3].rstrip())
                assert any(char.isalnum() for char in body(record)), number


def test_no_chunk_of_a_heading_alone_beside_a_full_block():
    """The block above or below a heading line may fill a chunk to the last characters."""
    for length in range(chunk.LIMIT - 60, chunk.LIMIT + 5):
        text = f"# BackupTooOld\n\n{'n' * (length // 2)} {'m' * (length // 2)}\n\n## Nothing here\n"
        for chunker in ("c1", "para1"):
            records = split(text, chunker)
            assert lost_lines(text, records) == []
            for record in records:
                lines = [line for line in body(record).split("\n") if line.strip()]
                assert not all(line.startswith("#") for line in lines), length


def test_fixed_chunks_overlap_and_cover_the_text():
    words = [f"w{n}" for n in range(1500)]
    records = split("# Other heading\n\n" + " ".join(words), "fixed1", title="Doc")
    for left, right in zip(records, records[1:]):
        shared = body(right)[: chunk.OVERLAP]
        assert shared in left["text"] and len(shared) == chunk.OVERLAP
        assert len(left["text"]) > chunk.LIMIT - 10
    assert lost_lines(" ".join(words), records) == []


@pytest.mark.parametrize("chunker", ["fixed1", "para1", "doc1"])
def test_other_arms_start_with_the_title_exactly_once(chunker):
    text = "# BackupTooOld\n\n" + "\n\n".join(f"## Part {n}\n\n" + f"text{n} " * 80 for n in range(8))
    for record in split(text, chunker):
        assert record["text"].removeprefix("# ").startswith("BackupTooOld\n\n")
        assert record["text"].count("BackupTooOld") == 1


def test_section_of_a_mixed_chunk_is_the_one_with_most_text():
    text = "# T\n\n## Small\n\nfew words\n\n## Large\n\n" + "many words " * 50
    for chunker in ("fixed1", "para1"):
        (record,) = split(text, chunker, title="T")
        assert (record["heading_path"], record["section"]) == (["T", "Large"], "Large")
    (record,) = split(text, "doc1", title="T")
    assert (record["heading_path"], record["section"]) == (["T"], "")


def test_doc1_is_cut_at_the_safe_limit_and_says_so():
    text = "# BackupTooOld\n\n" + "\n".join(f"line {n} {'k' * 50}" for n in range(1000))
    (record,) = split(text, "doc1")
    cut = chunk.doc_chars_cut(document(), text)
    assert len(record["text"]) <= chunk.DOC_LIMIT
    assert cut > 0 and cut + len(record["text"]) == len(text)
    assert chunk.doc_chars_cut(document(), SAMPLE) == 0


def test_unknown_chunker_is_refused():
    with pytest.raises(ValueError, match="fixed1"):
        split("text", "fixed")


def test_windows_line_ends_change_nothing():
    assert split(SAMPLE.replace("\n", "\r\n")) == split(SAMPLE)


@pytest.fixture
def corpus(tmp_path, monkeypatch):
    monkeypatch.setattr(contract, "DOCS", tmp_path / "docs")
    monkeypatch.setattr(contract, "DOCUMENTS", tmp_path / "documents.ndjson")

    def write(texts: dict[str, str]) -> None:
        for doc_id, text in texts.items():
            path = contract.DOCS / doc_id
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(text.encode())
        contract.write_ndjson(contract.DOCUMENTS, [document(doc_id) for doc_id in reversed(texts)])

    return write


@pytest.mark.parametrize("chunker", ALL)
def test_command_is_repeatable_and_a_change_stays_in_its_document(corpus, tmp_path, chunker):
    texts = {"lab/b.md": SAMPLE, "lab/a.md": SAMPLE.replace("too old", "very old"), "lab/c.md": "# C\n\nText."}
    first, second, third = (tmp_path / name for name in ("1.ndjson", "2.ndjson", "3.ndjson"))
    corpus(texts)
    assert chunk.main(["--chunker", chunker, "--out", str(first)]) == 0
    assert chunk.main(["--chunker", chunker, "--out", str(second)]) == 0
    assert first.read_bytes() == second.read_bytes()
    records = list(contract.read_ndjson(first))
    assert [(r["doc_id"], r["position"]) for r in records] == sorted((r["doc_id"], r["position"]) for r in records)

    corpus({**texts, "lab/a.md": "# New\n\nAnother text."})
    chunk.main(["--chunker", chunker, "--out", str(third)])
    after = list(contract.read_ndjson(third))
    assert [r for r in after if r["doc_id"] != "lab/a.md"] == [r for r in records if r["doc_id"] != "lab/a.md"]
    assert {r["chunk_id"] for r in after if r["doc_id"] == "lab/a.md"}.isdisjoint(r["chunk_id"] for r in records)


def test_command_counts_cut_documents(corpus, tmp_path, capsys):
    corpus({"lab/long.md": "# Long\n\n" + "words and words\n" * 3000, "lab/short.md": "# Short\n\nText."})
    chunk.main(["--chunker", "doc1", "--out", str(tmp_path / "out.ndjson")])
    printed = capsys.readouterr().out
    assert "documents cut at 24000 characters: 1" in printed and "cut: lab/long.md" in printed
