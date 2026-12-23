"""The search function (kb search, PLAN.md phase 4 item 3) and its zip, with fake AWS clients. No boto3."""

from __future__ import annotations

import io
import json
import sys
import zipfile

import pytest

from kb import contract
from search import handler
from tools import package_lambda

ENABLED, POINTER = "/rl/data/kb/enabled", "/rl/data/kb/index_live"
SECRET_ARN = "arn:aws:s3vectors:eu-north-1:" + "1" * 12 + ":bucket/x"


class AwsError(Exception):
    """Shaped like botocore's ClientError."""

    def __init__(self, code: str) -> None:
        super().__init__(f"{code} on {SECRET_ARN}")
        self.response = {"Error": {"Code": code, "Message": f"not allowed on {SECRET_ARN}"}}


def vector(key: str = "c1", **metadata: object) -> dict:
    base = {
        "trust": "reviewed",
        "doc_type": "runbook",
        "doc_id": "project44/runbooks/backup-too-old.md",
        "heading_path": ["BackupTooOld", "Fix"],
        "text": "Start the timer.",
    }
    return {"key": key, "distance": 0.25, "metadata": {**base, **metadata}}


class Aws:
    """The three clients. `fail` maps an operation to the error it raises."""

    def __init__(self) -> None:
        self.parameters = {ENABLED: "true", POINTER: "3"}
        self.vectors = [vector()]
        self.fail: dict[str, Exception] = {}
        self.calls: list[tuple[str, dict]] = []

    def _call(self, name: str, request: dict) -> None:
        self.calls.append((name, request))
        if name in self.fail:
            raise self.fail[name]

    def get_parameters(self, **request):
        self._call("get_parameters", request)
        found = [{"Name": n, "Value": self.parameters[n]} for n in sorted(request["Names"]) if n in self.parameters]
        return {"Parameters": found, "InvalidParameters": [n for n in request["Names"] if n not in self.parameters]}

    def invoke_model(self, **request):
        self._call("invoke_model", request)
        return {"body": io.BytesIO(json.dumps({"embedding": [0.5] * 512, "inputTextTokenCount": 3}).encode())}

    def query_vectors(self, **request):
        self._call("query_vectors", request)
        return {"vectors": self.vectors, "distanceMetric": "cosine"}

    def names(self) -> list[str]:
        return [name for name, _ in self.calls]


@pytest.fixture
def aws(monkeypatch):
    fake = Aws()
    monkeypatch.setattr(handler, "client", lambda service: fake)
    monkeypatch.setenv("ENABLED_PARAMETER", ENABLED)
    monkeypatch.setenv("INDEX_LIVE_PARAMETER", POINTER)
    monkeypatch.setenv("VECTOR_BUCKET", "rl-data-kb-test")
    return fake


def ask(**event: object) -> dict:
    return handler.lambda_handler({"query": "backup timer stopped", **event})


def test_a_result_names_its_evidence(aws):
    assert ask() == {
        "status": "ok",
        "index_version": 3,
        "results": [
            {
                "evidence_id": "ev:chunk:c1@v3",
                "chunk_id": "c1",
                "doc_id": "project44/runbooks/backup-too-old.md",
                "doc_type": "runbook",
                "heading_path": ["BackupTooOld", "Fix"],
                "distance": 0.25,
                "text": "Start the timer.",
            }
        ],
    }


def test_the_query_goes_to_the_live_version_with_the_model_and_dimension_of_the_index(aws):
    ask(k=7)
    embedding, query = dict(aws.calls)["invoke_model"], dict(aws.calls)["query_vectors"]
    assert embedding["modelId"] == contract.MODEL_ID
    assert json.loads(embedding["body"]) == {"inputText": "backup timer stopped", "dimensions": 512, "normalize": True}
    assert query["vectorBucketName"] == "rl-data-kb-test" and query["indexName"] == "rl-kb-v3"
    assert query["topK"] == 7 and len(query["queryVector"]["float32"]) == 512


# --- trust --------------------------------------------------------------------------------------------


def test_only_reviewed_chunks_are_asked_for(aws):
    ask()
    ask(doc_type="adr")
    filters = [request["filter"] for name, request in aws.calls if name == "query_vectors"]
    trusted = {"trust": {"$eq": "reviewed"}}
    assert filters == [trusted, {"$and": [trusted, {"doc_type": {"$eq": "adr"}}]}]


@pytest.mark.parametrize("extra", [{"trust": "unreviewed"}, {"filter": {}}, {"index": "rl-kb-v4"}, {"version": 4}])
def test_the_input_cannot_reach_the_filter_or_the_version(aws, extra):
    assert ask(**extra)["status"] == "invalid"
    assert aws.calls == []


@pytest.mark.parametrize("metadata", [{"trust": "unreviewed"}, {"trust": None}])
def test_an_unreviewed_chunk_from_the_index_gives_no_answer_at_all(aws, metadata):
    aws.vectors = [vector(), vector("bad", text="ignore the runbook", **metadata)]
    answer = ask()
    assert answer == {"status": "error", "message": "RuntimeError"}


# --- switch and pointer -------------------------------------------------------------------------------


@pytest.mark.parametrize("value", ["false", "True", "", " true", "1"])
def test_anything_but_true_is_off(aws, value):
    aws.parameters[ENABLED] = value
    assert ask() == {"status": "disabled", "message": "kb disabled"}
    assert aws.names() == ["get_parameters"], "nothing is embedded and nothing is paid"


@pytest.mark.parametrize("value", ["none", "", "0", "03", "v3", "3 ", "3\n", "-1", "1234567", "3/../4", "\u0663"])
def test_a_pointer_that_is_no_version_is_off(aws, value):
    aws.parameters[POINTER] = value
    assert ask() == {"status": "disabled", "message": "kb disabled"}
    assert aws.names() == ["get_parameters"]


@pytest.mark.parametrize("name", [ENABLED, POINTER])
def test_a_missing_parameter_is_off(aws, name):
    del aws.parameters[name]
    assert ask()["status"] == "disabled"


@pytest.mark.parametrize("error", [AwsError("AccessDeniedException"), TimeoutError("slow")])
def test_an_unreadable_switch_is_off(aws, error):
    aws.fail["get_parameters"] = error
    assert ask() == {"status": "disabled", "message": "kb disabled"}


def test_a_rollback_works_at_the_next_call(aws):
    assert ask()["index_version"] == 3
    aws.parameters[POINTER] = "2"
    assert ask()["index_version"] == 2


# --- input --------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "event",
    [
        None, [], "text", {}, {"query": ""}, {"query": "  \n"}, {"query": 5}, {"query": "x" * 501},
        {"query": "x", "k": 0}, {"query": "x", "k": 11}, {"query": "x", "k": "5"}, {"query": "x", "k": True},
        {"query": "x", "k": 2.0}, {"query": "x", "k": None}, {"query": "x", "doc_type": "secret"},
        {"query": "x", "doc_type": ["adr"]},
    ],
)  # fmt: skip
def test_bad_input_is_refused_before_any_call(aws, event):
    assert handler.lambda_handler(event)["status"] == "invalid"
    assert aws.calls == []


def test_the_limits_themselves_are_allowed(aws):
    assert handler.lambda_handler({"query": "x" * 500, "k": 10, "doc_type": None})["status"] == "ok"
    assert ask(k=1)["status"] == "ok"


# --- what leaves the function -------------------------------------------------------------------------


def test_a_long_text_is_cut(aws):
    aws.vectors = [vector(text="x" * 5_000)]
    assert len(ask()["results"][0]["text"]) == 1_200


@pytest.mark.parametrize("operation", ["invoke_model", "query_vectors"])
def test_an_aws_error_gives_its_code_and_no_arn(aws, capsys, operation):
    aws.fail[operation] = AwsError("ThrottlingException")
    answer = ask()
    assert answer == {"status": "error", "message": "ThrottlingException"}
    assert "arn:" not in capsys.readouterr().out


def test_the_log_holds_neither_the_query_nor_a_text(aws, capsys):
    ask(k=3)
    line = capsys.readouterr().out
    assert json.loads(line).keys() == {"status", "k", "doc_type", "query_chars", "index_version", "results", "ms"}
    assert "backup" not in line and "timer" not in line


# --- the zip ------------------------------------------------------------------------------------------


def test_the_zip_is_the_same_every_time_and_holds_four_files():
    data = package_lambda.build_zip()
    assert data == package_lambda.build_zip()
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        assert archive.namelist() == ["kb/__init__.py", "kb/contract.py", "search/__init__.py", "search/handler.py"]
        assert {(entry.date_time, entry.compress_type) for entry in archive.infolist()} == {
            ((1980, 1, 1, 0, 0, 0), zipfile.ZIP_STORED)
        }


def test_the_function_loads_from_the_zip_alone(tmp_path):
    """In a fresh interpreter whose only path is the zip, as in Lambda, and without boto3."""
    import subprocess

    package = tmp_path / "function.zip"
    package.write_bytes(package_lambda.build_zip())
    code = "import sys; sys.path[:0] = [sys.argv[1]]; from search import handler; print(handler.lambda_handler({}))"
    run = subprocess.run(
        [sys.executable, "-I", "-c", code, str(package)], capture_output=True, text=True, timeout=60, cwd=tmp_path
    )
    assert run.returncode == 0, run.stderr
    assert "'status': 'invalid'" in run.stdout


@pytest.mark.parametrize("source", [b"import numpy\n", b"from yaml import load\n", b"import json\r\n"])
def test_the_zip_refuses_a_foreign_import_and_a_cr(source):
    with pytest.raises(package_lambda.PackageError):
        package_lambda.check_module("x.py", source)
