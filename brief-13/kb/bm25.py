"""BM25 over the chunks: the baseline that an embedding index has to beat (PLAN.md, phase 2 item 2).

For a query q and a chunk c

    score(q, c) = sum over the tokens t of q of  idf(t) * tf * (k1 + 1) / (tf + k1 * (1 - b + b * len(c) / avglen))
    idf(t)      = ln(1 + (N - n(t) + 0.5) / (n(t) + 0.5))

where tf is the count of t in c, len is the number of tokens, N the number of chunks and n(t) the number
of chunks with t. The "1 +" inside the logarithm (the form Lucene uses) keeps the weight of a very
common token above zero. A token that the query repeats counts each time.

k1 = 1.2 and b = 0.75 are the usual values, fixed before the first measurement. Tuning them on 40
queries would fit the baseline to the test.
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence

K1 = 1.2
B = 0.75

_COMPOUND = re.compile(r"[^\W_]+(?:[_-]+[^\W_]+)*")
# "BackupTooOld" splits before each capital, "KubeAPIError" before the last capital of a run. Two small
# letters must follow, so that plurals such as "IDs" and names such as "IPv4" stay whole.
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z]{2})")


def tokenize(text: str) -> list[str]:
    """Lower-case tokens. A compound name gives the whole and its parts.

    Alert, metric and drill names are the best evidence in this corpus, but a person asks for "backup too
    old", not for "BackupTooOld". Without the parts BM25 would be a weak opponent and the comparison
    would say nothing. There is no stemming and no stop word list; idf makes common words cheap.
    """
    tokens: list[str] = []
    for compound in _COMPOUND.findall(text):
        pieces = re.split(r"[_-]+", compound)
        if len(pieces) > 1:
            tokens.append(compound.lower())
        for piece in pieces:
            parts = _CAMEL.split(piece)
            if len(parts) > 1:
                tokens.append(piece.lower())
            tokens.extend(part.lower() for part in parts)
    return tokens


class BM25:
    """An index over chunk records; only `chunk_id` and `text` are read."""

    def __init__(self, chunks: Sequence[Mapping]) -> None:
        self._postings: dict[str, list[tuple[str, int]]] = defaultdict(list)
        self._lengths: dict[str, int] = {}
        for chunk in chunks:
            tokens = tokenize(chunk["text"])
            self._lengths[chunk["chunk_id"]] = len(tokens)
            for token, count in Counter(tokens).items():
                self._postings[token].append((chunk["chunk_id"], count))
        if len(self._lengths) != len(chunks):
            raise ValueError("two chunks have the same chunk_id")
        self._average = sum(self._lengths.values()) / len(self._lengths) if self._lengths else 0.0

    def idf(self, token: str) -> float:
        having = len(self._postings.get(token, ()))
        return math.log(1 + (len(self._lengths) - having + 0.5) / (having + 0.5))

    def scores(self, query: str) -> dict[str, float]:
        """Scores of the chunks that share at least one token with the query."""
        scores: dict[str, float] = defaultdict(float)
        # Sorted, because the order of a floating-point sum can change its last bit and so a tie.
        for token, repeats in sorted(Counter(tokenize(query)).items()):
            weight = repeats * self.idf(token)
            for chunk_id, count in self._postings.get(token, ()):
                norm = K1 * (1 - B + B * self._lengths[chunk_id] / self._average)
                scores[chunk_id] += weight * count * (K1 + 1) / (count + norm)
        return dict(scores)

    def rank(self, query: str) -> list[str]:
        """Chunk IDs, best first, ties by chunk_id.

        Chunks without any query token are left out: their order would be the order of the hashes, and a
        lucky hash is not a hit. Scores are compared to 10 places, so that two machines agree on ties.
        """
        scores = self.scores(query)
        return sorted(scores, key=lambda chunk_id: (-round(scores[chunk_id], 10), chunk_id))
