"""Build one version of the knowledge index: embed, write the vectors, write the manifest.

    python -m kb.build_index --version 1        (after kb.collect and kb.chunk, from brief-13/)

Runs only in the job `index` of .github/workflows/kb-release.yml, as the role rl-data-ci-index. It
releases nothing: the live pointer is only read here.

Order, so that a run may stop anywhere and be started again:

1. Compare with the manifests in the documents bucket. A version with a manifest is finished and is never
   written again: the same input ends the run with 0 embedded tokens, another input is an error.
2. Upload the redacted documents to docs/v<n>/.
3. Get every embedding, from the cache or from the model, one text after another. The cache holds each one
   as soon as it is paid for, so a second run after a failure does not pay again.
4. Create the index and write the vectors. An index without a manifest is what a failed run left behind,
   and it is deleted first. The live version is never deleted.
5. Read the keys back and compare them with the chunks.
6. Write the summary, then the manifest. The manifest is the last write and marks the version as finished.

The build runs in a public repository. An error of AWS can hold an ARN with the account ID, so a message
of AWS is never printed, only its code and the place in this file.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import random
import re
import sys
import time
import traceback
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from kb import contract, manifest
from kb.redact import redact_document

REGION = "eu-north-1"
POINTER = "/rl/data/kb/index_live"
MANIFESTS = "kb/manifests/"
TAGS = {"Project": "aws-reliability-lab", "Repo": "project51", "ManagedBy": "brief-13/kb-release"}
KINDS = ("release", "drill")
BATCH = 500  # the most vectors PutVectors takes
# On demand, Stockholm, from the AWS price list published 2026-12-22 (EUN1-TitanEmbeddingV2-Text-input-tokens).
USD_PER_MILLION_TOKENS = Decimal("0.021")

HERE = Path(__file__).resolve().parent

ATTEMPTS = 8
LONGEST_WAIT = 60.0  # seconds
BUSY = frozenset(
    {
        "ThrottlingException",
        "TooManyRequestsException",
        "ServiceUnavailableException",
        "ModelTimeoutException",
        "ModelNotReadyException",
        "InternalServerException",
        "RequestTimeoutException",
    }
)


class BuildError(Exception):
    """The build must stop. The text is ours and safe to print."""


@dataclass
class Aws:
    """The clients and the two buckets. Tests put fakes here."""

    bedrock: Any
    vectors: Any
    s3: Any
    ssm: Any
    vector_bucket: str
    docs_bucket: str
    sleep: Callable[[float], None] = time.sleep
    functions: Any = None  # Lambda; only the release needs it, for its smoke test


@dataclass(frozen=True)
class Embedding:
    vector: list[float]
    tokens: int
    reused: bool


def connect() -> Aws:
    # Imported here: the required check runs the tests of this file without the AWS SDK.
    import boto3
    from botocore.config import Config

    def client(service: str) -> Any:
        config = Config(connect_timeout=5, read_timeout=60, retries={"total_max_attempts": 3, "mode": "standard"})
        return boto3.client(service, region_name=REGION, config=config)

    account = client("sts").get_caller_identity()["Account"]
    return Aws(
        bedrock=client("bedrock-runtime"),
        vectors=client("s3vectors"),
        s3=client("s3"),
        ssm=client("ssm"),
        vector_bucket=f"rl-data-kb-{account}-{REGION}",
        docs_bucket=f"rl-data-kb-docs-{account}-{REGION}",
        functions=client("lambda"),
    )


def patiently(aws: Aws, call: Callable[[], Any], busy: frozenset[str] = BUSY) -> Any:
    """Call again while AWS says it is busy, with waits that double and are spread at random."""
    for attempt in range(ATTEMPTS):
        try:
            return call()
        except Exception as error:
            if contract.error_code(error) not in busy or attempt == ATTEMPTS - 1:
                raise
            aws.sleep(random.uniform(0.5, 1.0) * min(LONGEST_WAIT, 2.0**attempt))
    raise AssertionError("unreachable")


# --- input ----------------------------------------------------------------------------------------


def refuse_unredacted(text: str, where: str) -> None:
    """`where` must not repeat the text: it goes to a public log."""
    if redact_document(text)[1]:
        raise BuildError(f"{where} holds something the redaction would remove")


def plan(chunks: Sequence[dict], documents: Sequence[dict], version: int) -> list[dict]:
    """The manifest without token counts. Refuses input that did not come from kb.collect and kb.chunk."""
    if not chunks:
        raise BuildError("there are no chunks: run kb.collect and kb.chunk first")
    if len({(chunk["chunker"], chunk["model_id"]) for chunk in chunks}) != 1:
        raise BuildError("the chunks come from more than one chunker or model")
    if chunks[0]["model_id"] != contract.MODEL_ID:
        raise BuildError("the chunks were made for another embedding model")
    if len({chunk["chunk_id"] for chunk in chunks}) != len(chunks):
        raise BuildError("a chunk ID is there twice")
    by_id = {document["doc_id"]: document for document in documents}
    if bad := [number for number, doc_id in enumerate(by_id, 1) if not contract.is_doc_id(doc_id)]:
        raise BuildError(f"the doc_id of document {bad[0]} in documents.ndjson does not fit the event schema")
    events = []
    for chunk in chunks:
        document = by_id.get(chunk["doc_id"])
        if document is None or document["content_sha256"] != chunk["doc_content_sha256"]:
            raise BuildError(f"chunks.ndjson and documents.ndjson do not belong together: {chunk['doc_id']}")
        # The collector has redacted the text already. This is the last place before it leaves the machine.
        for part in (chunk["text"], chunk["doc_id"], chunk["title"], *chunk["heading_path"]):
            refuse_unredacted(part, f"chunk {chunk['chunk_id']}")
        events.append(manifest.event(chunk, document, version))
    return events


# --- documents bucket -----------------------------------------------------------------------------


def manifest_key(version: int) -> str:
    return f"{MANIFESTS}v{version}.ndjson"


def summary_key(version: int) -> str:
    return f"{MANIFESTS}v{version}.summary.json"


def cache_key(chunk_id: str) -> str:
    return f"cache/{contract.MODEL_ID}/{contract.DIMENSION}/{chunk_id}.json"


def read_object(aws: Aws, key: str) -> bytes | None:
    try:
        return aws.s3.get_object(Bucket=aws.docs_bucket, Key=key)["Body"].read()
    except Exception as error:
        if contract.error_code(error) == "NoSuchKey":
            return None
        raise


def write_object(aws: Aws, key: str, body: bytes, content_type: str, **conditions: str) -> None:
    aws.s3.put_object(Bucket=aws.docs_bucket, Key=key, Body=body, ContentType=content_type, **conditions)


def finished_versions(aws: Aws) -> list[int]:
    found, token = [], {}
    while True:
        page = aws.s3.list_objects_v2(Bucket=aws.docs_bucket, Prefix=MANIFESTS, **token)
        for item in page.get("Contents", []):
            if match := re.fullmatch(re.escape(MANIFESTS) + r"v([1-9][0-9]*)\.ndjson", item["Key"]):
                found.append(int(match[1]))
        if not page.get("IsTruncated"):
            return sorted(found)
        token = {"ContinuationToken": page["NextContinuationToken"]}


def newest_release(aws: Aws, finished: Sequence[int]) -> int | None:
    for version in sorted(finished, reverse=True):
        if json.loads(read_object(aws, summary_key(version)) or b"{}").get("kind") == "release":
            return version
    return None


def upload_documents(aws: Aws, version: int, documents: Sequence[dict], folder: Path) -> None:
    """The redacted text of this version, in a folder of its own: this role cannot delete an object, so in
    a shared folder a removed document would look like a current one for ever. For the same reason a document
    that is removed between a failed build and its repeat stays in the folder. The manifest is what counts."""
    prefix = f"docs/v{version}/"
    bodies = [(folder / document["doc_id"]).read_bytes() for document in documents]
    for number, body in enumerate(bodies, 1):  # all of them before the first upload
        refuse_unredacted(body.decode("utf-8"), f"the file of document {number} in documents.ndjson")
    for document, body in zip(documents, bodies, strict=True):
        write_object(aws, prefix + document["doc_id"], body, "text/markdown; charset=utf-8")


# --- embeddings -----------------------------------------------------------------------------------


def checked(answer: dict, where: str) -> tuple[list[float], int]:
    vector, tokens = answer.get("embedding"), answer.get("inputTextTokenCount")
    if not isinstance(vector, list) or len(vector) != contract.DIMENSION or not all(map(math.isfinite, vector)):
        raise BuildError(f"{where} is not a vector of {contract.DIMENSION} numbers")
    if not any(vector):  # the cosine distance of a zero vector does not exist
        raise BuildError(f"{where} is a zero vector")
    if not isinstance(tokens, int) or tokens < 1:
        raise BuildError(f"{where} has no token count")
    return vector, tokens


def embedding(aws: Aws, chunk: dict, *, use_cache: bool = True) -> Embedding:
    return _embed(aws, chunk["chunk_id"], chunk["text"], use_cache)


def query_embedding(aws: Aws, text: str, *, use_cache: bool = True) -> Embedding:
    return _embed(aws, f"query-{contract.sha256_text(text)}", text, use_cache)


def _embed(aws: Aws, name: str, text: str, use_cache: bool) -> Embedding:
    """`use_cache=False` neither reads nor writes the cache: it measures whether the model repeats itself."""
    key = cache_key(name)
    if use_cache and (cached := read_object(aws, key)):
        return Embedding(*checked(json.loads(cached), f"the cache entry {key}"), reused=True)
    request = contract.embedding_request(text)
    answer = json.loads(patiently(aws, lambda: aws.bedrock.invoke_model(**request))["body"].read())
    vector, tokens = checked(answer, "the model's answer")
    if use_cache:
        entry = {"embedding": vector, "inputTextTokenCount": tokens}
        write_object(aws, key, contract.canonical_json(entry).encode("utf-8"), "application/json")
    return Embedding(vector, tokens, reused=False)


# --- vector bucket --------------------------------------------------------------------------------


def live_version(aws: Aws) -> str:
    return aws.ssm.get_parameter(Name=POINTER)["Parameter"]["Value"]


def index_exists(aws: Aws, name: str) -> bool:
    try:
        aws.vectors.get_index(vectorBucketName=aws.vector_bucket, indexName=name)
    except Exception as error:
        if contract.error_code(error) == "NotFoundException":
            return False
        raise
    return True


def create_index(aws: Aws, name: str) -> None:
    request = {
        "vectorBucketName": aws.vector_bucket,
        "indexName": name,
        "dataType": "float32",
        "dimension": contract.DIMENSION,
        "distanceMetric": "cosine",
        "metadataConfiguration": {"nonFilterableMetadataKeys": list(contract.NON_FILTERABLE_METADATA)},
        "tags": TAGS,
    }
    # The name may stay taken for a moment after a delete.
    patiently(aws, lambda: aws.vectors.create_index(**request), BUSY | {"ConflictException"})


def index_keys(aws: Aws, name: str) -> Iterator[str]:
    token = {}
    while True:
        page = aws.vectors.list_vectors(vectorBucketName=aws.vector_bucket, indexName=name, **token)
        yield from (vector["key"] for vector in page["vectors"])
        if not page.get("nextToken"):
            return
        token = {"nextToken": page["nextToken"]}


def delete_index(aws: Aws, name: str) -> None:
    """Delete an index. One that is gone already is fine: the answer of the first try can be lost."""
    try:
        patiently(aws, lambda: aws.vectors.delete_index(vectorBucketName=aws.vector_bucket, indexName=name))
    except Exception as error:
        if contract.error_code(error) != "NotFoundException":
            raise


def write_index(aws: Aws, name: str, chunks: Sequence[dict], embeddings: Sequence[Embedding]) -> None:
    if index_exists(aws, name):
        delete_index(aws, name)
    create_index(aws, name)
    vectors = [
        {"key": chunk["chunk_id"], "data": {"float32": found.vector}, "metadata": manifest.metadata(chunk)}
        for chunk, found in zip(chunks, embeddings, strict=True)
    ]
    for start in range(0, len(vectors), BATCH):
        batch = vectors[start : start + BATCH]
        patiently(aws, lambda: aws.vectors.put_vectors(vectorBucketName=aws.vector_bucket, indexName=name, vectors=batch))
    if Counter(index_keys(aws, name)) != Counter(chunk["chunk_id"] for chunk in chunks):
        raise BuildError(f"{name} does not hold exactly the chunks that were written")


# --- the build ------------------------------------------------------------------------------------


def usd(tokens: int) -> str:
    """Decimal dollars without exponent and trailing zeros, as data-interfaces-v1 writes money."""
    text = format(tokens * USD_PER_MILLION_TOKENS / 1_000_000, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def summarize(events: Sequence[dict], documents: Sequence[dict], embeddings: Sequence[Embedding], kind: str) -> dict:
    embedded = sum(found.tokens for found in embeddings if not found.reused)
    redactions: Counter[str] = Counter()
    for document in documents:
        redactions.update(document["redactions"])
    payload = events[0]["payload"]
    return {
        "index_version": payload["index_version"],
        "kind": kind,
        "chunker": payload["chunker"],
        "model_id": payload["gen_ai_request_model"],
        "dimension": payload["dimension"],
        "documents": len(documents),
        "chunks": len(events),
        "chunks_by_trust": dict(Counter(event["payload"]["trust"] for event in events)),
        "chunks_by_collection": dict(Counter(event["payload"]["collection"] for event in events)),
        # Of this run. What a failed run before it embedded is in the cache and counts as reused.
        "chunks_embedded": sum(not found.reused for found in embeddings),
        "tokens_embedded": embedded,
        "tokens_reused": sum(found.tokens for found in embeddings if found.reused),
        "cost_usd": usd(embedded),
        "usd_per_million_tokens": str(USD_PER_MILLION_TOKENS),
        "redactions": dict(redactions),
    }


def build(
    aws: Aws, version: int, chunks: Sequence[dict], documents: Sequence[dict], folder: Path, *, kind: str = "release"
) -> dict | None:
    """Build the version and return its summary, or None when it was finished before from the same input.

    `kind` is "release" or "drill". A drill version is never released and never counts as one to go back to.
    """
    if kind not in KINDS:
        raise ValueError(f"unknown kind {kind!r}")
    events = plan(chunks, documents, version)
    name = contract.index_name(version)
    finished = finished_versions(aws)
    newest = max(finished, default=0)
    if version in finished:
        if not manifest.same_input(manifest.parse(read_object(aws, manifest_key(version)) or b""), events):
            raise BuildError(f"v{version} is finished and was built from other input: build v{newest + 1}")
        if not index_exists(aws, name):
            raise BuildError(f"v{version} is finished and its index was deleted since: build v{newest + 1}")
        return None
    if version != newest + 1:
        raise BuildError(f"the next version is v{newest + 1}, not v{version}")
    if live_version(aws) == str(version):
        raise BuildError(f"the live pointer is at v{version}, which has no manifest: set the pointer first")

    upload_documents(aws, version, documents, folder)
    embeddings = [embedding(aws, chunk) for chunk in chunks]
    write_index(aws, name, chunks, embeddings)

    by_id = {document["doc_id"]: document for document in documents}
    events = [
        manifest.event(chunk, by_id[chunk["doc_id"]], version, found.tokens)
        for chunk, found in zip(chunks, embeddings, strict=True)
    ]
    before = newest_release(aws, finished)  # not a drill: its poisoned documents would look like removed ones
    previous = manifest.parse(read_object(aws, manifest_key(before)) or b"") if before else []
    summary = {
        **summarize(events, documents, embeddings, kind),
        "built_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
        "built_from_commit": os.environ.get("GITHUB_SHA"),
        "previous_version": before,
        "changes": manifest.compare(previous, events),
    }
    text = json.dumps(summary, indent=2, sort_keys=True) + "\n"
    write_object(aws, summary_key(version), text.encode("utf-8"), "application/json")
    # The condition refuses the write if a manifest is there after all.
    write_object(aws, manifest_key(version), manifest.serialize(events), "application/x-ndjson", IfNoneMatch="*")
    return summary


def report(summary: dict) -> str:
    """The summary as Markdown for the page of the run."""
    changes = summary["changes"]
    rows = [
        ("Documents", summary["documents"]),
        ("Chunks", summary["chunks"]),
        ("Chunks by trust", ", ".join(f"{count} {name}" for name, count in sorted(summary["chunks_by_trust"].items()))),
        ("Tokens embedded", summary["tokens_embedded"]),
        ("Tokens reused", summary["tokens_reused"]),
        ("Cost of the embeddings", f"{summary['cost_usd']} USD"),
        ("Compared with", f"v{summary['previous_version']}" if summary["previous_version"] else "nothing, first version"),
        (
            "Chunks new / same / new metadata / removed",
            " / ".join(
                str(changes[f"chunks_{name}"]) for name in ("new", "unchanged", "with_new_metadata", "removed")
            ),
        ),
        (
            "Documents new / changed / removed",
            " / ".join(str(len(changes[f"documents_{name}"])) for name in ("new", "changed", "removed")),
        ),
        ("Redactions", ", ".join(f"{count} {name}" for name, count in sorted(summary["redactions"].items())) or "none"),
    ]
    head = f"## Index v{summary['index_version']} is built, not released\n\n| | |\n|---|---|\n"
    return head + "".join(f"| {label} | {value} |\n" for label, value in rows)


def positive(text: str) -> int:
    if not re.fullmatch(r"[1-9][0-9]{0,5}", text):
        raise argparse.ArgumentTypeError("a version is a whole number from 1")
    return int(text)


def guarded(program: str, action: Callable[[], int]) -> int:
    """Run a command of the pipeline: its return code, 2 for a refusal of ours, 1 for anything unexpected.

    Every command that talks to AWS goes through here, because the log of the run is public.
    """
    try:
        return action()
    except BuildError as error:
        print(f"{program}: {error}", file=sys.stderr)
        return 2
    except Exception as error:
        ours = [frame for frame in traceback.extract_tb(error.__traceback__) if Path(frame.filename).parent == HERE]
        place = f"{Path(ours[-1].filename).name}, {ours[-1].name}, line {ours[-1].lineno}" if ours else "unknown place"
        print(f"{program}: {contract.error_code(error)} in {place}", file=sys.stderr)
        return 1


def publish(text: str) -> None:
    """Print Markdown and put it on the page of the run."""
    print(text)
    if page := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(page, "a", encoding="utf-8") as handle:
            handle.write(text)


def main(argv: Sequence[str] | None = None, aws: Aws | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m kb.build_index", description=__doc__.splitlines()[0])
    parser.add_argument("--version", type=positive, required=True)
    args = parser.parse_args(argv)

    def action() -> int:
        chunks = list(contract.read_ndjson(contract.CHUNKS))
        documents = list(contract.read_ndjson(contract.DOCUMENTS))
        summary = build(aws or connect(), args.version, chunks, documents, contract.DOCS)
        if summary is None:
            publish(f"## Index v{args.version} was finished before from the same input\n\nNothing written, 0 tokens embedded.\n")
        else:
            publish(report(summary))
        return 0

    return guarded("build_index", action)


if __name__ == "__main__":
    sys.exit(main())
