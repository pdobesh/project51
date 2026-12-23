"""The manifest of an index version: one event per chunk, and the comparison of two manifests. No AWS.

A line is an event `kb_chunk_indexed` in the envelope of data-interfaces-v1 (Brief 11). The lines can go to
the lake unchanged, the file cannot: an object there holds one day and one batch, and a manifest holds many
commits and days, so a loader has to split it by the day of `occurred_at` and `batch_id`. No loader exists.
The payload schema is handover/brief-11/contracts/kb_chunk_indexed-v1.schema.json. What the envelope means here:

* `source_repo`, `source_commit` and `source_path` name the document in its own repository.
* `occurred_at` is the time of that commit, not of the build: the same input must give the same bytes.
  The time of the build is in the summary.
* `event_id` holds the index version and the chunk ID, so each version has events of its own.
* `batch_id` uses the index version as the revision: one version, one source commit, one batch.
* The payload has no free text. Heading path, title and text are covered by `metadata_sha256`, the hash
  of everything that is written to the index next to the vector.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence

from kb import contract

EVENT_TYPE = "kb_chunk_indexed"
SCHEMA_VERSION = 1
SOURCE = "kb_index"
# What describes the transport of an event and not its content (data-interfaces-v1, 3.3).
NOT_HASHED = ("content_sha256", "batch_id", "source_commit", "source_path")


def canonical_json(value: object) -> str:
    """The canonical JSON of data-interfaces-v1: ASCII only, unlike contract.canonical_json."""
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value: object) -> str:
    return hashlib.sha256(canonical_json(value).encode("ascii")).hexdigest()


def metadata(chunk: Mapping) -> dict:
    """What the index stores next to the vector. A change of `trust` is a change of this."""
    return {field: chunk[field] for field in contract.FILTERABLE_METADATA + contract.NON_FILTERABLE_METADATA}


def event(chunk: Mapping, document: Mapping, version: int, input_tokens: int | None = None) -> dict:
    """The manifest line of one chunk. `input_tokens` is what the model counted; None means not known yet."""
    repo, commit, time = document["source_repo"], document["git_sha"], document["committed_at"]
    line = {
        "event_id": digest([EVENT_TYPE, repo, version, chunk["chunk_id"]]),
        "event_type": EVENT_TYPE,
        "schema_version": SCHEMA_VERSION,
        "source": SOURCE,
        "occurred_at": time,
        "source_repo": repo,
        "source_commit": commit,
        "source_path": document["source_path"],
        "batch_id": digest([SOURCE, time[:10], commit, version])[:16],
        "synthetic": False,
        "payload": {
            "index_version": version,
            "chunk_id": chunk["chunk_id"],
            "doc_id": chunk["doc_id"],
            "position": chunk["position"],
            "doc_content_sha256": chunk["doc_content_sha256"],
            "metadata_sha256": digest(metadata(chunk)),
            "doc_type": chunk["doc_type"],
            "trust": chunk["trust"],
            "collection": chunk["collection"],
            "chunker": chunk["chunker"],
            "gen_ai_request_model": chunk["model_id"],
            "dimension": contract.DIMENSION,
            "gen_ai_usage_input_tokens": input_tokens,
        },
    }
    line["content_sha256"] = digest({key: value for key, value in line.items() if key not in NOT_HASHED})
    return line


def serialize(events: Iterable[Mapping]) -> bytes:
    return "".join(canonical_json(line) + "\n" for line in events).encode("ascii")


def parse(data: bytes) -> list[dict]:
    return [json.loads(line) for line in data.decode("ascii").splitlines()]


def same_input(left: Sequence[Mapping], right: Sequence[Mapping]) -> bool:
    """Whether two manifests describe the same index. Token counts are the model's answer, not input."""

    def without_answer(line: Mapping) -> dict:
        payload = {key: value for key, value in line["payload"].items() if key != "gen_ai_usage_input_tokens"}
        return {**{key: value for key, value in line.items() if key != "content_sha256"}, "payload": payload}

    return [without_answer(line) for line in left] == [without_answer(line) for line in right]


def compare(previous: Iterable[Mapping], current: Iterable[Mapping]) -> dict:
    """What changed between two versions, in chunks and in documents."""
    old = {line["payload"]["chunk_id"]: line["payload"] for line in previous}
    new = {line["payload"]["chunk_id"]: line["payload"] for line in current}
    kept = old.keys() & new.keys()

    def documents(payloads: Mapping[str, Mapping]) -> dict[str, set]:
        found: dict[str, set] = {}
        for chunk_id, payload in payloads.items():
            found.setdefault(payload["doc_id"], set()).add((chunk_id, payload["metadata_sha256"]))
        return found

    before, after = documents(old), documents(new)
    return {
        "chunks_new": len(new.keys() - old.keys()),
        "chunks_unchanged": sum(old[key]["metadata_sha256"] == new[key]["metadata_sha256"] for key in kept),
        "chunks_with_new_metadata": sum(old[key]["metadata_sha256"] != new[key]["metadata_sha256"] for key in kept),
        "chunks_removed": len(old.keys() - new.keys()),
        "documents_new": sorted(after.keys() - before.keys()),
        "documents_changed": sorted(doc for doc in before.keys() & after.keys() if before[doc] != after[doc]),
        "documents_removed": sorted(before.keys() - after.keys()),
    }
