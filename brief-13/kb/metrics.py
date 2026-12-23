"""Retrieval metrics over the ranked list of chunks of one query, and their intervals (PLAN.md, D8, D9, D14).

A chunk is relevant when it belongs to a relevant document. The list is scored as the caller of the
search function gets it: five chunks are five places, even when three come from one document.

* hit@5: is a relevant chunk among the first five? The brief calls this recall at 5. Over many queries it
  is a proportion, so it gets the exact (Clopper-Pearson) interval.
* Reciprocal rank: 1 / rank of the first relevant chunk, 0 below rank 10, because the search tool returns
  at most ten chunks.
* nDCG@5: a relevant document counts once, at its first chunk, with 1 / log2(rank + 1). The ideal ranking
  has min(number of relevant documents, 5) of them at the top. More chunks of a document earn nothing.
* Section hit@5: stricter, for queries that name a section. A chunk of a subsection counts, because the
  subsection is part of the section.

MRR and nDCG are means and not proportions. Their interval is a percentile bootstrap over the queries.

Every function expects a list from which `without_ignored` has already removed the documents that the
owner excluded for the query.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Collection, Mapping, Sequence

import numpy as np

K = 5
DEPTH = 10
CONFIDENCE = 0.95
BOOTSTRAP_SAMPLES = 10_000
RANDOM_SAMPLES = 2_000
SEED = 13


def without_ignored(ranked: Sequence[Mapping], ignore_docs: Collection[str]) -> list[Mapping]:
    """Remove documents that are neither right nor wrong for the query; the chunks below move up."""
    return [chunk for chunk in ranked if chunk["doc_id"] not in ignore_docs]


# --- one query --------------------------------------------------------------------------------------


def first_relevant_rank(ranked: Sequence[Mapping], relevant_docs: Collection[str]) -> int | None:
    return next((rank for rank, chunk in enumerate(ranked, start=1) if chunk["doc_id"] in relevant_docs), None)


def hit(ranked: Sequence[Mapping], relevant_docs: Collection[str], k: int = K) -> bool:
    return any(chunk["doc_id"] in relevant_docs for chunk in ranked[:k])


def reciprocal_rank(ranked: Sequence[Mapping], relevant_docs: Collection[str], depth: int = DEPTH) -> float:
    rank = first_relevant_rank(ranked[:depth], relevant_docs)
    return 1 / rank if rank else 0.0


def _ideal_dcg(relevant: int, k: int) -> float:
    return sum(1 / math.log2(rank + 1) for rank in range(1, min(relevant, k) + 1))


def ndcg(ranked: Sequence[Mapping], relevant_docs: Collection[str], k: int = K) -> float:
    if not relevant_docs:
        raise ValueError("nDCG needs at least one relevant document")
    seen: set[str] = set()
    gain = 0.0
    for rank, chunk in enumerate(ranked[:k], start=1):
        if chunk["doc_id"] in relevant_docs and chunk["doc_id"] not in seen:
            seen.add(chunk["doc_id"])
            gain += 1 / math.log2(rank + 1)
    return gain / _ideal_dcg(len(set(relevant_docs)), k)


def heading_key(heading: str) -> str:
    """A heading without Markdown marks, case and extra spaces: "`run-log`  Table" equals "run-log table"."""
    plain = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", heading)
    return " ".join(re.sub(r"[`*]", "", plain).split()).casefold()


def in_section(chunk: Mapping, doc_id: str, section: str) -> bool:
    """Is the chunk text of this section or of one of its subsections?"""
    return chunk["doc_id"] == doc_id and heading_key(section) in map(heading_key, chunk["heading_path"])


def section_hit(ranked: Sequence[Mapping], sections: Collection[tuple[str, str]], k: int = K) -> bool:
    """`sections` holds (doc_id, heading) pairs; one of them is enough."""
    return any(in_section(chunk, doc_id, section) for chunk in ranked[:k] for doc_id, section in sections)


# --- intervals --------------------------------------------------------------------------------------


def _binomial_at_most(successes: int, trials: int, p: float) -> float:
    """P(X <= successes) for X binomial with 0 < p < 1."""
    return math.fsum(
        math.exp(
            math.lgamma(trials + 1)
            - math.lgamma(i + 1)
            - math.lgamma(trials - i + 1)
            + i * math.log(p)
            + (trials - i) * math.log1p(-p)
        )
        for i in range(successes + 1)
    )


def _root(rising: Callable[[float], float]) -> float:
    """Zero of a rising function on (0, 1) by bisection."""
    low, high = 0.0, 1.0
    for _ in range(60):
        middle = (low + high) / 2
        if rising(middle) < 0:
            low = middle
        else:
            high = middle
    return (low + high) / 2


def clopper_pearson(successes: int, trials: int, confidence: float = CONFIDENCE) -> tuple[float, float]:
    """Exact interval of a proportion.

    The lower end is the rate at which a result this good or better has probability alpha / 2, the upper
    end the rate at which a result this bad or worse has it.
    """
    if not 0 <= successes <= trials or trials < 1:
        raise ValueError(f"not a proportion: {successes} of {trials}")
    tail = (1 - confidence) / 2
    low = 0.0
    if successes > 0:
        low = _root(lambda p: 1 - _binomial_at_most(successes - 1, trials, p) - tail)
    high = 1.0
    if successes < trials:
        high = _root(lambda p: tail - _binomial_at_most(successes, trials, p))
    return low, high


def bootstrap_mean(
    values: Sequence[float], confidence: float = CONFIDENCE, samples: int = BOOTSTRAP_SAMPLES, seed: int = SEED
) -> tuple[float, float]:
    """Percentile bootstrap interval of a mean over queries.

    With one seed and one number of queries all arms draw the same queries. The interval covers the choice
    of queries only. It is approximate, and with 40 queries rather too narrow than too wide.
    """
    if not values:
        raise ValueError("no values")
    data = np.asarray(values, dtype=float)
    picks = np.random.default_rng(seed).integers(0, len(data), size=(samples, len(data)))
    tail = (1 - confidence) / 2
    low, high = np.quantile(data[picks].mean(axis=1), [tail, 1 - tail])
    return float(low), float(high)


# --- random ranking ---------------------------------------------------------------------------------


def random_hit_probability(chunks: int, relevant: int, k: int = K) -> float:
    """Exact chance that k chunks drawn without replacement hold a relevant one (hypergeometric)."""
    if not 0 <= relevant <= chunks:
        raise ValueError(f"{relevant} relevant of {chunks} chunks")
    draws = min(k, chunks)
    return 1 - math.comb(chunks - relevant, draws) / math.comb(chunks, draws)


def hit_count_range(probabilities: Sequence[float], confidence: float = CONFIDENCE) -> tuple[int, int]:
    """Central range of the number of hits when query i hits with probability i (exact)."""
    counts = [1.0]
    for p in probabilities:
        counts = [
            (counts[i] * (1 - p) if i < len(counts) else 0.0) + (counts[i - 1] * p if i else 0.0)
            for i in range(len(counts) + 1)
        ]
    tail = (1 - confidence) / 2
    total, low, high = 0.0, None, len(counts) - 1
    for hits, probability in enumerate(counts):
        total += probability
        if low is None and total > tail:
            low = hits
        if total >= 1 - tail:
            high = hits
            break
    return low or 0, high


def simulate_random(
    pool: Sequence[Mapping],
    relevant_docs: Collection[str],
    rng: np.random.Generator,
    samples: int = RANDOM_SAMPLES,
    k: int = K,
    depth: int = DEPTH,
) -> tuple[np.ndarray, np.ndarray]:
    """Reciprocal rank and nDCG@k of one query under `samples` random orders of the pool.

    Takes `rng` and not a seed, because the queries of one run must not share their random orders.
    """
    documents = {doc_id: number for number, doc_id in enumerate(sorted(set(relevant_docs)))}
    labels = np.array([documents.get(chunk["doc_id"], -1) for chunk in pool])
    top = min(depth, len(pool))
    keys = rng.random((samples, len(pool)))
    drawn = np.argpartition(keys, top - 1, axis=1)[:, :top]
    order = np.argsort(np.take_along_axis(keys, drawn, axis=1), axis=1)
    ranked = labels[np.take_along_axis(drawn, order, axis=1)]

    relevant = ranked >= 0
    first = relevant.argmax(axis=1)
    reciprocal = np.where(relevant.any(axis=1), 1 / (first + 1), 0.0)

    gain = np.zeros(samples)
    for number in documents.values():
        found = ranked[:, :k] == number
        gain += np.where(found.any(axis=1), 1 / np.log2(found.argmax(axis=1) + 2), 0.0)
    return reciprocal, gain / _ideal_dcg(len(documents), k)
