"""A fake AWS that keeps its state, and a small corpus. Shared by the tests of the build and of what follows it.

No boto3, no network. The fake follows the documentation where the pipeline relies on it: at most 500
vectors in PutVectors, no second index with one name, If-None-Match, pages, NoSuchKey, metadata filters.
"""

from __future__ import annotations

import hashlib
import io
import json
import math

from kb import build_index, contract

ACCOUNT = "1" * 12  # as in an ARN that must not reach the log
SHA = "a" * 40


class AwsError(Exception):
    """Shaped like botocore's ClientError."""

    def __init__(self, code: str) -> None:
        super().__init__(f"{code} on arn:aws:s3:::rl-data-kb-docs-{ACCOUNT}")
        self.response = {"Error": {"Code": code, "Message": str(self)}}


def model_answer(text: str, dimension: int = contract.DIMENSION) -> dict:
    """What the fake model says: another vector and token count for another text."""
    seed = hashlib.sha256(text.encode()).digest()
    return {"embedding": [(seed[i % 32] + 1) / 256 for i in range(dimension)], "inputTextTokenCount": len(text.split())}


def cosine_distance(left: list[float], right: list[float]) -> float:
    dot = sum(a * b for a, b in zip(left, right, strict=True))
    return 1.0 - dot / (math.hypot(*left) * math.hypot(*right))


def matches(metadata: dict, wanted: dict | None) -> bool:
    """The two forms of a filter that this project uses: {key: {"$eq": value}} and {"$and": [...]}."""
    if not wanted:
        return True
    if "$and" in wanted:
        return all(matches(metadata, part) for part in wanted["$and"])
    ((key, condition),) = wanted.items()
    assert key in contract.FILTERABLE_METADATA and set(condition) == {"$eq"}
    return metadata.get(key) == condition["$eq"]


class FakeAws:
    """All clients in one object. `fail[operation]` is a list of errors, one for each next call.

    `indexes` maps an index name to its vectors by key, `objects` an S3 key to its bytes, `pointer` is the
    value of /rl/data/kb/index_live, `calls` lists every request in order.
    """

    PAGE = 3

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.indexes: dict[str, dict[str, dict]] = {}
        self.settings: dict[str, dict] = {}
        self.pointer = "none"
        self.fail: dict[str, list[Exception | None]] = {}
        self.calls: list[tuple[str, dict]] = []
        self.waits: list[float] = []

    def aws(self) -> build_index.Aws:
        return build_index.Aws(self, self, self, self, "vector-bucket", "docs-bucket", self.waits.append, self)

    def _call(self, name: str, request: dict) -> None:
        self.calls.append((name, request))
        assert request.get("Bucket", "docs-bucket") == "docs-bucket"
        assert request.get("vectorBucketName", "vector-bucket") == "vector-bucket"
        if self.fail.get(name) and (error := self.fail[name].pop(0)):
            raise error

    def count(self, name: str) -> int:
        return sum(called == name for called, _ in self.calls)

    # bedrock-runtime
    def invoke_model(self, **request):
        self._call("invoke_model", request)
        body = json.loads(request["body"])
        return {"body": io.BytesIO(json.dumps(model_answer(body["inputText"], body["dimensions"])).encode())}

    # s3
    def get_object(self, **request):
        self._call("get_object", request)
        if request["Key"] not in self.objects:
            raise AwsError("NoSuchKey")
        return {"Body": io.BytesIO(self.objects[request["Key"]])}

    def put_object(self, **request):
        self._call("put_object", request)
        if request.get("IfNoneMatch") == "*" and request["Key"] in self.objects:
            raise AwsError("PreconditionFailed")
        self.objects[request["Key"]] = request["Body"]

    def list_objects_v2(self, **request):
        self._call("list_objects_v2", request)
        keys = sorted(key for key in self.objects if key.startswith(request["Prefix"]))
        start = int(request.get("ContinuationToken", 0))
        page = {"Contents": [{"Key": key} for key in keys[start : start + self.PAGE]], "IsTruncated": False}
        if start + self.PAGE < len(keys):
            page.update(IsTruncated=True, NextContinuationToken=str(start + self.PAGE))
        return page

    # s3vectors
    def get_index(self, **request):
        self._call("get_index", request)
        if request["indexName"] not in self.indexes:
            raise AwsError("NotFoundException")
        settings = self.settings.get(request["indexName"], {})
        return {"index": {"indexMode": "ENHANCED", "metadataConfiguration": settings.get("metadataConfiguration", {})}}

    def create_index(self, **request):
        self._call("create_index", request)
        if request["indexName"] in self.indexes:
            raise AwsError("ConflictException")
        self.indexes[request["indexName"]] = {}
        self.settings[request["indexName"]] = request

    def delete_index(self, **request):
        self._call("delete_index", request)
        del self.indexes[request["indexName"]]

    def put_vectors(self, **request):
        self._call("put_vectors", request)
        assert 1 <= len(request["vectors"]) <= 500
        for vector in request["vectors"]:
            self.indexes[request["indexName"]][vector["key"]] = vector

    def list_vectors(self, **request):
        self._call("list_vectors", request)
        keys = sorted(self.indexes[request["indexName"]])
        start, size = int(request.get("nextToken", 0)), 400
        page = {"vectors": [{"key": key} for key in keys[start : start + size]]}
        if start + size < len(keys):
            page["nextToken"] = str(start + size)
        return page

    def list_indexes(self, **request):
        self._call("list_indexes", request)
        names = sorted(self.indexes)
        start = int(request.get("nextToken", 0))
        page = {"indexes": [{"indexName": name} for name in names[start : start + self.PAGE]]}
        if start + self.PAGE < len(names):
            page["nextToken"] = str(start + self.PAGE)
        return page

    def query_vectors(self, **request):
        """Exact search. The real service searches approximately: a test that needs that changes the answer."""
        self._call("query_vectors", request)
        query = request["queryVector"]["float32"]
        found = [
            {"key": key, "distance": cosine_distance(vector["data"]["float32"], query), "metadata": vector["metadata"]}
            for key, vector in self.indexes[request["indexName"]].items()
            if matches(vector["metadata"], request.get("filter"))
        ]
        found.sort(key=lambda vector: (vector["distance"], vector["key"]))
        shown = {"key"} | {
            name
            for name, wish in (("distance", "returnDistance"), ("metadata", "returnMetadata"))
            if request.get(wish)
        }
        vectors = [{name: vector[name] for name in shown} for vector in found[: request["topK"]]]
        return {"vectors": vectors, "distanceMetric": "cosine"}

    # ssm
    def get_parameter(self, **request):
        self._call("get_parameter", request)
        assert request["Name"] == "/rl/data/kb/index_live"
        return {"Parameter": {"Value": self.pointer}}

    def put_parameter(self, **request):
        self._call("put_parameter", request)
        assert request["Name"] == "/rl/data/kb/index_live" and request["Overwrite"] is True
        self.pointer = request["Value"]

    # lambda: the search function, as far as its answer shows which version is live
    def invoke(self, **request):
        self._call("invoke", request)
        if not self.pointer.isdigit():
            answer = {"status": "disabled", "message": "kb disabled"}
        else:
            answer = {"status": "ok", "index_version": int(self.pointer), "results": [{"chunk_id": "c1"}]}
        return {"Payload": io.BytesIO(json.dumps(answer).encode())}


class Corpus:
    """A small corpus on disk. `texts` is {document: [chunk texts]}."""

    def __init__(self, folder, texts: dict[str, list[str]], trust: str = "reviewed") -> None:
        self.folder, self.documents, self.chunks = folder, [], []
        for name, parts in sorted(texts.items()):
            doc_id, content = f"demo/{name}.md", contract.sha256_text("\n".join(parts))
            path = folder / doc_id
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes("\n".join(parts).encode("utf-8"))  # LF on every system, as the collector writes
            shared = {"title": name, "doc_type": "runbook", "trust": trust, "collection": "lab", "git_sha": SHA}
            self.documents.append(
                {
                    **shared,
                    "doc_id": doc_id,
                    "source_repo": "example/demo",
                    "source_path": f"{name}.md",
                    "committed_at": "2026-12-01T10:00:00.000Z",
                    "content_sha256": content,
                    "redactions": {"arn": 2} if name == "a" else {},
                }
            )
            for position, text in enumerate(parts):
                self.chunks.append(
                    {
                        **shared,
                        "chunk_id": contract.chunk_id(doc_id, position, text, "c1"),
                        "doc_id": doc_id,
                        "position": position,
                        "heading_path": [name, "Fix"],
                        "section": "Fix",
                        "text": text,
                        "est_tokens": 1,
                        "chunker": "c1",
                        "model_id": contract.MODEL_ID,
                        "doc_content_sha256": content,
                    }
                )
