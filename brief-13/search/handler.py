"""The Lambda function rl-data-fn-kb-search: search the live version of the knowledge index.

Input    {"query": text up to 500 characters, "k": 1 to 10 (default 5), "doc_type": optional}
Output   {"status": "ok", "index_version": n, "results": [...]}
         {"status": "disabled", "message": "kb disabled"}
         {"status": "invalid", "message": what is wrong with the input}
         {"status": "error", "message": the error code}

* Both parameters are read on every call and never cached, so the switch and a rollback work at once.
  Anything but a readable `true` and a version number means disabled.
* Only chunks with trust = "reviewed" are searched. The input cannot change that: an unknown key is
  refused. IAM cannot enforce the filter, this code is the control.
* The text of a result is data quoted from a document. This function never acts on it, and whoever
  shows it to a model must not either.
* Neither the query nor any text is logged. An error message of AWS can hold an ARN with the account
  ID, so only its code leaves the function.
"""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Mapping
from functools import cache
from typing import Any

from kb import contract

MAX_QUERY_CHARS = 500
MAX_K = 10
DEFAULT_K = 5
MAX_TEXT_CHARS = 1_200
VERSION = re.compile(r"[1-9][0-9]{0,5}")


class InvalidInput(Exception):
    """The caller's mistake. Its text is safe to return: it never repeats a value of the input."""


class Disabled(Exception):
    """The knowledge base must not answer now."""


@cache
def client(service: str) -> Any:
    # Imported here, because the offline tests run without boto3; in Lambda it comes with the runtime.
    import boto3
    from botocore.config import Config

    retries = {"total_max_attempts": 3, "mode": "standard"}
    return boto3.client(service, config=Config(connect_timeout=2, read_timeout=8, retries=retries))


def parse_input(event: object) -> tuple[str, int, str | None]:
    if not isinstance(event, Mapping):
        raise InvalidInput("the input must be an object")
    if event.keys() - {"query", "k", "doc_type"}:
        raise InvalidInput("allowed keys: query, k, doc_type")
    query = event.get("query")
    if not isinstance(query, str) or not query.strip():
        raise InvalidInput("query must be a non-empty text")
    if len(query) > MAX_QUERY_CHARS:
        raise InvalidInput(f"query is longer than {MAX_QUERY_CHARS} characters")
    k = event.get("k", DEFAULT_K)
    if isinstance(k, bool) or not isinstance(k, int) or not 1 <= k <= MAX_K:
        raise InvalidInput(f"k must be a whole number from 1 to {MAX_K}")
    doc_type = event.get("doc_type")
    if doc_type is not None and doc_type not in contract.DOC_TYPES:
        raise InvalidInput(f"doc_type must be one of {', '.join(contract.DOC_TYPES)}")
    return query, k, doc_type


def live_version() -> int:
    """The version to search, or Disabled. One call for both parameters, so they belong together."""
    enabled, pointer = os.environ["ENABLED_PARAMETER"], os.environ["INDEX_LIVE_PARAMETER"]
    try:
        answer = client("ssm").get_parameters(Names=[enabled, pointer])
        values = {parameter["Name"]: parameter["Value"] for parameter in answer["Parameters"]}
    except Exception as error:  # whatever went wrong, a switch that cannot be read is off
        raise Disabled(f"parameters unreadable: {contract.error_code(error)}") from None
    if values.get(enabled) != "true":
        raise Disabled("switched off")
    if not VERSION.fullmatch(values.get(pointer, "")):
        raise Disabled("no live version")
    return int(values[pointer])


def embed(text: str) -> list[float]:
    answer = client("bedrock-runtime").invoke_model(**contract.embedding_request(text))
    return json.loads(answer["body"].read())["embedding"]


def metadata_filter(doc_type: str | None) -> dict:
    trusted = {"trust": {"$eq": contract.TRUSTED}}
    return {"$and": [trusted, {"doc_type": {"$eq": doc_type}}]} if doc_type else trusted


def result(vector: Mapping, version: int) -> dict:
    metadata = vector["metadata"]
    return {
        "evidence_id": f"ev:chunk:{vector['key']}@v{version}",
        "chunk_id": vector["key"],
        "doc_id": metadata["doc_id"],
        "doc_type": metadata["doc_type"],
        "heading_path": metadata["heading_path"],
        "distance": vector["distance"],
        "text": metadata["text"][:MAX_TEXT_CHARS],
    }


def search(query: str, k: int, doc_type: str | None, version: int) -> list[dict]:
    answer = client("s3vectors").query_vectors(
        vectorBucketName=os.environ["VECTOR_BUCKET"],
        indexName=contract.index_name(version),
        topK=k,
        queryVector={"float32": embed(query)},
        filter=metadata_filter(doc_type),
        returnMetadata=True,
        returnDistance=True,
    )
    # The index applies the filter. If it ever returned anything else, no answer is better than that one.
    if any(vector["metadata"].get("trust") != contract.TRUSTED for vector in answer["vectors"]):
        raise RuntimeError("the index returned a chunk that is not reviewed")
    return [result(vector, version) for vector in answer["vectors"]]


def lambda_handler(event: object, context: object = None) -> dict:
    started = time.monotonic()
    log: dict[str, object] = {}
    try:
        query, k, doc_type = parse_input(event)
        log.update(k=k, doc_type=doc_type, query_chars=len(query))
        version = live_version()
        log["index_version"] = version
        results = search(query, k, doc_type, version)
        log["results"] = len(results)
        answer = {"status": "ok", "index_version": version, "results": results}
    except InvalidInput as error:
        answer = {"status": "invalid", "message": str(error)}
    except Disabled as error:
        log["reason"] = str(error)
        answer = {"status": "disabled", "message": "kb disabled"}
    except Exception as error:  # the message can hold an ARN; the code is enough to find the cause
        log["error"] = contract.error_code(error)
        answer = {"status": "error", "message": contract.error_code(error)}
    print(json.dumps({"status": answer["status"], **log, "ms": round((time.monotonic() - started) * 1000)}))
    return answer
