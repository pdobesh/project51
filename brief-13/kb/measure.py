"""What the experiment, the release and the drill share: query vectors, rankings and the files of a release.

A ranking comes from one of two places, and both give a list of `Hit`, best first:

* `search_index` asks an index in S3 Vectors. It searches approximately.
* `rank_exactly` computes every cosine distance with NumPy. It needs no AWS and is what CI replays.

`as_ranking` turns either into the `{query id: [chunk_id, best first]}` that `kb.evaluate` scores.

The record of a released version is the folder kb/release/v<n>/ (PLAN.md, D16). The job writes the same files
to kb/manifests/v<n>-release/ in the documents bucket, and a person commits them:

    manifest.ndjson   the manifest of the build, one event per chunk, in the order of the chunks
    summary.json      the summary of the build
    chunks.f32        the vector of every chunk, in the order of the manifest
    queries.f32       the vector of every golden query, in the order of results.json
    results.json      what S3 Vectors returned for every golden query, see `recorded_results`
    report.json       the report of the release gate, written by kb.release

A .f32 file is nothing but little-endian 32-bit floats, row after row: S3 Vectors stores the same precision.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from kb import build_index, contract
from kb.build_index import Aws, BuildError, Embedding
from kb.evaluate import Query

RELEASES = contract.ROOT / "kb" / "release"
MANIFEST_FILE = "manifest.ndjson"
SUMMARY_FILE = "summary.json"
CHUNK_VECTORS_FILE = "chunks.f32"
QUERY_VECTORS_FILE = "queries.f32"
RESULTS_FILE = "results.json"
REPORT_FILE = "report.json"
RELEASE_FILES = (MANIFEST_FILE, SUMMARY_FILE, CHUNK_VECTORS_FILE, QUERY_VECTORS_FILE, RESULTS_FILE, REPORT_FILE)
RELEASED_FILE = "released.json"  # next to them, written by the switch: a version that failed the gate has none

# Asked for, per query. The metrics look at ten, after the documents a query ignores are taken out.
DEPTH = 30
TRUSTED_ONLY = {"trust": {"$eq": contract.TRUSTED}}  # the filter of the search function without a doc_type


@dataclass(frozen=True)
class Hit:
    chunk_id: str
    distance: float  # cosine distance: 1 - cosine, smaller is closer


def temporary_index(purpose: str) -> str:
    """The name of an index that no search serves and that its maker deletes in the same run (PLAN.md, D12)."""
    return f"rl-kb-x-{purpose}"


def release_prefix(version: int) -> str:
    return f"{build_index.MANIFESTS}v{version}-release/"


# --- vectors --------------------------------------------------------------------------------------


def query_embeddings(aws: Aws, queries: Sequence[Query], *, use_cache: bool = True) -> dict[str, Embedding]:
    """The vector of every query, by query ID, made exactly as the search function makes it."""
    return {query.id: build_index.query_embedding(aws, query.text, use_cache=use_cache) for query in queries}


def pack_vectors(vectors: Sequence[Sequence[float]]) -> bytes:
    return np.asarray(vectors, dtype="<f4").reshape(-1, contract.DIMENSION).tobytes()


def unpack_vectors(data: bytes, rows: int) -> np.ndarray:
    if len(data) != rows * contract.DIMENSION * 4:
        raise BuildError(f"a vector file has {len(data)} bytes, expected {rows} rows of {contract.DIMENSION} floats")
    return np.frombuffer(data, dtype="<f4").reshape(rows, contract.DIMENSION)


# --- rankings -------------------------------------------------------------------------------------


def search_index(
    aws: Aws, index: str, vector: Sequence[float], *, depth: int = DEPTH, metadata_filter: dict | None = TRUSTED_ONLY
) -> list[Hit]:
    """Ask one index. `metadata_filter=None` searches everything and is only for measuring the filter."""
    request = {
        "vectorBucketName": aws.vector_bucket,
        "indexName": index,
        "topK": depth,
        "queryVector": {"float32": list(vector)},
        "returnDistance": True,
    }
    if metadata_filter is not None:
        request["filter"] = metadata_filter
    answer = build_index.patiently(aws, lambda: aws.vectors.query_vectors(**request))
    return [Hit(found["key"], found["distance"]) for found in answer["vectors"]]


def rank_exactly(chunk_ids: Sequence[str], vectors: np.ndarray, query: Sequence[float]) -> list[Hit]:
    """All chunks by exact cosine distance. Equal distances are ordered by chunk ID."""
    matrix, target = np.asarray(vectors, dtype=np.float64), np.asarray(query, dtype=np.float64)
    distances = 1.0 - matrix @ target / (np.linalg.norm(matrix, axis=1) * np.linalg.norm(target))
    order = sorted(range(len(chunk_ids)), key=lambda row: (distances[row], chunk_ids[row]))
    return [Hit(chunk_ids[row], float(distances[row])) for row in order]


def as_ranking(hits: Mapping[str, Iterable[Hit]]) -> dict[str, list[str]]:
    return {query_id: [hit.chunk_id for hit in found] for query_id, found in hits.items()}


# --- the record of a release ----------------------------------------------------------------------


def recorded_results(index: str, queries: Sequence[Query], hits: Mapping[str, Sequence[Hit]]) -> dict:
    """The content of results.json. The hash of the text shows when a golden query was reworded later."""
    return {
        "index": index,
        "depth": DEPTH,
        "filter": TRUSTED_ONLY,
        "queries": [
            {
                "id": query.id,
                "query_sha256": contract.sha256_text(query.text),
                "results": [{"chunk_id": hit.chunk_id, "distance": hit.distance} for hit in hits[query.id]],
            }
            for query in queries
        ],
    }


def release_folder(version: int, releases: Path = RELEASES) -> Path:
    return releases / f"v{version}"
