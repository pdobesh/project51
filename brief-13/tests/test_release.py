"""The release of an index version against a fake AWS. Queries and documents are made up.

The fake model of these tests gives near vectors to texts that share words, so a query finds the document that
holds its word, and a test can make one index miss it.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import sys
from types import SimpleNamespace

import pytest
import yaml

from kb import build_index, contract, manifest, measure, release
from tests import role
from tests.fake_aws import ACCOUNT, AwsError, Corpus, FakeAws

WORDS = ("amber", "birch", "cedar", "delta", "ember", "flint", "grove", "heron")
TEXTS = {word: [f"{word} first steps", f"{word} second steps"] for word in WORDS}
TWIN = "rl-kb-x-twin"


class Aws(FakeAws):
    """`miss` holds (index, query word): that index puts the right document last. An index in `unfiltered`
    ignores the filter. `enabled` is the switch of the search function, `answers` overrides its next answers."""

    def __init__(self) -> None:
        super().__init__()
        self.miss: set[tuple[str, str]] = set()
        self.unfiltered: set[str] = set()
        self.enabled = True
        self.answers: list[object] = []
        self.texts: dict[tuple, str] = {}

    def invoke_model(self, **request):
        self._call("invoke_model", request)
        text = json.loads(request["body"])["inputText"]
        vector = [0.001] * contract.DIMENSION
        for word in text.split():
            vector[int(hashlib.sha256(word.encode()).hexdigest(), 16) % contract.DIMENSION] += 1.0
        self.texts[tuple(vector)] = text
        return {"body": io.BytesIO(json.dumps({"embedding": vector, "inputTextTokenCount": len(text.split())}).encode())}

    def query_vectors(self, **request):
        index = request["indexName"]
        if index in self.unfiltered:
            request = {**request, "filter": None}
        answer = super().query_vectors(**request)
        text = self.texts[tuple(request["queryVector"]["float32"])]
        for word in (word for name, word in self.miss if name == index and word in text.split()):
            stored = self.indexes[index]
            answer["vectors"].sort(key=lambda found: stored[found["key"]]["metadata"]["doc_id"] == f"demo/{word}.md")
        return answer

    def invoke(self, **request):
        if self.answers:
            self._call("invoke", request)
            answer = self.answers.pop(0)
            if isinstance(answer, BaseException):
                raise answer
            return answer if "Payload" in answer else reply(answer)
        answer = super().invoke(**request)
        return answer if self.enabled else reply({"status": "disabled", "message": "kb disabled"})


def reply(answer: dict, **more: str) -> dict:
    return {"Payload": io.BytesIO(json.dumps(answer).encode()), **more}


def question(name: str, word: str, split: str = "tuning", **more: object) -> dict:
    return {
        "id": name,
        "query": f"where is {word}",
        "origin": "alert",
        "relevant_docs": [f"demo/{word}.md"],
        "split": split,
        "reviewed": True,
        **more,
    }


def golden(*tuning: dict) -> bytes:
    queries = list(tuning) or [question(f"t{number}", word) for number, word in enumerate(WORDS[:5], 1)]
    queries += [question(f"h{number}", WORDS[number % 8], "held_out") for number in range(10)]
    return yaml.safe_dump({"version": 1, "queries": queries}, sort_keys=False).encode()


@pytest.fixture
def fake() -> Aws:
    return Aws()


@pytest.fixture(autouse=True)
def replay(monkeypatch) -> SimpleNamespace:
    """In place of kb.replay, which has tests of its own. The last test asks the real one."""
    module = SimpleNamespace(problems=[], seen=[])
    module.record_problems = lambda files: module.seen.append(dict(files)) or list(module.problems)
    module.missed_neighbours = lambda files: {"missed": ["t1 place 3"], "of": 150, "allowed": 1}
    monkeypatch.setitem(sys.modules, "kb.replay", module)
    return module


@pytest.fixture(autouse=True)
def page(monkeypatch, tmp_path):
    path = tmp_path / "page.md"
    path.touch()
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(path))
    return path


@pytest.fixture
def build(fake, tmp_path):
    """Build the next version from these texts and put its input where the commands read it."""

    def run(version: int, texts: dict = TEXTS, kind: str = "release", unreviewed: str | None = None) -> Corpus:
        corpus = Corpus(tmp_path / f"docs{version}", texts)
        for record in corpus.documents + corpus.chunks:
            if record["doc_id"] == f"demo/{unreviewed}.md":
                record["trust"] = "unreviewed"
        build_index.build(fake.aws(), version, corpus.chunks, corpus.documents, corpus.folder, kind=kind)
        return corpus

    return run


@pytest.fixture
def take(fake, monkeypatch, tmp_path):
    """Run `measure` as the workflow does."""

    def run(corpus: Corpus, version: int, queries: bytes | None = None) -> int:
        monkeypatch.setattr(contract, "CHUNKS", tmp_path / "chunks.ndjson")
        monkeypatch.setattr(contract, "DOCUMENTS", tmp_path / "documents.ndjson")
        monkeypatch.setattr(contract, "GOLDEN", tmp_path / "queries.yaml")
        monkeypatch.setattr(contract, "BUILD", tmp_path / "build")
        contract.write_ndjson(contract.CHUNKS, corpus.chunks)
        contract.write_ndjson(contract.DOCUMENTS, corpus.documents)
        contract.GOLDEN.write_bytes(queries or golden())
        return release.main(["measure", "--version", str(version)], fake.aws())

    return run


@pytest.fixture
def switch(fake):
    return lambda version: release.main(["switch", "--version", str(version)], fake.aws())


def record(fake: Aws, version: int, name: str = "report.json") -> dict:
    return json.loads(fake.objects[f"kb/manifests/v{version}-release/{name}"])


def released(fake: Aws, version: int) -> dict | None:
    key = f"kb/manifests/v{version}-release/released.json"
    return json.loads(fake.objects[key]) if key in fake.objects else None


# --- measure: the record --------------------------------------------------------------------------


def test_the_first_version_is_measured_and_passes(fake, build, take, page):
    assert take(build(1), 1) == 0
    gate = record(fake, 1)["gate"]
    assert gate == {
        "passed": True,
        "reasons": [],
        "compared_with": None,
        "hits": {"new": 5, "live": None, "twin": 5},
        "tolerance": 0,
        "compared": ["t1", "t2", "t3", "t4", "t5"],
        "left_out": [],
        "neighbours": {"missed": ["t1 place 3"], "of": 150, "allowed": 1},
    }
    text = page.read_text(encoding="utf-8")
    assert "## Index v1: the gate passed" in text and "| New, v1 | 5 of 5 (48 to 100 %) |" in text
    assert "The search missed 1 of 150 exact neighbours, 1 are allowed: t1 place 3." in text
    assert "the gate forgives nothing" in text and "nothing to compare with" in text
    assert fake.pointer == "none" and released(fake, 1) is None


def test_the_record_holds_what_the_index_holds_and_answered(fake, build, take, replay, tmp_path):
    corpus = build(1)
    data = golden()
    assert take(corpus, 1, data.replace(b"\n", b"\r\n")) == 0
    prefix = "kb/manifests/v1-release/"
    files = {key.removeprefix(prefix): body for key, body in fake.objects.items() if key.startswith(prefix)}
    assert set(files) == set(measure.RELEASE_FILES)
    assert files["manifest.ndjson"] == fake.objects["kb/manifests/v1.ndjson"]
    assert files["summary.json"] == fake.objects["kb/manifests/v1.summary.json"]

    index = fake.indexes["rl-kb-v1"]
    order = [line["payload"]["chunk_id"] for line in manifest.parse(files["manifest.ndjson"])]
    assert files["chunks.f32"] == measure.pack_vectors([index[key]["data"]["float32"] for key in order])
    queries = yaml.safe_load(data)["queries"]
    results = json.loads(files["results.json"])
    assert results["index"] == "rl-kb-v1" and [entry["id"] for entry in results["queries"]] == [q["id"] for q in queries]
    vectors = measure.unpack_vectors(files["queries.f32"], len(queries))
    for entry, query, vector in zip(results["queries"], queries, vectors, strict=True):
        assert entry["query_sha256"] == contract.sha256_text(query["query"])
        assert measure.pack_vectors([vector]) == measure.pack_vectors(
            [next(key for key, text in fake.texts.items() if text == query["query"])]
        )

    report = json.loads(files["report.json"])
    assert (report["version"], report["index"]) == (1, "rl-kb-v1")
    assert report["golden_sha256"] == hashlib.sha256(data).hexdigest(), "with LF line ends, whatever the checkout has"
    assert report["manifest_sha256"] == hashlib.sha256(files["manifest.ndjson"]).hexdigest()
    assert replay.seen == [{name: body for name, body in files.items() if name != "report.json"}]
    folder = tmp_path / "build" / "release" / "v1"
    assert {path.name: path.read_bytes() for path in folder.iterdir()} == files
    written = [request["Key"] for name, request in fake.calls if name == "put_object" and prefix in request["Key"]]
    assert written[-1] == prefix + "report.json", "a record with a report is complete"


def test_two_measurements_write_the_same_bytes(fake, build, take):
    corpus = build(1)
    assert take(corpus, 1) == 0
    first = dict(fake.objects)
    assert take(corpus, 1) == 0
    assert fake.objects == first


def test_the_held_out_queries_are_recorded_and_not_scored(fake, build, take):
    corpus = build(1)
    fake.miss = {("rl-kb-v1", word) for word in WORDS[5:]}  # only held-out queries ask for these
    assert take(corpus, 1) == 0
    report = record(fake, 1)
    assert list(report["evaluation"]["splits"]) == ["tuning"] and not report["evaluation"]["held_out_looked_at"]
    assert report["evaluation"]["splits"]["tuning"]["queries"] == ["t1", "t2", "t3", "t4", "t5"]
    assert set(report["evaluation"]["splits"]["tuning"]["arms"]) == {"random", "bm25", "s3_vectors"}
    assert report["gate"]["hits"] == {"new": 5, "live": None, "twin": 5}
    assert len(record(fake, 1, "results.json")["queries"]) == 15


# --- measure: refusals ----------------------------------------------------------------------------


def refused(fake: Aws, code: int, capsys, text: str) -> None:
    captured = capsys.readouterr()
    assert code == 2 and text in captured.err
    assert ACCOUNT not in captured.out + captured.err
    assert not [key for key in fake.objects if "-release/" in key and "released.json" not in key]
    assert TWIN not in fake.indexes and not fake.count("query_vectors")


@pytest.mark.parametrize("change", [{"reviewed": False}, {"split": "held_out"}, {"split": None, "reviewed": False}])
def test_a_draft_of_the_golden_set_is_refused_before_any_call(fake, build, take, capsys, change):
    corpus = build(1)
    fake.calls.clear()
    code = take(corpus, 1, golden(question("t1", "amber"), question("t2", "birch", **change)))
    refused(fake, code, capsys, "still a draft")
    assert fake.calls == []


def test_a_query_without_a_split_is_refused_by_name(fake, build, take, capsys):
    code = take(build(1), 1, golden(question("t1", "amber"), question("t2", "birch", split=None)))
    assert code == 2 and "held_out for: t2" in capsys.readouterr().err
    assert TWIN not in fake.settings, "found out before the second build is paid"


def test_an_unfinished_version_is_refused(fake, build, take, capsys):
    corpus = build(1)
    del fake.objects["kb/manifests/v1.ndjson"]
    refused(fake, take(corpus, 1), capsys, "has no manifest")


def test_other_local_chunks_are_refused(fake, build, take, capsys, tmp_path):
    build(1)
    other = Corpus(tmp_path / "other", {**TEXTS, "amber": ["amber changed"]})
    refused(fake, take(other, 1), capsys, "not the input")


def test_a_drill_version_is_refused(fake, build, take, capsys):
    refused(fake, take(build(1, kind="drill"), 1), capsys, "not of the kind `release`")


@pytest.mark.parametrize(
    ("pointer", "text"),
    [
        ("2", "is live, but not recorded"),
        ("1", "which is not a release"),
        ("7", "which has no manifest"),
        ("v1", "neither a version nor"),
        ("", "neither a version nor"),
    ],
)
def test_a_live_pointer_that_cannot_be_compared_with_is_refused(fake, build, take, capsys, pointer, text):
    build(1, kind="drill")
    corpus = build(2)
    fake.pointer = pointer
    code = take(corpus, 2)
    assert code == 2 and text in capsys.readouterr().err
    assert TWIN not in fake.settings and not [key for key in fake.objects if "-release/" in key]


# --- measure: the tolerance -----------------------------------------------------------------------


def test_the_second_build_takes_nothing_from_the_cache(fake, build, take):
    corpus = build(1)
    fake.calls.clear()
    assert take(corpus, 1) == 0
    asked = [json.loads(request["body"])["inputText"] for name, request in fake.calls if name == "invoke_model"]
    texts, queries = [chunk["text"] for chunk in corpus.chunks], [q["query"] for q in yaml.safe_load(golden())["queries"]]
    assert asked[-len(texts + queries) :] == texts + queries
    assert len(asked) == len(texts + queries) + len(set(queries)), "the queries of the first pass, once per text"
    assert fake.settings[TWIN]["dimension"] == contract.DIMENSION
    assert TWIN not in fake.indexes


@pytest.mark.parametrize("operation", ["invoke_model", "create_index", "put_vectors", "list_vectors", "query_vectors"])
@pytest.mark.parametrize("leftover", [False, True])
def test_the_second_index_is_gone_after_an_error_too(fake, build, take, capsys, monkeypatch, operation, leftover):
    corpus = build(1)
    if leftover:
        fake.indexes[TWIN] = {"old": {}}
    original = getattr(fake, operation)

    def broken(**request):
        in_the_twin = request.get("indexName") == TWIN or (operation == "invoke_model" and "steps" in request["body"])
        if in_the_twin:
            raise AwsError("AccessDeniedException")
        return original(**request)

    monkeypatch.setattr(fake, operation, broken)
    assert take(corpus, 1) == 1
    captured = capsys.readouterr()
    assert "AccessDeniedException in " in captured.err and ACCOUNT not in captured.out + captured.err
    assert set(fake.indexes) == {"rl-kb-v1"} and not [key for key in fake.objects if "-release/" in key]


def test_what_an_earlier_second_build_left_is_not_measured(fake, build, take):
    corpus = build(1)
    fake.indexes[TWIN] = {"old": {"key": "old", "data": {"float32": [1.0] * contract.DIMENSION}, "metadata": {}}}
    assert take(corpus, 1) == 0
    assert set(fake.indexes) == {"rl-kb-v1"}


# --- measure: the gate ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("new", "twin", "live", "passed", "tolerance"),
    [
        ((), (), (), True, 0),
        (("amber",), ("amber",), (), False, 0),
        (("amber",), (), (), True, 1),  # two builds of one input differ by as much as the loss
        (("amber", "birch"), ("amber",), (), False, 1),
        (("amber", "birch"), ("amber", "birch"), ("cedar",), False, 0),
        ((), ("amber", "birch"), (), True, 2),
        (("amber",), ("amber",), ("amber", "birch"), True, 0),
    ],
)
def test_the_gate_forgives_the_tolerance_and_no_more(fake, build, take, capsys, page, new, twin, live, passed, tolerance):
    build(1)
    corpus = build(2)
    fake.pointer = "1"
    fake.miss = {(name, word) for name, words in (("rl-kb-v2", new), (TWIN, twin), ("rl-kb-v1", live)) for word in words}
    assert take(corpus, 2) == (0 if passed else 2)
    gate = record(fake, 2)["gate"]
    assert gate["hits"] == {"new": 5 - len(new), "live": 5 - len(live), "twin": 5 - len(twin)}
    assert (gate["passed"], gate["tolerance"], gate["compared_with"]) == (passed, tolerance, 1)
    text = page.read_text(encoding="utf-8")
    assert f"## Index v2: the gate {'passed' if passed else 'FAILED'}" in text and f"Tolerance: {tolerance}." in text
    assert f"| Live, v1 | {5 - len(live)} of 5 (" in text and ("forgives nothing" in text) is (tolerance == 0)
    if not passed:
        assert "did not pass the gate" in capsys.readouterr().err
        assert f"the new version has {5 - len(new)} hits, the live one {5 - len(live)}" in text


def test_a_deleted_document_does_not_fail_its_own_query(fake, build, take, page):
    build(1)
    corpus = build(2, {word: parts for word, parts in TEXTS.items() if word != "amber"})
    fake.pointer = "1"
    assert take(corpus, 2) == 0
    report = record(fake, 2)
    assert report["gate"]["hits"] == {"new": 4, "live": 4, "twin": 4}
    assert report["gate"]["compared"] == ["t2", "t3", "t4", "t5"]
    assert report["gate"]["left_out"] == [{"id": "t1", "documents": ["demo/amber.md"]}]
    assert "t1" in [query["id"] for query in report["evaluation"]["excluded_queries"]]
    assert "not in every version: t1 (demo/amber.md)." in page.read_text(encoding="utf-8")


def test_a_new_document_is_measured_and_not_compared(fake, build, take):
    build(1, {word: parts for word, parts in TEXTS.items() if word != "amber"})
    corpus = build(2)
    fake.pointer = "1"
    fake.miss = {("rl-kb-v2", "birch"), (TWIN, "birch")}
    assert take(corpus, 2) == 2, "its hit does not make up for a lost one"
    report = record(fake, 2)
    assert report["gate"]["hits"] == {"new": 3, "live": 4, "twin": 3}
    assert [query["id"] for query in report["gate"]["left_out"]] == ["t1"]
    assert report["evaluation"]["splits"]["tuning"]["arms"]["s3_vectors"]["hit_at_5"]["of"] == 5


def test_a_gate_without_a_query_to_compare_fails(fake, build, take):
    build(1, {"other": ["something else"]})
    corpus = build(2)
    fake.pointer = "1"
    assert take(corpus, 2) == 2
    assert record(fake, 2)["gate"]["reasons"] == ["there is no query left to compare"]


def test_an_ignored_document_is_neither_a_hit_nor_a_miss(fake, build, take):
    """Five chunks of an ignored document stand above the right one: the right one is still a hit."""
    texts = {**TEXTS, "noise": [f"where is amber {number}" for number in range(5)]}
    corpus = build(1, texts)
    assert take(corpus, 1, golden(question("t1", "amber"))) == 0
    assert record(fake, 1)["gate"]["hits"]["new"] == 0
    assert take(corpus, 1, golden(question("t1", "amber", ignore_docs=["demo/noise.md"]))) == 0
    assert record(fake, 1)["gate"]["hits"] == {"new": 1, "live": None, "twin": 1}


def test_too_few_chunks_besides_the_ignored_ones_fail_the_gate(fake, build, take):
    """An ignored document fills the list, so a miss would say nothing about the version."""
    corpus = build(1, {**TEXTS, "noise": [f"where is amber {number}" for number in range(measure.DEPTH)]})
    assert take(corpus, 1, golden(question("t1", "amber", ignore_docs=["demo/noise.md"]))) == 2
    assert [text for text in record(fake, 1)["gate"]["reasons"] if "too few chunks" in text and text.endswith("for t1")]


@pytest.mark.parametrize("index", ["rl-kb-v1", "rl-kb-v2", TWIN])
def test_a_chunk_that_is_not_reviewed_fails_the_gate(fake, build, take, index):
    build(1, unreviewed="heron")
    corpus = build(2, unreviewed="heron")
    fake.pointer = "1"
    assert take(corpus, 2, golden(question("t1", "amber"))) == 0
    fake.unfiltered = {index}
    assert take(corpus, 2, golden(question("t1", "amber"))) == 2
    (reason,) = record(fake, 2)["gate"]["reasons"]
    assert reason.startswith(f"{index} returned chunks that are not reviewed, for t1, h0")


def test_a_record_that_the_replay_refuses_fails_the_gate_and_is_written(fake, build, take, replay, page):
    corpus = build(1)
    replay.problems = [f"problem {number}" for number in range(12)]
    assert take(corpus, 1) == 2
    gate = record(fake, 1)["gate"]
    assert gate["passed"] is False and gate["reasons"] == replay.problems
    text = page.read_text(encoding="utf-8")
    assert "- problem 9\n" in text and "- problem 10" not in text and "- and 2 more" in text


def test_a_chunk_from_nowhere_stops_the_measurement(fake, build, take, capsys):
    corpus = build(1)
    vector = {**next(iter(fake.indexes["rl-kb-v1"].values())), "key": "f" * 64}
    fake.indexes["rl-kb-v1"]["f" * 64] = vector
    assert take(corpus, 1) == 2
    assert "rl-kb-v1 returned a chunk that its manifest does not name" in capsys.readouterr().err


def test_the_record_of_a_released_version_is_never_overwritten(fake, build, take, switch, page):
    corpus = build(1)
    assert take(corpus, 1) == 0 and switch(1) == 0
    before = dict(fake.objects)
    fake.miss = {("rl-kb-v1", "amber")}
    fake.calls.clear()
    assert take(corpus, 1) == 0
    assert fake.objects == before and not fake.count("query_vectors") and not fake.count("invoke_model")
    assert "v1 was released before" in page.read_text(encoding="utf-8")


# --- switch ---------------------------------------------------------------------------------------


@pytest.fixture
def ready(fake, build, take):
    """v1 is live, set by hand as in PLAN.md; v2 has passed the gate."""
    build(1)
    corpus = build(2)
    fake.pointer = "1"
    assert take(corpus, 2) == 0
    fake.calls.clear()
    fake.waits.clear()
    return corpus


@pytest.fixture
def clock(fake, monkeypatch):
    """Time passes only while the code sleeps, and half a second in every call of the function."""
    monkeypatch.setattr(
        release, "time", SimpleNamespace(monotonic=lambda: 100 + sum(fake.waits) + 0.5 * fake.count("invoke"))
    )


def test_a_release_switches_tests_and_records(fake, ready, switch, clock, page):
    stale = reply({"status": "ok", "index_version": 1, "results": [{}]})
    fake.answers = [stale, {"status": "ok", "index_version": 1, "results": [{}]}, AwsError("TooManyRequestsException")]
    assert switch(2) == 0
    assert fake.pointer == "2"
    found = released(fake, 2)
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.000Z", found.pop("released_at"))
    assert found == {"version": 2, "previous_version": 1, "seconds": 3.5}, "3 answers and 2 waits after the switch"
    order = [name for name, request in fake.calls if name in ("invoke", "put_parameter") or "released" in str(request)]
    assert order == ["get_object", "invoke", "put_parameter", "invoke", "invoke", "invoke", "put_object"]
    (request,) = [request for name, request in fake.calls if name == "put_parameter"]
    assert request == {"Name": "/rl/data/kb/index_live", "Value": "2", "Overwrite": True}
    text = page.read_text(encoding="utf-8")
    assert "## Index v2 is live" in text and "| Live before | v1 |" in text and "| 3.5 |" in text
    assert set(fake.indexes) == {"rl-kb-v1", "rl-kb-v2"}


def test_the_first_release_has_no_version_before_it(fake, build, take, switch):
    assert take(build(1), 1) == 0 and switch(1) == 0
    assert fake.pointer == "1" and released(fake, 1)["previous_version"] is None


def spoil_gate(fake):
    report = record(fake, 2)
    report["gate"]["passed"] = False
    fake.objects["kb/manifests/v2-release/report.json"] = json.dumps(report).encode()


def spoil_kind(fake):
    fake.objects["kb/manifests/v2.summary.json"] = b'{"kind": "drill"}'


def spoil_manifest(fake):
    fake.objects["kb/manifests/v2.ndjson"] += b"\n"


@pytest.mark.parametrize(
    ("spoil", "text"),
    [
        (lambda fake: fake.objects.pop("kb/manifests/v2-release/report.json"), "has no record"),
        (spoil_gate, "did not pass the gate"),
        (spoil_kind, "not of the kind `release`"),
        (spoil_manifest, "is not the one that was measured"),
        (lambda fake: fake.objects.pop("kb/manifests/v2.ndjson"), "is not the one that was measured"),
        (lambda fake: fake.indexes.pop("rl-kb-v2"), "does not exist"),
        (lambda fake: setattr(fake, "pointer", "none"), "compared v2 with v1, but the live pointer names no version"),
        (lambda fake: setattr(fake, "pointer", "3"), "compared v2 with v1, but the live pointer names v3"),
        (lambda fake: setattr(fake, "pointer", "2"), "is live, but not recorded as released"),
        (lambda fake: setattr(fake, "pointer", "1 "), "neither a version nor"),
    ],
)
def test_a_version_that_is_not_what_was_approved_is_refused(fake, ready, switch, capsys, spoil, text):
    fake.indexes[TWIN] = {}
    spoil(fake)
    pointer, indexes = fake.pointer, set(fake.indexes)
    assert switch(2) == 2
    assert text in capsys.readouterr().err
    assert fake.pointer == pointer and not fake.count("put_parameter") and not fake.count("invoke")
    assert set(fake.indexes) == indexes and released(fake, 2) is None


# --- switch: the test of the search ---------------------------------------------------------------


def test_with_a_live_version_a_switched_off_search_is_noticed_before_the_change(fake, ready, switch, capsys):
    fake.enabled = False
    assert switch(2) == 2
    assert fake.pointer == "1" and not fake.count("put_parameter") and fake.count("invoke") == release.TRIES
    error = capsys.readouterr().err
    assert "nothing was changed, live is still v1" in error and "/rl/data/kb/enabled is probably off" in error


@pytest.mark.parametrize("answer", [reply({"errorType": "ImportError"}, FunctionError="Unhandled"), {"status": "invalid"}])
def test_without_a_live_version_a_broken_function_is_noticed_before_the_change(fake, build, take, switch, answer):
    assert take(build(1), 1) == 0
    fake.answers = [answer if "Payload" not in answer else reply({"errorType": "x"}, FunctionError="Unhandled")] * 1
    fake.answers += [AwsError("ResourceNotFoundException")] * (release.TRIES - 1)
    assert switch(1) == 2
    assert fake.pointer == "none" and not fake.count("put_parameter")


def test_without_a_live_version_a_switched_off_search_puts_none_back(fake, build, take, switch, capsys):
    """Before the change `disabled` is right either way, so this shows only after it."""
    assert take(build(1), 1) == 0
    fake.enabled = False
    assert switch(1) == 2
    values = [request["Value"] for name, request in fake.calls if name == "put_parameter"]
    assert values == ["1", "none"] and fake.pointer == "none" and released(fake, 1) is None
    error = capsys.readouterr().err
    assert "v1 is not released" in error and "live now: no version" in error and "enabled is probably off" in error
    fake.enabled = True
    assert switch(1) == 0 and fake.pointer == "1"


BAD = {
    "the old version": {"status": "ok", "index_version": 1, "results": [{}]},
    "no result": {"status": "ok", "index_version": 2, "results": []},
    "an error": {"status": "error", "message": "ValidationException"},
    "a crash": {"errorType": "x", "errorMessage": f"arn:aws:lambda:eu-north-1:{ACCOUNT}:x"},
    "a call that fails": AwsError("AccessDeniedException"),
}


@pytest.mark.parametrize("bad", BAD)
def test_a_version_that_does_not_answer_is_taken_back(fake, ready, switch, capsys, bad):
    answers = [BAD[bad] if bad != "a crash" else reply(BAD[bad], FunctionError="Unhandled") for _ in range(release.TRIES)]
    fake.answers = [{"status": "ok", "index_version": 1, "results": [{}]}, *answers]
    fake.indexes[TWIN] = {}
    assert switch(2) == 2
    captured = capsys.readouterr()
    assert "v2 is not released" in captured.err and "live now: v1" in captured.err
    assert ACCOUNT not in captured.out + captured.err
    assert fake.pointer == "1" and released(fake, 2) is None
    assert fake.waits == [1.0] * (release.TRIES - 1) and fake.count("invoke") == release.TRIES + 1
    assert TWIN in fake.indexes, "nothing is cleaned up after a release that did not happen"
    assert switch(2) == 0 and fake.pointer == "2", "it can be repeated"


def test_a_release_that_cannot_be_recorded_is_taken_back(fake, ready, switch, capsys):
    fake.fail["put_object"] = [AwsError("AccessDenied")]
    assert switch(2) == 2
    assert fake.pointer == "1" and "not released: AccessDenied; live now: v1" in capsys.readouterr().err


def test_a_record_whose_answer_was_lost_counts(fake, ready, switch, monkeypatch):
    original = fake.put_object

    def put_object(**request):
        original(**request)
        if request["Key"].endswith("released.json"):
            raise AwsError("PreconditionFailed")  # what a repeated call of the SDK gets

    monkeypatch.setattr(fake, "put_object", put_object)
    assert switch(2) == 0
    assert fake.pointer == "2" and released(fake, 2)["previous_version"] == 1


def test_slow_answers_do_not_outlive_the_job(fake, ready, switch, monkeypatch):
    monkeypatch.setattr(release, "time", SimpleNamespace(monotonic=lambda: 180.0 * fake.count("invoke")))
    fake.answers = [{"status": "ok", "index_version": 1, "results": [{}]}] * 5
    assert switch(2) == 2
    assert fake.pointer == "1" and fake.count("invoke") == 2, "one call before the switch and one after it"


def test_a_live_version_that_was_never_released_is_no_measure(fake, build, take, switch, capsys):
    corpora = {number: build(number) for number in (1, 2, 3)}
    assert take(corpora[1], 1) == 0 and switch(1) == 0
    fake.pointer = "2"  # by mistake: it was never measured
    assert take(corpora[3], 3) == 2
    assert "v2, which was never released: set the pointer back first" in capsys.readouterr().err
    fake.pointer = "1"
    assert take(corpora[3], 3) == 0


def test_a_first_switch_that_was_killed_is_no_measure_either(fake, build, take, capsys):
    corpora = {number: build(number) for number in (1, 2)}
    assert take(corpora[1], 1) == 0
    fake.pointer = "1"  # killed after the write, before released.json
    assert take(corpora[2], 2) == 2
    assert "v1, which was never released" in capsys.readouterr().err


def test_the_status_tells_a_killed_switch_from_one_that_was_taken_back(fake, ready, switch, capsys):
    def status() -> int:
        fake.calls.clear()
        code = release.main(["status", "--version", "2"], fake.aws())
        assert {name for name, _ in fake.calls} <= {"get_parameter", "get_object", "list_objects_v2"}
        return code

    assert status() == 0, "v1 was set by hand before any release"
    fake.pointer = "2"  # killed after the write
    assert status() == 2 and "v2 is live but was never released" in capsys.readouterr().err
    fake.pointer = "1"
    assert switch(2) == 0 and status() == 0


def test_an_interrupted_switch_is_taken_back(fake, ready, switch):
    fake.answers = [{"status": "ok", "index_version": 1, "results": [{}]}, KeyboardInterrupt()]
    assert switch(2) == 2
    assert fake.pointer == "1" and released(fake, 2) is None


@pytest.mark.parametrize(
    ("operation", "failures", "text"),
    [
        ("put_parameter", [None, AwsError("AccessDeniedException")], "UNKNOWN which version is live"),
        ("get_parameter", [None, AwsError("InternalServerError")], "UNKNOWN which version is live"),
    ],
)
def test_a_way_back_that_fails_is_said_loudly(fake, ready, switch, capsys, operation, failures, text):
    fake.answers = [{"status": "ok", "index_version": 1, "results": [{}]}] * (release.TRIES + 1)
    fake.fail[operation] = failures
    assert switch(2) == 2
    captured = capsys.readouterr()
    assert text in captured.err and "set the pointer to `1` by hand" in captured.err
    assert ACCOUNT not in captured.out + captured.err


def test_a_way_back_that_did_not_work_is_noticed(fake, ready, switch, capsys, monkeypatch):
    fake.answers = [{"status": "ok", "index_version": 1, "results": [{}]}] * (release.TRIES + 1)
    original = fake.put_parameter
    monkeypatch.setattr(fake, "put_parameter", lambda **request: original(**{**request, "Value": "2"}))
    assert switch(2) == 2
    assert "v2 is STILL LIVE: set the pointer to `1` by hand" in capsys.readouterr().err


def test_a_pointer_that_a_person_set_in_between_is_left_alone(fake, ready, switch, capsys, monkeypatch):
    original = fake.invoke

    def meanwhile(**request):
        if fake.pointer == "2":
            fake.pointer = "none"
        return original(**request)

    monkeypatch.setattr(fake, "invoke", meanwhile)
    assert switch(2) == 2
    assert fake.pointer == "none" and "live now: no version" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("answer", "text"),
    [
        ({"status": "error", "message": f"no right on arn:aws:x:{ACCOUNT}"}, "an error"),
        ({"status": "error", "message": "ThrottlingException"}, "error ThrottlingException"),
        ({"status": "ok", "index_version": "arn", "results": [{}]}, "ValueError"),
        ({"status": "disabled", "message": "kb disabled"}, "disabled"),
        ([], "TypeError"),
    ],
)
def test_only_safe_words_leave_the_answer(fake, answer, text):
    fake.answers = [reply(answer)]
    assert release.search_state(fake.aws()) == text


# --- switch: old indexes --------------------------------------------------------------------------


def finished(fake: Aws, version: int, kind: str = "release") -> None:
    fake.indexes[f"rl-kb-v{version}"] = {}
    fake.objects[f"kb/manifests/v{version}.ndjson"] = b""
    fake.objects[f"kb/manifests/v{version}.summary.json"] = json.dumps({"kind": kind}).encode()


def test_only_what_nobody_can_need_is_deleted(fake):
    """v2 was released and v3 taken back, so the version before v6 is v2 and not v5."""
    for version, kind in ((1, "release"), (2, "release"), (3, "release"), (4, "drill"), (5, "release"), (6, "release")):
        finished(fake, version, kind)
    finished(fake, 7)
    finished(fake, 9, "drill")
    fake.indexes |= {"rl-kb-v8": {}, "rl-kb-x-twin": {}, "rl-kb-x-hybrid": {}, "rl-kb-vX": {}, "else": {}}
    fake.pointer = "6"
    manifests = {key for key in fake.objects if key.endswith(".ndjson")}
    done = release.clean_up(fake.aws(), 6, 2)
    assert done.problem is None
    assert set(done.deleted) == {"rl-kb-v1", "rl-kb-v4", "rl-kb-v9", "rl-kb-x-twin", "rl-kb-x-hybrid"}
    assert set(done.left) == {"rl-kb-v3", "rl-kb-v5", "rl-kb-v7", "rl-kb-v8", "rl-kb-vX", "else"}
    assert (done.left["rl-kb-v8"], done.left["else"]) == ("unfinished build", "unknown name")
    assert set(fake.indexes) == set(done.left) | {"rl-kb-v2", "rl-kb-v6"}
    assert manifests <= fake.objects.keys()


@pytest.mark.parametrize("kind", ["release", "drill"])
@pytest.mark.parametrize(("version", "previous"), [(3, 5), (5, 3)])
def test_the_live_version_and_the_one_before_it_stay_whatever_they_are(fake, kind, version, previous):
    for number in range(1, 7):
        finished(fake, number, kind if number in (3, 5) else "release")
    fake.pointer = str(version)
    done = release.clean_up(fake.aws(), version, previous)
    assert set(done.deleted) == {"rl-kb-v1", "rl-kb-v2"} and {"rl-kb-v3", "rl-kb-v5"} <= set(fake.indexes)


def test_without_a_previous_release_an_older_version_stays(fake):
    finished(fake, 1)
    finished(fake, 2)
    fake.pointer = "2"
    done = release.clean_up(fake.aws(), 2, None)
    assert done.deleted == [] and list(done.left) == ["rl-kb-v1"]


def test_an_unfinished_build_stays_even_if_it_is_old(fake):
    finished(fake, 2)
    finished(fake, 3)
    fake.indexes["rl-kb-v1"] = {}
    fake.pointer = "3"
    assert release.clean_up(fake.aws(), 3, 2).left == {"rl-kb-v1": "unfinished build"}


def test_the_cleanup_stops_when_the_pointer_moves(fake, monkeypatch):
    for version in (1, 2, 3, 4):
        finished(fake, version)
    fake.pointer = "4"
    original = fake.delete_index

    def back(**request):
        original(**request)
        fake.pointer = "2"  # the owner goes back while the cleanup runs

    monkeypatch.setattr(fake, "delete_index", back)
    done = release.clean_up(fake.aws(), 4, 3)
    assert done.deleted == ["rl-kb-v1"] and "rl-kb-v2" in fake.indexes
    assert done.problem == "the live pointer is not at v4 any more"


@pytest.mark.parametrize("operation", ["list_indexes", "delete_index", "list_objects_v2"])
def test_a_failed_cleanup_is_a_warning_and_the_next_run_finishes_it(fake, ready, switch, capsys, page, operation):
    fake.indexes[TWIN] = {}
    fake.fail[operation] = [AwsError("AccessDeniedException")]
    assert switch(2) == 0, "the release itself is complete"
    out = capsys.readouterr().out
    assert "::warning title=kb-release::v2 is released, but old indexes are left" in out and ACCOUNT not in out
    assert "The cleanup did not finish: AccessDeniedException" in page.read_text(encoding="utf-8")
    assert fake.pointer == "2" and released(fake, 2) and TWIN in fake.indexes

    before = dict(fake.objects)
    fake.calls.clear()
    assert switch(2) == 0
    assert TWIN not in fake.indexes and "::warning" not in capsys.readouterr().out
    assert fake.objects == before and not fake.count("put_parameter") and not fake.count("invoke")


def test_the_history_tells_the_version_before_after_a_way_back(fake, build, take, switch):
    """v2 and v3 are released, the owner goes back to v2, then comes v4: before v4 there was v2, not v3."""
    corpora = {number: build(number) for number in (1, 2, 3, 4)}
    fake.pointer = "1"
    assert take(corpora[2], 2) == 0 and switch(2) == 0
    assert take(corpora[3], 3) == 0 and switch(3) == 0
    assert "rl-kb-v1" not in fake.indexes and released(fake, 3)["previous_version"] == 2
    fake.pointer = "2"
    assert take(corpora[4], 4) == 0 and switch(4) == 0
    assert released(fake, 4)["previous_version"] == 2
    assert set(fake.indexes) == {"rl-kb-v2", "rl-kb-v3", "rl-kb-v4"}


def test_a_version_that_was_taken_back_is_not_released_again(fake, ready, switch, capsys):
    assert switch(2) == 0
    fake.pointer = "1"
    fake.calls.clear()
    assert switch(2) == 2
    assert "was released before, but live is v1" in capsys.readouterr().err
    assert fake.pointer == "1" and not fake.count("put_parameter") and not fake.count("delete_index")


# --- the role and the command ---------------------------------------------------------------------


def test_the_role_allows_every_call_of_a_release(fake, build, take, switch):
    build(1)
    corpus = build(2)
    fake.pointer = "1"
    fake.indexes["rl-kb-x-old"] = {}
    fake.calls.clear()
    assert take(corpus, 2) == 0 and switch(2) == 0
    role.check(
        fake.calls, "ssm:PutParameter", "lambda:InvokeFunction", "s3vectors:ListIndexes", "s3vectors:QueryVectors",
        "s3vectors:DeleteIndex", "s3:PutObject",
    )  # fmt: skip


def test_the_smoke_test_is_an_input_that_the_function_takes(fake, ready, switch):
    from search import handler

    assert switch(2) == 0
    requests = [request for name, request in fake.calls if name == "invoke"]
    assert {request["FunctionName"] for request in requests} == {"rl-data-fn-kb-search"}
    query, k, doc_type = handler.parse_input(json.loads(requests[0]["Payload"]))
    assert query and k == 1 and doc_type is None


@pytest.mark.parametrize("arguments", [["measure"], ["switch", "--version", "0"], ["delete", "--version", "1"], []])
def test_the_command_takes_nothing_else(fake, arguments):
    with pytest.raises(SystemExit):
        release.main(arguments, fake.aws())
    assert fake.calls == []


def test_the_real_replay_is_asked(fake, build, take, monkeypatch):
    monkeypatch.delitem(sys.modules, "kb.replay")
    corpus = build(1)
    assert take(corpus, 1) == 0
    fake.miss = {("rl-kb-v1", "amber"), (TWIN, "amber")}  # not the order that the vectors give
    assert take(corpus, 1) == 2
    assert [reason for reason in record(fake, 1)["gate"]["reasons"] if reason.startswith("t1, place 1")]
