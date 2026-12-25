"""The index build against a fake AWS that keeps its state, so a run can fail in the middle and be repeated."""

from __future__ import annotations

import copy
import hashlib
import io
import json
import re

import pytest

from kb import build_index, contract, manifest
from tests import role
from tests.fake_aws import ACCOUNT, SHA, AwsError, Corpus, FakeAws, model_answer

SCHEMA = json.loads(
    (contract.ROOT / "handover/brief-11/contracts/kb_chunk_indexed-v1.schema.json").read_text(encoding="utf-8")
)


TEXTS = {"a": ["start the timer", "check the disk"], "b": ["restart the pod now"]}


@pytest.fixture
def fake() -> FakeAws:
    return FakeAws()


@pytest.fixture
def corpus(tmp_path):
    return lambda texts=TEXTS, **options: Corpus(tmp_path / "docs", texts, **options)


def run(fake: FakeAws, corpus: Corpus, version: int = 1) -> dict | None:
    return build_index.build(fake.aws(), version, corpus.chunks, corpus.documents, corpus.folder)


# --- what the brief asks for ----------------------------------------------------------------------


def test_the_same_corpus_as_the_next_version_embeds_nothing(fake, corpus):
    first = run(fake, corpus())
    second = run(fake, corpus(), 2)
    assert (first["tokens_embedded"], first["tokens_reused"], first["chunks_embedded"]) == (10, 0, 3)
    assert (second["tokens_embedded"], second["tokens_reused"], second["cost_usd"]) == (0, 10, "0")
    assert fake.count("invoke_model") == 3
    left, right = fake.indexes["rl-kb-v1"], fake.indexes["rl-kb-v2"]
    assert left == right and len(left) == 3
    assert second["changes"]["chunks_unchanged"] == 3 and second["changes"]["documents_changed"] == []


def test_one_changed_document_embeds_only_its_changed_chunk(fake, corpus):
    run(fake, corpus())
    summary = run(fake, corpus({**TEXTS, "a": ["start the timer", "check the disk space"]}), 2)
    assert (summary["tokens_embedded"], summary["chunks_embedded"]) == (4, 1)
    assert summary["changes"] | {"chunks_with_new_metadata": 1} == summary["changes"], "its other chunk has a new hash"
    assert summary["changes"]["documents_changed"] == ["demo/a.md"]
    assert (summary["changes"]["chunks_new"], summary["changes"]["chunks_removed"]) == (1, 1)


def test_a_removed_document_is_not_in_the_next_version(fake, corpus):
    run(fake, corpus())
    summary = run(fake, corpus({"b": TEXTS["b"]}), 2)
    assert summary["changes"]["documents_removed"] == ["demo/a.md"] and summary["changes"]["chunks_removed"] == 2
    assert {vector["metadata"]["doc_id"] for vector in fake.indexes["rl-kb-v2"].values()} == {"demo/b.md"}
    assert not [key for key in fake.objects if key.startswith("docs/v2/demo/a")]


def test_new_trust_reaches_the_index_without_an_embedding(fake, corpus):
    run(fake, corpus())
    summary = run(fake, corpus(trust="unreviewed"), 2)
    assert summary["tokens_embedded"] == 0 and summary["changes"]["chunks_with_new_metadata"] == 3
    assert {vector["metadata"]["trust"] for vector in fake.indexes["rl-kb-v2"].values()} == {"unreviewed"}


# --- the index ------------------------------------------------------------------------------------


def test_the_index_has_the_settings_the_search_relies_on(fake, corpus):
    run(fake, corpus())
    settings = fake.settings["rl-kb-v1"]
    assert (settings["dataType"], settings["dimension"], settings["distanceMetric"]) == ("float32", 512, "cosine")
    fixed = settings["metadataConfiguration"]["nonFilterableMetadataKeys"]
    assert "text" in fixed and not {"trust", "doc_type", "collection"} & set(fixed)
    assert len(fixed) <= 10
    assert settings["tags"] == {
        "Project": "aws-reliability-lab",
        "Repo": "project51",
        "ManagedBy": "brief-13/kb-release",
    }
    for vector in fake.indexes["rl-kb-v1"].values():
        assert set(vector["metadata"]) == {"trust", "doc_type", "collection", *fixed}


@pytest.mark.parametrize("version", [1, 2])
def test_every_chunk_has_the_vector_and_the_tokens_of_its_own_text(fake, corpus, version):
    """In version 1 they come from the model, in version 2 from the cache. A mix-up would make every search
    wrong, and nothing else would show it."""
    for number in range(1, version + 1):
        run(fake, corpus(), number)
    lines = manifest.parse(fake.objects[f"kb/manifests/v{version}.ndjson"])
    assert [line["payload"]["chunk_id"] for line in lines] == [chunk["chunk_id"] for chunk in corpus().chunks]
    for chunk, line in zip(corpus().chunks, lines, strict=True):
        answer = model_answer(chunk["text"])
        vector = fake.indexes[f"rl-kb-v{version}"][chunk["chunk_id"]]
        assert vector["data"] == {"float32": answer["embedding"]} and vector["metadata"]["text"] == chunk["text"]
        assert line["payload"]["gen_ai_usage_input_tokens"] == answer["inputTextTokenCount"]


def test_vectors_are_written_by_500(fake, corpus):
    run(fake, corpus({"a": [f"line {number}" for number in range(1_001)]}))
    assert [len(request["vectors"]) for name, request in fake.calls if name == "put_vectors"] == [500, 500, 1]
    assert len(fake.indexes["rl-kb-v1"]) == 1_001


def test_a_missing_vector_stops_the_build_before_the_manifest(fake, corpus, monkeypatch):
    monkeypatch.setattr(fake, "list_vectors", lambda **request: {"vectors": [{"key": "x"}]})
    with pytest.raises(build_index.BuildError, match="does not hold exactly"):
        run(fake, corpus())
    assert not [key for key in fake.objects if key.startswith("kb/manifests/")]


# --- repeated and interrupted runs ----------------------------------------------------------------


def test_a_finished_version_is_not_written_again(fake, corpus):
    run(fake, corpus())
    objects, writes = dict(fake.objects), ("put_object", "create_index", "delete_index", "put_vectors", "invoke_model")
    before = [fake.count(name) for name in writes]
    assert run(fake, corpus()) is None
    assert [fake.count(name) for name in writes] == before and fake.objects == objects


def test_a_finished_version_refuses_other_input(fake, corpus):
    run(fake, corpus())
    for other in (corpus({"b": TEXTS["b"]}), corpus(trust="unreviewed")):
        with pytest.raises(build_index.BuildError, match="other input: build v2"):
            run(fake, other)


def test_a_finished_version_whose_index_is_gone_is_not_rebuilt(fake, corpus):
    run(fake, corpus())
    fake.indexes.clear()
    with pytest.raises(build_index.BuildError, match="deleted since: build v2"):
        run(fake, corpus())


@pytest.mark.parametrize("operation", ["invoke_model", "put_vectors", "list_vectors", "create_index"])
def test_a_failed_run_can_be_repeated_and_pays_nothing_twice(fake, corpus, operation):
    fake.fail[operation] = [None, AwsError("AccessDenied")] if operation == "invoke_model" else [AwsError("AccessDenied")]
    with pytest.raises(AwsError):
        run(fake, corpus())
    assert build_index.finished_versions(fake.aws()) == []
    assert run(fake, corpus())["chunks"] == 3
    paid = {json.loads(request["body"])["inputText"] for name, request in fake.calls if name == "invoke_model"}
    refused = 1 if operation == "invoke_model" else 0
    assert fake.count("invoke_model") == len(paid) + refused == 3 + refused


def test_the_manifest_is_the_last_write_and_is_never_replaced(fake, corpus):
    run(fake, corpus())
    keys = [request["Key"] for name, request in fake.calls if name == "put_object"]
    assert keys[-2:] == ["kb/manifests/v1.summary.json", "kb/manifests/v1.ndjson"]
    assert fake.calls[-1][1]["IfNoneMatch"] == "*"


def test_the_live_version_is_never_deleted(fake, corpus):
    fake.pointer = "1"
    fake.indexes["rl-kb-v1"] = {"old": {}}
    with pytest.raises(build_index.BuildError, match="live pointer"):
        run(fake, corpus())
    assert fake.indexes == {"rl-kb-v1": {"old": {}}}


@pytest.mark.parametrize("version", [2, 10])
def test_no_version_is_skipped(fake, corpus, version):
    with pytest.raises(build_index.BuildError, match="the next version is v1"):
        run(fake, corpus(), version)


def test_versions_are_ordered_as_numbers_over_several_pages(fake, corpus):
    for version in range(1, 11):
        assert run(fake, corpus(), version)["previous_version"] == (version - 1 or None)
    assert build_index.finished_versions(fake.aws()) == list(range(1, 11))


@pytest.mark.parametrize("doc_id", ["demo/never restart the pod.md", "demo/" + "a" * 196, "readme.md"])
def test_a_path_that_the_event_schema_refuses_stops_the_build(fake, corpus, doc_id):
    """A finished manifest is never rewritten, so a line that the lake refuses must not get into one."""
    made = corpus({"a": ["start the timer"]})
    for record in made.documents + made.chunks:
        record["doc_id"] = doc_id
    with pytest.raises(build_index.BuildError, match="doc_id of document 1 .* does not fit"):
        run(fake, made)
    assert fake.objects == {}


def test_a_document_that_was_not_redacted_is_not_uploaded(fake, corpus):
    """The uploaded file holds more than the chunks do, for example the front matter."""
    secret = "someone" + "@" + "example.com"
    made = corpus()
    (made.folder / "demo/b.md").write_text(f"owner: {secret}\n", encoding="utf-8")
    with pytest.raises(build_index.BuildError, match="file of document 2 .* redaction would remove") as refusal:
        run(fake, made)
    assert secret not in str(refusal.value) and fake.objects == {}


# --- the role -------------------------------------------------------------------------------------


def test_a_build_is_not_compared_with_a_drill(fake, corpus):
    run(fake, corpus(), 1)
    one = corpus()
    build_index.build(fake.aws(), 2, one.chunks, one.documents, one.folder, kind="drill")
    assert run(fake, corpus(), 3)["previous_version"] == 1


def test_the_role_allows_every_call_of_the_build(fake, corpus):
    for version in (1, 2):
        fake.indexes[contract.index_name(version)] = {}  # what a failed run left, so that a delete is needed
        run(fake, corpus(), version)
    role.check(fake.calls, "s3vectors:DeleteIndex", "s3vectors:TagResource", "s3:PutObject")


# --- the model ------------------------------------------------------------------------------------


def test_a_busy_model_is_asked_again_with_growing_waits(fake, corpus):
    fake.fail["invoke_model"] = [AwsError("ThrottlingException")] * 4
    assert run(fake, corpus())["chunks_embedded"] == 3
    assert len(fake.waits) == 4
    for attempt, wait in enumerate(fake.waits):
        assert 0.5 * 2**attempt <= wait <= 2**attempt


def test_a_model_that_stays_busy_stops_the_build(fake, corpus):
    fake.fail["invoke_model"] = [AwsError("ThrottlingException")] * 100
    with pytest.raises(AwsError):
        run(fake, corpus())
    assert fake.count("invoke_model") == build_index.ATTEMPTS and fake.indexes == {}


@pytest.mark.parametrize(
    "answer",
    [
        {"embedding": [0.1] * 511, "inputTextTokenCount": 1},
        {"embedding": [0.0] * 512, "inputTextTokenCount": 1},
        {"embedding": [float("nan")] * 512, "inputTextTokenCount": 1},
        {"embedding": [0.1] * 512},
        {"embedding": [0.1] * 512, "inputTextTokenCount": 0},
        {},
    ],
)
def test_a_bad_vector_reaches_neither_the_cache_nor_the_index(fake, corpus, monkeypatch, answer):
    body = json.dumps(answer).encode()
    monkeypatch.setattr(fake, "invoke_model", lambda **request: {"body": io.BytesIO(body)})
    with pytest.raises(build_index.BuildError, match="the model's answer"):
        run(fake, corpus())
    assert not [key for key in fake.objects if key.startswith("cache/")] and fake.indexes == {}


def test_the_cache_key_names_model_and_dimension(fake, corpus):
    run(fake, corpus())
    cached = [key for key in fake.objects if key.startswith("cache/")]
    assert len(cached) == 3
    assert all(re.fullmatch(r"cache/amazon\.titan-embed-text-v2:0/512/[0-9a-f]{64}\.json", key) for key in cached)


# --- input ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda c: c.chunks.clear(), "no chunks"),
        (lambda c: c.chunks[0].update(chunker="para1"), "more than one chunker"),
        (lambda c: [chunk.update(model_id="other") for chunk in c.chunks], "another embedding model"),
        (lambda c: c.chunks.append(c.chunks[0]), "there twice"),
        (lambda c: c.documents.pop(0), "do not belong together: demo/a.md"),
        (lambda c: c.documents[0].update(content_sha256="0" * 64), "do not belong together: demo/a.md"),
        (lambda c: c.chunks[0].update(text="mail to someone" + "@" + "example.com"), "redaction would remove"),
        (lambda c: c.chunks[0].update(text="account " + "123456789" + "012"), "redaction would remove"),
        (lambda c: c.chunks[0].update(title="account " + "123456789" + "012"), "redaction would remove"),
        (lambda c: c.chunks[0].update(heading_path=["a", "123456789" + "012"]), "redaction would remove"),
    ],
)
def test_bad_input_stops_before_any_call(fake, corpus, change, message):
    broken = corpus()
    change(broken)
    with pytest.raises(build_index.BuildError, match=message):
        run(fake, broken)
    assert fake.calls == []


# --- manifest -------------------------------------------------------------------------------------


def errors(value: object, schema: dict) -> list[str]:
    """The few keywords this schema uses. The environment of the check has no JSON Schema library."""
    known = {"type", "pattern", "maxLength", "minimum", "enum", "const", "description"}
    assert schema.keys() <= known, schema.keys() - known
    kinds = {"string": str, "integer": int}
    return [
        keyword
        for keyword, ok in (
            ("type", "type" not in schema or type(value) is kinds[schema["type"]]),
            ("pattern", "pattern" not in schema or re.search(schema["pattern"], str(value))),
            ("maxLength", len(str(value)) <= schema.get("maxLength", 10**6)),
            ("minimum", "minimum" not in schema or (isinstance(value, int) and value >= schema["minimum"])),
            ("enum", "enum" not in schema or value in schema["enum"]),
            ("const", "const" not in schema or value == schema["const"]),
        )
        if not ok
    ]


def test_every_line_is_an_event_of_the_shared_envelope(fake, corpus):
    run(fake, corpus())
    lines = manifest.parse(fake.objects["kb/manifests/v1.ndjson"])
    assert len(lines) == 3 and len({line["event_id"] for line in lines}) == 3
    for line in lines:
        assert set(line) == {
            "event_id", "event_type", "schema_version", "source", "occurred_at", "source_repo", "source_commit",
            "source_path", "batch_id", "content_sha256", "synthetic", "payload",
        }  # fmt: skip
        assert (line["event_type"], line["source"], line["synthetic"]) == ("kb_chunk_indexed", "kb_index", False)
        assert (line["source_repo"], line["source_commit"]) == ("example/demo", SHA)
        assert re.fullmatch("[0-9a-f]{16}", line["batch_id"]) and re.fullmatch("[0-9a-f]{64}", line["event_id"])
        payload = line["payload"]
        assert set(payload) == set(SCHEMA["required"]) == set(SCHEMA["properties"])
        assert {key: found for key in payload if (found := errors(payload[key], SCHEMA["properties"][key]))} == {}


def test_two_versions_share_no_event_and_no_batch(fake, corpus):
    """The lake merges by event_id: with a shared one, version 2 would replace the history of version 1."""
    run(fake, corpus())
    run(fake, corpus(), 2)
    first, second = (manifest.parse(fake.objects[f"kb/manifests/v{version}.ndjson"]) for version in (1, 2))
    for field in ("event_id", "batch_id"):
        assert not {line[field] for line in first} & {line[field] for line in second}


def test_hashes_follow_the_worked_example_of_the_shared_document():
    """The values of section 3.4 of data-interfaces-v1, computed there from a real file."""
    assert manifest.digest(["drill_run", "pdobesh/project43", "2026-12-16-oom-kill-1"]) == (
        "49d4e9fc2753172ea04a378f077fed65729d7d8517f3d4780af278da2c375869"
    )
    batch = ["drills_b03", "2026-12-16", "e38527147aa252bf2e23ff77c53b0c9bd0ff3d39", 1]
    assert manifest.digest(batch)[:16] == "6fb7179c7d808ccb"


def test_the_schema_knows_every_value_of_the_contract():
    allowed = {name: rule["enum"] for name, rule in SCHEMA["properties"].items() if "enum" in rule}
    assert allowed == {
        "doc_type": list(contract.DOC_TYPES),
        "trust": list(contract.TRUST),
        "collection": list(contract.COLLECTIONS),
    }
    assert SCHEMA["properties"]["gen_ai_request_model"]["const"] == contract.MODEL_ID
    assert SCHEMA["properties"]["doc_id"]["pattern"] == f"^{contract.DOC_ID_PATTERN}$"
    assert SCHEMA["properties"]["doc_id"]["maxLength"] == contract.DOC_ID_MAX_CHARS
    assert SCHEMA["properties"]["dimension"]["const"] == contract.DIMENSION


def test_the_manifest_has_no_time_of_the_run_and_no_free_text(fake, corpus):
    other = FakeAws()
    run(fake, corpus())
    run(other, corpus())
    data = fake.objects["kb/manifests/v1.ndjson"]
    assert data == other.objects["kb/manifests/v1.ndjson"], "two builds of one input give the same bytes"
    assert data.isascii() and b"start the timer" not in data and b"Fix" not in data


def test_any_metadata_changes_the_hash_that_stands_for_it(corpus):
    chunk = corpus().chunks[0]
    original = manifest.digest(manifest.metadata(chunk))
    for field in contract.FILTERABLE_METADATA + contract.NON_FILTERABLE_METADATA:
        changed = copy.deepcopy(chunk)
        changed[field] = ["other"] if field == "heading_path" else "other"
        assert manifest.digest(manifest.metadata(changed)) != original, field


# --- summary and command --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tokens", "cost"), [(0, "0"), (1, "0.000000021"), (106_062, "0.002227302"), (1_000_000_000, "21")]
)
def test_money(tokens, cost):
    assert build_index.usd(tokens) == cost


@pytest.fixture
def command(corpus, monkeypatch, tmp_path):
    ready = corpus()
    contract.write_ndjson(tmp_path / "chunks.ndjson", ready.chunks)
    contract.write_ndjson(tmp_path / "documents.ndjson", ready.documents)
    monkeypatch.setattr(contract, "CHUNKS", tmp_path / "chunks.ndjson")
    monkeypatch.setattr(contract, "DOCUMENTS", tmp_path / "documents.ndjson")
    monkeypatch.setattr(contract, "DOCS", ready.folder)
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "page.md"))
    monkeypatch.setenv("GITHUB_SHA", SHA)
    return lambda fake, version="1": build_index.main(["--version", version], fake.aws())


def test_the_command_reports_the_build_and_its_repetition(fake, command, capsys, tmp_path):
    assert command(fake) == 0 and command(fake) == 0
    out = capsys.readouterr().out
    assert "| Tokens embedded | 10 |" in out and "| Redactions | 2 arn |" in out
    assert "0 tokens embedded" in out
    assert (tmp_path / "page.md").read_text(encoding="utf-8").count("## Index v1") == 2
    summary = json.loads(fake.objects["kb/manifests/v1.summary.json"])
    assert summary["built_from_commit"] == SHA and summary["kind"] == "release"
    assert summary["cost_usd"] == "0.00000021" and summary["chunks_by_trust"] == {"reviewed": 3}


def test_an_aws_error_is_reported_without_its_message(fake, command, capsys):
    fake.fail["put_vectors"] = [AwsError("AccessDeniedException")]
    assert command(fake) == 1
    captured = capsys.readouterr()
    assert "AccessDeniedException in " in captured.err and "line " in captured.err
    assert ACCOUNT not in captured.out + captured.err and "arn:" not in captured.out + captured.err


@pytest.mark.parametrize("version", ["0", "01", "-1", "1.0", "v1", "", "1 ", "\u0661"])
def test_the_command_takes_only_a_version_number(fake, command, version):
    with pytest.raises(SystemExit):
        command(fake, version)
    assert fake.calls == []


def test_a_delete_whose_first_answer_was_lost_is_fine(fake):
    fake.fail["delete_index"] = [AwsError("NotFoundException")]
    build_index.delete_index(fake.aws(), "rl-kb-v9")
    fake.fail["delete_index"] = [AwsError("AccessDeniedException")]
    with pytest.raises(AwsError):
        build_index.delete_index(fake.aws(), "rl-kb-v9")
