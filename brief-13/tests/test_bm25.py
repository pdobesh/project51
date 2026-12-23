"""BM25: the tokenizer and an example calculated by hand."""

from __future__ import annotations

import math

import pytest

from kb.bm25 import BM25, tokenize


def index(texts: dict[str, str]) -> BM25:
    return BM25([{"chunk_id": chunk_id, "text": text} for chunk_id, text in texts.items()])


@pytest.mark.parametrize(
    ("text", "tokens"),
    [
        ("BackupTooOld", ["backuptooold", "backup", "too", "old"]),
        ("rl_backup_last", ["rl_backup_last", "rl", "backup", "last"]),
        ("silent-stop", ["silent-stop", "silent", "stop"]),
        ("KubeAPIErrorBudgetBurn", ["kubeapierrorbudgetburn", "kube", "api", "error", "budget", "burn"]),
        ("drill-BackupTooOld", ["drill-backuptooold", "drill", "backuptooold", "backup", "too", "old"]),
        ("k3s, SHA256, IDs and IPv4!", ["k3s", "sha256", "ids", "and", "ipv4"]),
        ("The timer: `rl-backup.timer`.", ["the", "timer", "rl-backup", "rl", "backup", "timer"]),
        ("--- | :: _", []),
        ("příliš Žluťoučký", ["příliš", "žluťoučký"]),
    ],
)
def test_tokenizer(text, tokens):
    assert tokenize(text) == tokens


def test_a_question_in_plain_words_finds_a_compound_name_and_the_other_way_round():
    chunks = index({"a": "BackupTooOld fires", "b": "TargetDown fires"})
    assert chunks.rank("the backup is too old") == ["a"]
    assert chunks.rank("backuptooold") == ["a"]
    assert index({"a": "the backup is old", "b": "the target is down"}).rank("BackupTooOld") == ["a"]


def test_scores_calculated_by_hand():
    """Three chunks of 2, 4 and 3 tokens, so the average length is 3.

    "backup" is in 2 of 3 chunks: idf = ln(1 + (3 - 2 + 0.5) / (2 + 0.5)) = ln(1.6)    = 0.4700036
    "timer"  is in 1 of 3 chunks: idf = ln(1 + (3 - 1 + 0.5) / (1 + 0.5)) = ln(2.6667) = 0.9808293

    a, 2 tokens: k1 * (1 - b + b * 2/3) = 1.2 * (0.25 + 0.5) = 0.9
       backup once: 0.4700036 * 1 * 2.2 / (1 + 0.9) = 0.5442147
       timer once:  0.9808293 * 1 * 2.2 / (1 + 0.9) = 1.1356971     sum 1.6799118
    b, 4 tokens: 1.2 * (0.25 + 0.75 * 4/3) = 1.2 * 1.25 = 1.5
       backup twice: 0.4700036 * 2 * 2.2 / (2 + 1.5) = 0.5908617
    """
    chunks = index({"a": "backup timer", "b": "backup backup disk disk", "c": "disk full now"})
    assert chunks.idf("backup") == pytest.approx(math.log(1.6))
    assert chunks.scores("backup timer") == pytest.approx({"a": 1.6799118, "b": 0.5908617}, abs=1e-6)
    assert chunks.rank("backup timer") == ["a", "b"]
    # For "backup" alone the second occurrence in b outweighs its length.
    assert chunks.rank("backup") == ["b", "a"]


def test_a_repeated_query_token_counts_each_time():
    chunks = index({"a": "backup timer", "b": "disk full"})
    assert chunks.scores("backup backup")["a"] == pytest.approx(2 * chunks.scores("backup")["a"])


def test_ties_are_broken_by_chunk_id_and_not_by_input_order():
    assert index({"z": "same words", "a": "same words", "m": "same words"}).rank("words same") == ["a", "m", "z"]


def test_chunks_without_a_query_token_are_not_ranked():
    chunks = index({"a": "backup timer", "b": "disk full"})
    assert chunks.rank("backup") == ["a"]
    assert chunks.rank("nothing here matches") == []
    assert index({}).rank("backup") == []


def test_repeated_chunk_id_is_refused():
    with pytest.raises(ValueError, match="same chunk_id"):
        BM25([{"chunk_id": "a", "text": "x"}, {"chunk_id": "a", "text": "y"}])
