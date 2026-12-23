"""Metrics and intervals against values calculated by hand or known from tables."""

from __future__ import annotations

import math

import numpy as np
import pytest

from kb import metrics


def ranked(docs: str) -> list[dict]:
    """One chunk per letter; the letter is the document."""
    return [{"chunk_id": f"{doc}{n}", "doc_id": doc, "heading_path": ["T", f"S{n}"]} for n, doc in enumerate(docs)]


def test_hit_looks_at_the_first_five_chunks_only():
    assert metrics.hit(ranked("xxxxR"), {"R"})
    assert not metrics.hit(ranked("xxxxxR"), {"R"})
    assert not metrics.hit([], {"R"})


def test_reciprocal_rank_is_zero_below_rank_ten():
    assert metrics.reciprocal_rank(ranked("Rxx"), {"R"}) == 1
    assert metrics.reciprocal_rank(ranked("xxxRR"), {"R"}) == 1 / 4
    assert metrics.reciprocal_rank(ranked("x" * 9 + "R"), {"R"}) == 1 / 10
    assert metrics.reciprocal_rank(ranked("x" * 10 + "R"), {"R"}) == 0
    assert metrics.first_relevant_rank(ranked("x" * 10 + "R"), {"R"}) == 11


def test_ndcg_counts_a_document_once_at_its_first_chunk():
    # Relevant A and B. Ideal: 1/log2(2) + 1/log2(3) = 1 + 0.6309 = 1.6309.
    ideal = 1 + 1 / math.log2(3)
    assert metrics.ndcg(ranked("ABxxx"), {"A", "B"}) == pytest.approx(1)
    # A at 1, its second chunk earns nothing, B at 4: (1 + 1/log2(5)) / 1.6309 = 1.4307 / 1.6309 = 0.8772.
    assert metrics.ndcg(ranked("AAxBx"), {"A", "B"}) == pytest.approx((1 + 1 / math.log2(5)) / ideal)
    assert metrics.ndcg(ranked("AAxBx"), {"A", "B"}) == pytest.approx(0.8772, abs=1e-4)
    assert metrics.ndcg(ranked("AAAAA"), {"A", "B"}) == pytest.approx(1 / ideal)
    assert metrics.ndcg(ranked("xxxxxA"), {"A"}) == 0


def test_ndcg_ideal_is_limited_to_five_places():
    assert metrics.ndcg(ranked("ABCDEFG"), set("ABCDEFG")) == pytest.approx(1)


def test_ignored_documents_leave_the_ranking_before_counting():
    ranking = ranked("IIIIIxR")
    assert not metrics.hit(ranking, {"R"})
    cleaned = metrics.without_ignored(ranking, {"I"})
    assert metrics.hit(cleaned, {"R"})
    assert metrics.reciprocal_rank(cleaned, {"R"}) == 1 / 2
    assert metrics.ndcg(cleaned, {"R"}) == pytest.approx(1 / math.log2(3))


def test_section_hit_needs_the_document_and_the_heading():
    chunks = [
        {"doc_id": "A", "heading_path": ["BackupTooOld", "Known  `causes`", "Lock"]},
        {"doc_id": "B", "heading_path": ["TargetDown", "Verify"]},
    ]
    assert metrics.section_hit(chunks, [("A", "known causes")])  # a subsection belongs to its section
    assert metrics.section_hit(chunks, [("A", "Verify"), ("B", "Verify")])
    assert not metrics.section_hit(chunks, [("A", "Verify")])
    assert not metrics.section_hit(chunks, [("B", "Verify")], k=1)
    assert metrics.heading_key("See [the *README*](../README.md)") == "see the readme"


@pytest.mark.parametrize(
    ("successes", "trials", "low", "high"),
    [
        (32, 40, 0.6435, 0.9095),  # the brief: "between 64 and 91 percent"
        (5, 10, 0.1871, 0.8129),
        (0, 10, 0.0, 1 - 0.025 ** (1 / 10)),  # closed form for no success
        (10, 10, 0.025 ** (1 / 10), 1.0),
        (1, 1, 0.025, 1.0),
    ],
)
def test_clopper_pearson_known_values(successes, trials, low, high):
    assert metrics.clopper_pearson(successes, trials) == pytest.approx((low, high), abs=5e-5)


def test_clopper_pearson_covers_at_least_95_percent():
    """The defining property of the exact interval, checked by summing the binomial distribution."""
    intervals = [metrics.clopper_pearson(hits, 40) for hits in range(41)]
    for p in np.linspace(0.02, 0.98, 25):
        covered = sum(
            math.comb(40, hits) * p**hits * (1 - p) ** (40 - hits)
            for hits, (low, high) in enumerate(intervals)
            if low <= p <= high
        )
        assert covered >= 0.95


def test_clopper_pearson_refuses_nonsense():
    for successes, trials in ((1, 0), (5, 4), (-1, 4)):
        with pytest.raises(ValueError):
            metrics.clopper_pearson(successes, trials)


def test_bootstrap_is_seeded_and_brackets_the_mean():
    values = [1, 0.5, 0, 1, 0.2, 1, 0.33, 0, 1, 0.5] * 4
    low, high = metrics.bootstrap_mean(values)
    assert (low, high) == metrics.bootstrap_mean(values)
    assert (low, high) != metrics.bootstrap_mean(values, seed=1)
    assert low < sum(values) / len(values) < high
    # Close to the normal approximation: mean +- 1.96 * standard deviation / sqrt(n).
    half = 1.96 * np.std(values) / math.sqrt(len(values))
    assert (high - low) / 2 == pytest.approx(half, rel=0.05)
    assert metrics.bootstrap_mean([0.5] * 40) == (0.5, 0.5)


def test_random_hit_probability():
    # The brief: with 40 chunks a random ranking finds the relevant one in one case of eight.
    assert metrics.random_hit_probability(40, 1) == pytest.approx(1 / 8)
    # 3 relevant of 10: 1 - C(7,5)/C(10,5) = 1 - 21/252 = 11/12.
    assert metrics.random_hit_probability(10, 3) == pytest.approx(11 / 12)
    assert metrics.random_hit_probability(3, 1) == 1
    assert metrics.random_hit_probability(100, 0) == 0


def test_hit_count_range():
    # Ten fair coins: P(X <= 1) = 0.0107, P(X <= 2) = 0.0547, P(X <= 7) = 0.9453, P(X <= 8) = 0.9893.
    assert metrics.hit_count_range([0.5] * 10) == (2, 8)
    assert metrics.hit_count_range([0.0] * 5) == (0, 0)
    assert metrics.hit_count_range([1.0] * 5) == (5, 5)


def test_simulation_agrees_with_the_exact_expectation():
    """The expectation of both metrics is a sum over ranks, so the simulation can be checked.

    A document with m of N chunks has its first chunk at rank r with probability
    C(N - m, r - 1) / C(N, r - 1) * m / (N - r + 1).
    """

    def first_at(rank: int, chunks: int, own: int) -> float:
        before = math.comb(chunks - own, rank - 1) / math.comb(chunks, rank - 1)
        return before * own / (chunks - rank + 1)

    pool = ranked("A" * 4 + "B" * 2 + "x" * 34)
    reciprocal, gain = metrics.simulate_random(pool, {"A", "B"}, np.random.default_rng(1), samples=40_000)
    exact_rr = sum(first_at(rank, 40, 6) / rank for rank in range(1, 11))
    ideal = 1 + 1 / math.log2(3)
    exact_ndcg = sum(first_at(rank, 40, own) / math.log2(rank + 1) for own in (4, 2) for rank in range(1, 6)) / ideal
    assert reciprocal.mean() == pytest.approx(exact_rr, abs=0.005)
    assert gain.mean() == pytest.approx(exact_ndcg, abs=0.005)


def test_simulation_with_fewer_chunks_than_places():
    reciprocal, gain = metrics.simulate_random(ranked("A"), {"A"}, np.random.default_rng(1), samples=10)
    assert (reciprocal == 1).all() and (gain == 1).all()
