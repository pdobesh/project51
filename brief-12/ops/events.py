"""Canonical JSON and the per-event content hash, shared by the producer, the validator and tests.

``content_sha256`` is the SHA-256 of the canonical JSON of the event without the fields that
describe its transport rather than its content (``HASH_EXCLUDED_FIELDS``): the hash itself, the
batch it travelled in, and the pinned commit and path the collector read it from. Sorted keys,
compact separators, ASCII escapes, UTF-8, lowercase hex. The same record in a new batch, or after
the source commit moved, keeps its hash. Agreed with Brief 11 on 2026-12-23; binding once
``data-interfaces-v1.md`` says so.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

HASH_FIELD = "content_sha256"
HASH_EXCLUDED_FIELDS = frozenset({HASH_FIELD, "batch_id", "source_commit", "source_path"})


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def content_sha256(event: dict) -> str:
    body = {k: v for k, v in event.items() if k not in HASH_EXCLUDED_FIELDS}
    return hashlib.sha256(canonical_json(body).encode("utf-8")).hexdigest()


def with_content_hash(event: dict) -> dict:
    out = dict(event)
    out[HASH_FIELD] = content_sha256(event)
    return out


def ndjson_line(event: dict) -> str:
    """One NDJSON line, LF-terminated, canonical, so a batch's bytes are reproducible."""
    return canonical_json(event) + "\n"


def object_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
