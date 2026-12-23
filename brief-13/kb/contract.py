"""Shared constants, record shapes and file helpers of the knowledge index pipeline.

Every other module of `kb` imports from here, so that the collector, the chunker, the index build and
the evaluation agree on one format. All paths are relative to `brief-13/`.

Flow (PLAN.md, section 4):

    kb/sources.yaml -> collect.py (with redact.py) -> build/kb/docs/<doc_id>, build/kb/documents.ndjson
                    -> chunk.py                     -> build/kb/chunks.ndjson
                    -> evaluate.py (with bm25.py)   -> metrics
                    -> build_index.py (with manifest.py) -> index rl-kb-v<n>, kb/manifests/v<n>.ndjson

Files are UTF-8 with LF line ends. NDJSON lines are canonical JSON (sorted keys, no spaces), so the
same input always gives the same bytes. No record carries the time of a run.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]  # brief-13/
SOURCES = ROOT / "kb" / "sources.yaml"
GOLDEN = ROOT / "kb" / "golden" / "queries.yaml"
BUILD = ROOT / "build" / "kb"
REPOS = ROOT / "build" / "repos"  # bare clones, one per source: <name with "/" as "_">.git
DOCS = BUILD / "docs"  # redacted text only; the raw text never leaves the git objects
DOCUMENTS = BUILD / "documents.ndjson"
CHUNKS = BUILD / "chunks.ndjson"

MODEL_ID = "amazon.titan-embed-text-v2:0"
CHARS_PER_TOKEN = 4.7  # AWS's figure for Titan V2 and English text; the tokenizer is not public (D11)

DIMENSION = 512  # fixed for every version, so that the pointer can go back to any of them

DOC_TYPES = ("runbook", "postmortem", "adr", "readme", "drill")
TRUST = ("reviewed", "unreviewed")
TRUSTED = "reviewed"  # the only value the search function lets through
COLLECTIONS = ("lab", "distractor", "poison")

# One line of documents.ndjson. `doc_id` is "<source name>/<path in the repository>".
# `content_sha256` is taken from the raw text with LF line ends, before redaction.
# `redactions` maps a rule name to the number of replacements ({} when there were none).
# `source_repo` is "<owner>/<repository>" on GitHub and `source_path` the path in it; `committed_at` is
# the time of the pinned commit, in UTC. The events of the manifest need the three.
DOCUMENT_FIELDS = (
    "doc_id",
    "source_repo",
    "source_path",
    "git_sha",
    "committed_at",
    "content_sha256",
    "title",
    "doc_type",
    "trust",
    "collection",
    "redactions",
)

# One line of chunks.ndjson. `position` counts from 0 inside the document. `text` starts with the
# heading path (D3), so a renamed heading gives a new chunk_id. `section` is the last heading of the
# path, or "" for text above the first heading.
CHUNK_FIELDS = (
    "chunk_id",
    "doc_id",
    "position",
    "heading_path",  # list of headings, outermost first
    "section",
    "text",
    "est_tokens",
    "chunker",
    "model_id",
    "doc_type",
    "trust",
    "collection",
    "title",
    "git_sha",
    "doc_content_sha256",
)


# Metadata of a vector in the index; its key is the chunk_id. A filter can use only the first group. The
# second group is named when the index is created and cannot be changed later.
FILTERABLE_METADATA = ("trust", "doc_type", "collection")
NON_FILTERABLE_METADATA = ("text", "doc_id", "heading_path", "title", "git_sha", "doc_content_sha256")


# As in the schema of the event kb_chunk_indexed: without spaces and short, so that no sentence fits in.
DOC_ID_PATTERN = r"[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)+"
DOC_ID_MAX_CHARS = 200


def is_doc_id(value: str) -> bool:
    return len(value) <= DOC_ID_MAX_CHARS and re.fullmatch(DOC_ID_PATTERN, value) is not None


def index_name(version: int) -> str:
    return f"rl-kb-v{version}"


def embedding_request(text: str) -> dict:
    """The arguments of InvokeModel. Chunks and queries are embedded alike, or distances mean nothing."""
    body = {"inputText": text, "dimensions": DIMENSION, "normalize": True}
    return {
        "modelId": MODEL_ID,
        "contentType": "application/json",
        "accept": "application/json",
        "body": json.dumps(body),
    }


def error_code(error: Exception) -> str:
    """The AWS error code or the exception type, never the message: that can hold an ARN."""
    response = getattr(error, "response", None)
    code = response.get("Error", {}).get("Code") if isinstance(response, dict) else None
    return str(code or type(error).__name__)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def canonical_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def chunk_id(doc_id: str, position: int, text: str, chunker: str, model_id: str = MODEL_ID) -> str:
    """The SHA-256 of document, position, text, chunker version and model ID, as the brief says.

    The parts go through canonical JSON, so no two different inputs give the same string.
    """
    return sha256_text(canonical_json([doc_id, position, text, chunker, model_id]))


def est_tokens(text: str) -> int:
    return max(1, round(len(text) / CHARS_PER_TOKEN))


def write_ndjson(path: Path, records: Iterable[dict]) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [canonical_json(record) + "\n" for record in records]
    path.write_bytes("".join(lines).encode("utf-8"))
    return len(lines)


def read_ndjson(path: Path) -> Iterator[dict]:
    with path.open(encoding="utf-8", newline="\n") as handle:
        for line in handle:
            if line.strip():
                yield json.loads(line)


def repo_dir(source_name: str) -> Path:
    return REPOS / (source_name.replace("/", "_") + ".git")
