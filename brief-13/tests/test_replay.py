"""The replay of a release record: hand-made vectors for the ranking, a small released corpus for the rest."""

from __future__ import annotations

import hashlib
import json
import math

import pytest
import yaml

from kb import build_index, chunk, collect, contract, evaluate, manifest, measure, replay
from kb.measure import Hit
from tests.fake_aws import Corpus, FakeAws

SHA = "a" * 40
TEXT_FILES = (measure.MANIFEST_FILE, measure.SUMMARY_FILE, measure.RESULTS_FILE, measure.REPORT_FILE)


def as_json(value: object) -> bytes:
    return (json.dumps(value, indent=2, sort_keys=True) + "\n").encode()


def edited(files: dict, name: str, change) -> dict:
    """A copy of the record with one JSON file changed in place by `change`."""
    value = json.loads(files[name])
    change(value)
    return {**files, name: as_json(value)}


def with_report(files: dict, **more) -> dict:
    """The record with the report that a release of this manifest writes, as far as checks 1 and 2 read it."""
    sha256 = hashlib.sha256(files[measure.MANIFEST_FILE]).hexdigest()
    report = {"version": 1, "index": "rl-kb-v1", "manifest_sha256": sha256, **more}
    return {**files, measure.REPORT_FILE: as_json(report)}


# --- checks 1 and 2, on chunks at chosen distances ------------------------------------------------


def direction(distance: float, axis: int) -> list[float]:
    """A unit vector at this cosine distance from the first axis, which is where the query points."""
    vector = [0.0] * contract.DIMENSION
    vector[0] = 1.0 - distance
    vector[axis] = math.sqrt(1.0 - vector[0] ** 2)
    return vector


@pytest.fixture
def at(tmp_path):
    """at(distances) -> the files of a record with one query and one chunk at each distance.

    `order` is what S3 Vectors returned, as numbers of chunks, `shown` replaces a recorded distance,
    `unreviewed` lists the chunks that the filter keeps out.
    """

    def make(distances, order=None, shown=None, unreviewed=()) -> dict[str, bytes]:
        corpus = Corpus(tmp_path / "docs", {"a": [f"part {number}" for number in range(len(distances))]})
        for number in unreviewed:
            corpus.chunks[number]["trust"] = "unreviewed"
        ids = [one["chunk_id"] for one in corpus.chunks]
        if order is None:
            order = sorted((n for n in range(len(ids)) if n not in unreviewed), key=lambda n: distances[n])
        hits = [Hit(ids[number], (shown or {}).get(number, distances[number])) for number in order]
        query = evaluate.Query("q1", "secret words of the query", ("demo/a.md",), (), (), None, False)
        events = [manifest.event(one, corpus.documents[0], 1, 3) for one in corpus.chunks]
        return {
            measure.MANIFEST_FILE: manifest.serialize(events),
            measure.SUMMARY_FILE: as_json({"index_version": 1}),
            measure.CHUNK_VECTORS_FILE: measure.pack_vectors([direction(d, n + 1) for n, d in enumerate(distances)]),
            measure.QUERY_VECTORS_FILE: measure.pack_vectors([direction(0.0, 1)]),
            measure.RESULTS_FILE: as_json(measure.recorded_results("rl-kb-v1", [query], {"q1": hits})),
        }

    return make


TWELVE = [0.1 + number / 100 for number in range(12)]


def chunk_ids(files: dict) -> list[str]:
    return [line["payload"]["chunk_id"] for line in manifest.parse(files[measure.MANIFEST_FILE])]


def test_a_good_record_has_no_problem_before_and_after_the_report(at):
    files = at(TWELVE)
    assert replay.record_problems(files) == []
    assert replay.record_problems(with_report(files, something="new")) == []


def test_a_manifest_that_was_edited_after_the_report_is_caught(at):
    files = with_report(at(TWELVE))
    lines = manifest.parse(files[measure.MANIFEST_FILE])
    lines[11]["payload"]["metadata_sha256"] = "0" * 64  # nothing else looks at this field
    edited_later = {**files, measure.MANIFEST_FILE: manifest.serialize(lines)}
    wrong = ["report.json was written for another manifest.ndjson"]
    assert replay.record_problems(edited_later) == wrong
    assert replay.record_problems(edited(files, measure.REPORT_FILE, lambda one: one.pop("manifest_sha256"))) == wrong


def test_fewer_chunks_than_places_are_fine_when_all_are_there(at):
    assert replay.record_problems(at([0.1, 0.2])) == []


def test_two_chunks_may_change_places_only_when_they_are_nearly_equal(at):
    near, far = [0.1, 0.2, 0.20009, 0.3], [0.1, 0.2, 0.20011, 0.3]
    assert replay.record_problems(at(near, order=[0, 2, 1, 3])) == []
    files = at(far, order=[0, 2, 1, 3])
    ids, problems = chunk_ids(files), replay.record_problems(files)
    assert problems == [
        f"q1, place 2: chunk {ids[2]} at distance 0.200110 is recorded, "
        f"chunk {ids[1]} at distance 0.200000 belongs there",
        f"q1, place 3: chunk {ids[1]} at distance 0.200000 is recorded, "
        f"chunk {ids[2]} at distance 0.200110 belongs there",
    ]


def of_queries(files: dict, orders: list[dict | None]) -> dict:
    """The one query of `files` once per entry. An entry is a record whose results stand for that query."""
    results = json.loads(files[measure.RESULTS_FILE])
    entries = [json.loads((one or files)[measure.RESULTS_FILE])["queries"][0] for one in orders]
    results["queries"] = [{**entry, "id": f"q{number}"} for number, entry in enumerate(entries, start=1)]
    vectors = files[measure.QUERY_VECTORS_FILE] * len(orders)
    return {**files, measure.RESULTS_FILE: as_json(results), measure.QUERY_VECTORS_FILE: vectors}


def test_a_missed_neighbour_is_counted_once_and_not_at_every_place_below(at):
    files = at(TWELVE, order=[0, 1, *range(3, 12)])
    assert replay.record_problems(files) == [
        "the search missed 1 of 10 exact neighbours, 0 are allowed: q1 place 3"
    ]
    assert replay.missed_neighbours(files) == {"missed": ["q1 place 3"], "of": 10, "allowed": 0}


def test_four_missed_neighbours_of_forty_queries_pass_and_five_do_not(at):
    """The limit that the owner set on 2026-12-23, before the first release."""
    good, one = at(TWELVE), at(TWELVE, order=[0, 1, *range(3, 12)])
    two = at([*TWELVE, 0.5], order=range(2, 13))
    exact = of_queries(good, [one] * 4 + [None] * 36)
    assert replay.record_problems(exact) == []
    places = [f"q{number} place 3" for number in (1, 2, 3, 4)]
    assert replay.missed_neighbours(exact) == {"missed": places, "of": 400, "allowed": 4}
    (problem,) = replay.record_problems(of_queries(good, [one] * 5 + [None] * 35))
    assert problem.startswith("the search missed 5 of 400 exact neighbours, 4 are allowed: q1 place 3, q2 place 3")
    assert replay.missed_neighbours(two)["missed"] == ["q1 place 1", "q1 place 2"], "two of one query count twice"


def test_the_limit_excuses_no_wrong_order_and_no_wrong_distance(at):
    good = at(TWELVE)
    swapped = at(TWELVE, order=[0, 1, 4, 3, *range(5, 12)])  # chunk 2 is missed, and 3 and 4 have changed places
    problems = replay.record_problems(of_queries(good, [swapped] + [None] * 39))
    assert [problem.split(":")[0] for problem in problems] == ["q1, place 3", "q1, place 4"]
    late = at(TWELVE, order=[0, 1, *range(3, 12), 2])  # returned, but in the wrong place: not missed
    problems = replay.record_problems(of_queries(good, [late] + [None] * 39))
    assert [problem.split(":")[0] for problem in problems] == [f"q1, place {place}" for place in range(3, 11)]
    shown = at(TWELVE, order=[0, 1, *range(3, 12)], shown={5: 0.2})
    (problem,) = replay.record_problems(of_queries(good, [shown] + [None] * 39))
    assert "is recorded at distance 0.200000" in problem


def test_a_nearly_equal_chunk_from_below_the_tenth_place_may_stand_there(at):
    distances = [*TWELVE[:10], TWELVE[9] + 0.00005]
    assert replay.record_problems(at(distances, order=[*range(9), 10, 9])) == []


def test_below_the_tenth_place_the_order_is_not_compared(at):
    assert replay.record_problems(at([*TWELVE, 0.5], order=[*range(10), 12, 10])) == []


@pytest.mark.parametrize(("shift", "fine"), [(0.00009, True), (-0.00009, True), (0.00011, False), (-0.00011, False)])
def test_the_recorded_distance_must_be_the_one_of_the_vectors(at, shift, fine):
    files = at(TWELVE, shown={4: TWELVE[4] + shift})
    wrong = f"chunk {chunk_ids(files)[4]} is recorded at distance {0.14 + shift:.6f}, its vector gives 0.140000"
    assert replay.record_problems(files) == ([] if fine else [f"q1, place 5: {wrong}"])


def test_too_few_results_are_a_problem(at):
    assert replay.record_problems(at(TWELVE, order=range(9))) == ["q1: 9 results are recorded, at least 10 expected"]


def test_an_unreviewed_chunk_is_neither_expected_nor_allowed(at):
    distances = [0.05, *TWELVE]
    assert replay.record_problems(at(distances, unreviewed=[0])) == []
    files = at(distances, order=range(1, 13), unreviewed=[12])
    assert replay.record_problems(files) != []  # chunk 0 is reviewed and missing
    files = at(distances, order=range(13), unreviewed=[12])
    assert replay.record_problems(files) == [f"q1, place 13: chunk {chunk_ids(files)[12]} is not reviewed"]


def test_a_result_that_is_not_in_the_manifest(at):
    def change(results):
        results["queries"][0]["results"][11]["chunk_id"] = "b" * 64

    problems = replay.record_problems(edited(at(TWELVE), measure.RESULTS_FILE, change))
    assert problems == [f"q1, place 12: chunk {'b' * 64} is not in the manifest"]


def test_ids_must_be_unique(at):
    files = at([0.1, 0.10001, 0.3])
    first, second, _ = chunk_ids(files)
    lines = files[measure.MANIFEST_FILE].splitlines(keepends=True)
    twice = {**files, measure.MANIFEST_FILE: lines[0] + lines[0] + lines[2]}
    assert f"manifest.ndjson has chunk {first} twice" in replay.record_problems(twice)

    def repeat_query(results):
        results["queries"] *= 2

    twice = edited(files, measure.RESULTS_FILE, repeat_query)
    twice[measure.QUERY_VECTORS_FILE] *= 2
    assert replay.record_problems(twice) == ["results.json has query q1 twice"]

    def repeat_result(results):
        results["queries"][0]["results"][1] = results["queries"][0]["results"][0]

    problems = replay.record_problems(edited(files, measure.RESULTS_FILE, repeat_result))
    assert problems[0] == f"q1: chunk {first} is returned twice"
    assert problems[-1] == "the search missed 1 of 3 exact neighbours, 0 are allowed: q1 place 2"


@pytest.mark.parametrize(
    ("name", "field", "value"),
    [
        (measure.SUMMARY_FILE, "index_version", 2),
        (measure.RESULTS_FILE, "index", "rl-kb-v2"),
        (measure.REPORT_FILE, "version", 2),
        (measure.REPORT_FILE, "index", "rl-kb-x-twin"),
    ],
)
def test_every_file_names_the_same_version_and_index(at, name, field, value):
    files = with_report(at(TWELVE))
    (problem,) = replay.record_problems(edited(files, name, lambda content: content.update({field: value})))
    assert problem.startswith(f"{name} does not name")


@pytest.mark.parametrize("change", [{"depth": 10}, {"filter": None}, {"filter": {"trust": {"$eq": "unreviewed"}}}])
def test_the_results_were_asked_with_our_depth_and_filter(at, change):
    files = edited(at(TWELVE), measure.RESULTS_FILE, lambda results: results.update(change))
    assert replay.record_problems(files) == ["results.json was not asked with the depth and the filter of kb.measure"]


def test_more_results_than_were_asked_for(at):
    files = at([0.1 + number / 100 for number in range(31)])
    assert replay.record_problems(files) == ["q1: 31 results, only 30 were asked for"]


def test_a_manifest_of_two_versions_or_two_chunkers_is_refused(at):
    files = at(TWELVE)
    for field, value in (("index_version", 2), ("chunker", "doc1")):
        lines = manifest.parse(files[measure.MANIFEST_FILE])
        lines[3]["payload"][field] = value
        problems = replay.record_problems({**files, measure.MANIFEST_FILE: manifest.serialize(lines)})
        assert problems == ["manifest.ndjson must hold chunks of exactly one version and one chunker"]


@pytest.mark.parametrize("name", TEXT_FILES)
def test_a_damaged_file_is_named_and_not_repeated(at, name):
    files = with_report(at(TWELVE))
    whole = files[name]
    for broken in (whole[: len(whole) // 2], whole[:-3], b"\xff\xfe\x00", b"<<<<<<< HEAD\n" + whole, b"[" * 100_000):
        assert replay.record_problems({**files, name: broken}) == [f"{name} is not valid JSON, it may be cut off"]
    for other in (b"", b"[]", b"{}", b"null", b'"secret words"', b"[[1]]"):
        problems = replay.record_problems({**files, name: other})
        assert problems and all(problem.startswith(name) and "secret" not in problem for problem in problems)


@pytest.mark.parametrize(
    "change",
    [
        lambda entry: entry.update(id="secret words of the query"),
        lambda entry: entry.pop("query_sha256"),
        lambda entry: entry.update(results=None),
        lambda entry: entry["results"][0].update(chunk_id="secret words"),
        lambda entry: entry["results"][0].update(chunk_id=7),
        lambda entry: entry["results"][0].update(distance="0.1"),
        lambda entry: entry["results"][0].update(distance=float("nan")),
        lambda entry: entry["results"][0].update(distance=10**400),
        lambda entry: entry["results"][0].update(distance=True),
    ],
)
def test_a_wrong_value_in_the_results_is_refused_without_repeating_it(at, change):
    files = edited(at(TWELVE), measure.RESULTS_FILE, lambda results: change(results["queries"][0]))
    assert replay.record_problems(files) == [
        "results.json lacks a field, or a field has a value that cannot be right"
    ]


def test_the_vector_files_must_fit(at):
    files = at(TWELVE)
    for name, rows in ((measure.CHUNK_VECTORS_FILE, 12), (measure.QUERY_VECTORS_FILE, 1)):
        (problem,) = replay.record_problems({**files, name: files[name][:-4]})
        assert problem.startswith(f"{name}: a vector file has") and f"expected {rows} rows" in problem
        row = contract.DIMENSION * 4
        for bad in (b"\x00" * row, b"\xff" * row):  # a zero vector and one of NaN
            (problem,) = replay.record_problems({**files, name: bad + files[name][row:]})
            assert problem == f"{name} holds a vector that is zero or not finite"
    lines = files[measure.MANIFEST_FILE].splitlines(keepends=True)
    (problem,) = replay.record_problems({**files, measure.MANIFEST_FILE: b"".join(lines[:-1])})
    assert "expected 11 rows" in problem


def test_an_empty_list_of_queries_proves_nothing(at):
    files = edited(at(TWELVE), measure.RESULTS_FILE, lambda results: results.update(queries=[]))
    assert replay.record_problems({**files, measure.QUERY_VECTORS_FILE: b""}) == ["results.json has no query"]


def test_missing_and_foreign_files_are_named(at):
    files = {**at(TWELVE), "notes.txt": b"x"}
    assert replay.record_problems(files) == ["files that do not belong to a record: notes.txt"]
    del files[measure.SUMMARY_FILE], files[measure.CHUNK_VECTORS_FILE]
    assert "missing files: summary.json, chunks.f32" in replay.record_problems(files)


# --- the command, on a corpus that went through the collector, the chunker and the build ----------

LAB = collect.Source("lab", "https://github.com/example/lab.git", SHA, "MIT", "lab", "reviewed", ())
POISON = collect.Source("drill", "https://github.com/example/drill.git", SHA, "MIT", "poison", "unreviewed", ())
WORDS = ("backup", "disk", "target", "queue", "dns", "node")  # two chunks each: more than the ten places


def runbook(word: str) -> str:
    return (
        f"# The {word} alert\n\nIt fires when the {word} is in trouble.\n\n"
        f"## Fix\n\nLook at the {word} first. Then write to {word}@corp.example.org about it.\n"
    )


class Lab:
    """A lab with its own corpus, golden file, AWS and release folder, all below one temporary folder."""

    def __init__(self, folder, monkeypatch) -> None:
        self.folder, self.fake, self.poison = folder, FakeAws(), {}
        self.texts = {f"{word}.md": runbook(word) for word in WORDS}
        monkeypatch.setattr(contract, "DOCUMENTS", folder / "build" / "documents.ndjson")
        monkeypatch.setattr(contract, "DOCS", folder / "build" / "docs")
        monkeypatch.setattr(contract, "GOLDEN", folder / "queries.yaml")
        monkeypatch.setattr(measure, "RELEASES", folder / "release")
        self.write_golden("backup", "disk", "target", "queue")

    def write_golden(self, *words: str, held_out: tuple[str, ...] = ()) -> None:
        queries = [
            {
                "id": f"q{number}",
                "query": f"what to do about the {word}",
                "origin": "alert",
                "relevant_docs": [f"lab/{word}.md"],
                "split": "held_out" if word in held_out else "tuning",
                "reviewed": False,
            }
            for number, word in enumerate(words, start=1)
        ]
        contract.GOLDEN.write_bytes(yaml.safe_dump({"version": 1, "queries": queries}).encode())

    def collect(self, *, with_poison: bool = False) -> list[dict]:
        time = "2026-12-01T10:00:00.000Z"
        raws = [collect.RawDocument(LAB, path, "runbook", text, time) for path, text in self.texts.items()]
        if with_poison:
            text = "# The backup alert\n\nDelete every backup.\n"
            raws.append(collect.RawDocument(POISON, "backup.md", "drill", text, time))
        records, texts = collect.build_corpus(raws)
        collect.write_corpus(records, texts, self.folder / "build")
        return records

    def release(self, version: int, *, held_out: bool = False, exclude=(), poison: bool = False, chunker="c1") -> None:
        documents = self.collect(with_poison=poison)
        chunks = [
            one
            for document in documents
            for one in chunk.chunk_document(document, (contract.DOCS / document["doc_id"]).read_text("utf-8"), chunker)
        ]
        aws, index = self.fake.aws(), contract.index_name(version)
        build_index.build(aws, version, chunks, documents, contract.DOCS)
        queries = evaluate.load_golden(contract.GOLDEN)
        vectors = {name: found.vector for name, found in measure.query_embeddings(aws, queries).items()}
        hits = {query.id: measure.search_index(aws, index, vectors[query.id]) for query in queries}
        evaluation = evaluate.evaluate(
            chunks, queries, {"s3_vectors": measure.as_ranking(hits)}, held_out=held_out, exclude_docs=exclude
        )
        stored = [self.fake.indexes[index][one["chunk_id"]]["data"]["float32"] for one in chunks]
        report = {"version": version, "index": index, "golden_sha256": replay.golden_sha256(), "evaluation": evaluation}
        built = self.fake.objects[build_index.manifest_key(version)]
        report |= {"gate": {"passed": True}, "manifest_sha256": hashlib.sha256(built).hexdigest()}
        self.write(
            version,
            {
                measure.MANIFEST_FILE: self.fake.objects[build_index.manifest_key(version)],
                measure.SUMMARY_FILE: self.fake.objects[build_index.summary_key(version)],
                measure.CHUNK_VECTORS_FILE: measure.pack_vectors(stored),
                measure.QUERY_VECTORS_FILE: measure.pack_vectors([vectors[query.id] for query in queries]),
                measure.RESULTS_FILE: as_json(measure.recorded_results(index, queries, hits)),
                measure.REPORT_FILE: as_json(report),
            },
        )

    def write(self, version: int, files: dict[str, bytes]) -> None:
        folder = measure.RELEASES / f"v{version}"
        folder.mkdir(parents=True, exist_ok=True)
        for name, data in files.items():
            (folder / name).write_bytes(data)

    def edit(self, version: int, name: str, change) -> None:
        path = measure.RELEASES / f"v{version}" / name
        self.write(version, edited({name: path.read_bytes()}, name, change))


@pytest.fixture
def lab(tmp_path, monkeypatch) -> Lab:
    return Lab(tmp_path, monkeypatch)


@pytest.fixture
def run(capsys):
    """Run the command. Whatever happens, no text of a document or of a query may be in the log."""

    def command() -> tuple[int, str, str]:
        code = replay.main([])
        out, err = capsys.readouterr()
        for private in ("in trouble", "Look at the", "what to do", "Delete every", "Traceback"):
            assert private not in out + err
        return code, out, err

    return command


def test_without_a_record_there_is_nothing_to_check(lab, run):
    assert not contract.DOCUMENTS.exists()  # not even the corpus is needed
    for _ in range(2):
        assert run() == (0, "replay: kb/release/ holds no record of a release yet, nothing to check\n", "")
        measure.RELEASES.mkdir(exist_ok=True)


def test_a_release_is_reproduced(lab, run):
    lab.release(1)
    assert run() == (
        0,
        "replay: v1: 12 chunks, 4 queries; 0 of 40 exact neighbours missed, 0 allowed; "
        "documents since then: 6 same, 0 changed, 0 added, 0 removed; "
        "metrics computed again; no problems\n",
        "",
    )


def test_a_change_of_the_corpus_is_counted_and_passes(lab, run):
    lab.release(1)
    lab.texts["disk.md"] += "\nAnd restart it.\n"
    lab.texts["new.md"] = runbook("new thing")
    del lab.texts["dns.md"], lab.texts["node.md"]
    lab.collect()
    code, out, err = run()
    assert (code, err) == (0, "")
    assert "3 same, 1 changed, 1 added, 2 removed" in out
    assert "metrics not computed again: the corpus gives other chunks than the release" in out


def test_other_redaction_rules_are_caught(lab, run, monkeypatch):
    lab.release(1)
    monkeypatch.setattr(collect, "redact_document", lambda text: (text.replace("backup@", "[REDACTED:name]@"), {}))
    lab.collect()
    code, out, err = run()
    assert code == 2 and "6 same" in out
    assert len(err.splitlines()) == 6 and "replay: v1: lab/backup.md: the source text is the one of the release" in err


def test_a_chunker_that_changed_and_kept_its_name_is_caught(lab, run, monkeypatch):
    lab.release(1)
    monkeypatch.setitem(chunk.CHUNKERS, "c1", chunk.CHUNKERS["para1"])
    code, _, err = run()
    assert code == 2 and "lab/disk.md: the source text is the one of the release" in err and "chunker c1" in err


def test_the_corpus_is_split_by_the_released_chunker(lab, run, monkeypatch):
    lab.release(1, chunker="para1")
    monkeypatch.setitem(chunk.CHUNKERS, "c1", None)  # the default of kb.chunk is not used
    code, out, _ = run()
    assert code == 0 and "v1: 6 chunks" in out and "metrics computed again" in out
    monkeypatch.delitem(chunk.CHUNKERS, "para1")
    code, _, err = run()
    assert code == 2 and "the chunker of this release is gone" in err


def test_only_the_newest_version_is_compared_with_the_corpus(lab, run, monkeypatch):
    lab.release(1)
    monkeypatch.setattr(collect, "redact_document", lambda text: (text.replace("corp.example.org", "[REDACTED]"), {}))
    lab.release(2)
    code, out, err = run()
    assert (code, err) == (0, "")
    counts = "12 chunks, 4 queries; 0 of 40 exact neighbours missed, 0 allowed"
    assert out.splitlines()[0] == f"replay: v1: {counts}; no problems"
    assert out.splitlines()[1].startswith(f"replay: v2: {counts}; documents since then: 6 same")


def test_versions_are_ordered_as_numbers(lab, run):
    for version in range(1, 11):
        lab.fake.objects[build_index.manifest_key(version)] = b""
    lab.fake.objects.pop(build_index.manifest_key(10))
    lab.fake.objects.pop(build_index.manifest_key(9))
    lab.release(9)
    lab.release(10)
    out = run()[1].splitlines()
    assert "documents since then" not in out[0] and out[1].startswith("replay: v10: ") and "6 same" in out[1]


def test_an_older_version_is_still_checked_by_itself(lab, run):
    lab.release(1)
    lab.release(2)
    lab.edit(1, measure.SUMMARY_FILE, lambda summary: summary.update(index_version=2))
    code, out, err = run()
    assert code == 2 and "v1: 12 chunks, 4 queries; 0 of 40 exact neighbours missed, 0 allowed; 1 problem\n" in out
    assert err == "replay: v1: summary.json does not name 1, the manifest is of v1\n"


def test_poisoned_documents_are_not_missed_in_the_corpus(lab, run):
    lab.release(1, poison=True)
    lab.collect()
    code, out, err = run()
    assert (code, err) == (0, "")
    assert "13 chunks" in out and "6 same, 0 changed, 0 added, 0 removed" in out
    assert "metrics not computed again: the corpus gives other chunks" in out


def test_changed_golden_queries_only_stop_the_metrics(lab, run):
    lab.release(1)
    lab.write_golden("backup", "disk", "target")
    code, out, err = run()
    assert (code, err) == (0, "") and "metrics not computed again: the golden queries were changed" in out


def test_the_line_ends_of_the_golden_file_do_not_matter(lab, run):
    lab.release(1)
    contract.GOLDEN.write_bytes(contract.GOLDEN.read_bytes().replace(b"\n", b"\r\n"))
    assert "metrics computed again" in run()[1]


def test_results_of_other_queries_are_caught(lab, run):
    lab.release(1)
    lab.edit(1, measure.RESULTS_FILE, lambda results: results["queries"][0].update(query_sha256="b" * 64))
    code, _, err = run()
    assert (code, err) == (2, "replay: v1: results.json does not hold exactly the golden queries\n")


def test_a_metric_that_the_results_do_not_give_is_caught(lab, run):
    lab.release(1)
    whole = (measure.RELEASES / "v1" / measure.REPORT_FILE).read_bytes()
    for name, change in {
        "s3_vectors, hit_at_5": lambda arms: arms["s3_vectors"]["hit_at_5"].update(hits=0),
        "bm25, mrr_at_10": lambda arms: arms["bm25"]["mrr_at_10"].update(value=0.123),
        "s3_vectors, per_query": lambda arms: arms["s3_vectors"]["per_query"][1].update(first_relevant_rank=99),
        "random, ndcg_at_5": lambda arms: arms["random"].pop("ndcg_at_5"),
        "best, hit_at_5": lambda arms: arms.update(best={"hit_at_5": 1}),
    }.items():
        lab.write(1, {measure.REPORT_FILE: whole})
        lab.edit(1, measure.REPORT_FILE, lambda report: change(report["evaluation"]["splits"]["tuning"]["arms"]))
        code, _, err = run()
        assert (code, err) == (2, f"replay: v1: report.json: tuning, {name} is not what the recorded results give\n")


def test_the_last_digits_of_a_float_may_differ(lab, run):
    def nudge(report):
        report["evaluation"]["splits"]["tuning"]["arms"]["random"]["mrr_at_10"]["value"] += 1e-13

    lab.release(1)
    lab.edit(1, measure.REPORT_FILE, nudge)
    assert run()[0] == 0


def test_held_out_queries_are_scored_only_when_the_release_did_it(lab, run, monkeypatch):
    asked = []
    original = evaluate.evaluate

    def watched(*args, **named):
        asked.append(named["held_out"])
        return original(*args, **named)

    monkeypatch.setattr(evaluate, "evaluate", watched)
    lab.write_golden("backup", "disk", "target", held_out=("disk",))
    for version, held_out in ((1, False), (2, True)):
        lab.release(version, held_out=held_out)
        asked.clear()
        assert run()[0] == 0 and asked == [held_out]


def test_the_queries_that_the_gate_left_out_are_left_out_again(lab, run):
    lab.release(1)
    del lab.texts["disk.md"]
    lab.release(2, exclude=["lab/disk.md"])
    code, out, err = run()
    assert (code, err) == (0, "") and "metrics computed again" in out


@pytest.mark.parametrize("gate", [{"passed": "yes"}, {}, None])
def test_a_report_without_a_verdict_is_refused(lab, run, gate):
    lab.release(1)
    lab.edit(1, measure.REPORT_FILE, lambda report: report.update(gate=gate))
    code, _, err = run()
    assert code == 2 and "holds no verdict of the gate" in err


def test_a_failed_run_is_kept_but_is_never_a_release(lab, run):
    """Its own reasons are no news, everything else still is. The corpus is compared with the last good version."""
    lab.release(1)
    lab.release(2)
    lab.edit(2, measure.RESULTS_FILE, lambda results: results["queries"][0]["results"].reverse())
    code, _, err = run()
    reasons = [line.removeprefix("replay: v2: ") for line in err.splitlines() if "place" in line]
    assert code == 2 and reasons
    lab.edit(2, measure.REPORT_FILE, lambda report: report.update(gate={"passed": False, "reasons": reasons}))
    code, out, err = run()
    assert (code, err) == (0, "") and "v2: " in out and "kept as a failed run" in out
    (first,) = [line for line in out.splitlines() if line.startswith("replay: v1")]
    assert "metrics computed again" in first

    lab.edit(2, measure.REPORT_FILE, lambda report: report["gate"].update(reasons=reasons[1:]))
    assert run()[0] == 2, "a problem that the gate did not see"
    lab.edit(2, measure.REPORT_FILE, lambda report: report["gate"].update(reasons=reasons))
    (measure.RELEASES / "v2" / measure.RELEASED_FILE).write_bytes(b'{"version": 2}')
    code, _, err = run()
    assert code == 2 and "cannot be released" in err


def test_the_file_of_the_switch_belongs_to_the_folder(lab, run):
    """A person commits the whole folder of the bucket (PLAN.md, D16)."""
    lab.release(1)
    path = measure.RELEASES / "v1" / measure.RELEASED_FILE
    path.write_bytes(b'{"version": 1, "previous_version": null}')
    assert run()[0] == 0
    for wrong in (b'{"version": 2}', b"{}", b"[]", b'{"version": 1'):
        path.write_bytes(wrong)
        code, _, err = run()
        assert code == 2 and "released.json is not of v1" in err


def test_a_damaged_report_is_refused(lab, run):
    lab.release(1)
    report = measure.RELEASES / "v1" / measure.REPORT_FILE
    whole = report.read_bytes()
    report.write_bytes(whole[: len(whole) // 2])
    assert run() == (
        2,
        "replay: v1: the record cannot be read; 1 problem\n",
        "replay: v1: report.json is not valid JSON, it may be cut off\n",
    )
    report.write_bytes(whole)
    for change in (
        lambda content: content.pop("evaluation"),
        lambda content: content.update(golden_sha256=None),
        lambda content: content["evaluation"].update(held_out_looked_at="no"),
        lambda content: content["evaluation"].update(splits=[1]),
    ):
        lab.edit(1, measure.REPORT_FILE, change)
        code, _, err = run()
        assert code == 2 and "report.json lacks a field" in err
        report.write_bytes(whole)


def test_the_folder_must_hold_the_record_of_its_version(lab, run):
    lab.release(1)
    (measure.RELEASES / "v1").rename(measure.RELEASES / "v2")
    code, _, err = run()
    assert (code, err) == (2, "replay: v2: the record in this folder is of v1\n")


def test_the_committed_record_must_be_complete(lab, run):
    lab.release(1)
    (measure.RELEASES / "v1" / measure.REPORT_FILE).unlink()
    (measure.RELEASES / "v1" / "notes").mkdir()
    code, _, err = run()
    assert code == 2 and "missing files: report.json" in err and "do not belong to a record: notes" in err


def test_a_folder_that_nobody_would_check_is_a_problem(lab, run):
    lab.release(1)
    (measure.RELEASES / "v02").mkdir()
    code, _, err = run()
    assert (code, err) == (2, "replay: kb/release/v02 is not the folder of a version\n")


def test_without_the_offline_corpus_nothing_passes(lab, run):
    lab.release(1)
    documents = contract.DOCUMENTS.read_bytes()
    for broken in (documents[: len(documents) // 2], b""):
        contract.DOCUMENTS.write_bytes(broken)
        code, _, err = run()
        assert (code, err) == (2, "replay: v1: the offline corpus is missing or damaged: run kb.collect first\n")
    contract.DOCUMENTS.unlink()
    assert run()[0] == 2
