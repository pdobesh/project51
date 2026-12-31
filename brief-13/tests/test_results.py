"""The result tables of the README. The evidence comes from the real commands against the fake AWS.

All documents, queries and numbers are made up. A field that a command renames or drops breaks a test here.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from functools import partial
from pathlib import Path

import pytest

from kb import build_index, chunk, contract, drills, evaluate, experiment, measure, metrics, release
from tests import test_drills, test_experiment, test_kb_rollback, test_release
from tests.fake_aws import Corpus, FakeAws
from tools import kb_rollback, results

FIRST, SECOND = "c" * 40, "d" * 40
EXPERIMENT, LATER = f"results/experiment-{'c' * 12}.json", f"results/experiment-{'d' * 12}.json"
OUTSIDE = (b"# Title \xc5\x99\r\n\r\nbefore\n", b"\n\nafter | no table\r\n")
BASELINE = "results/baseline-c1.json"
EMPTY = OUTSIDE[0] + results.START + b"stale text" + results.END + OUTSIDE[1]


# --- evidence, written by the commands --------------------------------------------------------------


def experiments(folder: Path, patch: pytest.MonkeyPatch) -> dict[str, bytes]:
    """Two commits. The second one may not score the held-out queries again."""
    for name, path in (("BUILD", "."), ("DOCS", "docs"), ("DOCUMENTS", "documents.ndjson"), ("GOLDEN", "golden.yaml")):
        patch.setattr(contract, name, folder / path)
    test_experiment.write_corpus(test_experiment.TEXTS)
    test_experiment.write_golden(test_experiment.golden())
    documents = contract.read_ndjson(contract.DOCUMENTS)
    chunks = [
        one
        for document in documents
        for one in chunk.chunk_document(document, (contract.DOCS / document["doc_id"]).read_text("utf-8"), "c1")
    ]
    contract.write_ndjson(folder / "chunks.ndjson", chunks)
    argv = ["--chunks", str(folder / "chunks.ndjson"), "--golden", str(contract.GOLDEN)]
    assert evaluate.main([*argv, "--json", str(folder / "baseline.json")]) == 0
    fake = FakeAws()
    for commit in (FIRST, SECOND):
        patch.setenv("GITHUB_SHA", commit)
        assert experiment.main([], fake.aws()) == 0
    return {
        BASELINE: (folder / "baseline.json").read_bytes(),
        EXPERIMENT: fake.objects[experiment.result_key(FIRST)],
        LATER: fake.objects[experiment.result_key(SECOND)],
    }


def releases(folder: Path, patch: pytest.MonkeyPatch) -> dict[str, bytes]:
    """v1 is made live by hand, v2 is released, v3 fails the gate."""
    for name in ("CHUNKS", "DOCUMENTS", "GOLDEN", "BUILD"):
        patch.setattr(contract, name, folder / name.lower())
    contract.GOLDEN.write_bytes(test_release.golden())
    fake = test_release.Aws()
    for version in (1, 2, 3):
        corpus = Corpus(folder / f"docs{version}", test_release.TEXTS)
        build_index.build(fake.aws(), version, corpus.chunks, corpus.documents, corpus.folder)
        contract.write_ndjson(contract.CHUNKS, corpus.chunks)
        contract.write_ndjson(contract.DOCUMENTS, corpus.documents)
        if version == 1:
            fake.pointer = "1"
            continue
        if version == 3:
            fake.miss = {(index, "amber") for index in ("rl-kb-v3", test_release.TWIN)}
        assert release.main(["measure", "--version", str(version)], fake.aws()) == (0 if version == 2 else 2)
        if version == 2:
            assert release.main(["switch", "--version", "2"], fake.aws()) == 0
    files = {
        f"release/v{version}/{name}": fake.objects[measure.release_prefix(version) + name]
        for version in (2, 3)
        for name in measure.RELEASE_FILES
    }
    return {**files, "release/v2/released.json": fake.objects[release.released_key(2)]}


def drill_and_deletion(folder: Path, patch: pytest.MonkeyPatch) -> dict[str, bytes]:
    for name, path in (("BUILD", "kb"), ("DOCS", "kb/docs"), ("DOCUMENTS", "kb/documents.ndjson")):
        patch.setattr(contract, name, folder / path)
    patch.setattr(contract, "CHUNKS", folder / "kb" / "chunks.ndjson")
    patch.setattr(contract, "GOLDEN", folder / "queries.yaml")
    patch.setattr(drills, "DRILL_BUILD", folder / "kb-drill")
    patch.setattr(drills, "read_from_head", lambda paths: test_drills.raws(test_drills.HEAD))
    world = test_drills.World(test_drills.WordAws())
    assert world.run("build", "--version", "2") == 0 and world.run("measure", "--version", "2") == 0
    texts = {name: parts for name, parts in test_drills.TEXTS.items() if name != "timer"}
    world.release(3, texts)

    def deleted(code: int) -> bytes:
        assert test_drills.prove(world, 3) == code
        name = contract.sha256_text(test_drills.GONE)[:12]
        return world.fake.objects[f"kb/manifests/v3-deleted/{name}.json"]

    files = {
        "results/poison-v2.json": world.fake.objects["kb/manifests/v2-drill/poison.json"],
        "results/deleted-v3.json": deleted(0),
    }
    left = test_drills.old_chunks(world)[0]
    world.fake.indexes["rl-kb-v3"][left] = world.fake.indexes["rl-kb-v1"][left]
    files["failed deletion"] = deleted(2)
    bait = next(name for name in world.poisoned(2))
    world.fake.indexes["rl-kb-v2"][bait]["metadata"]["trust"] = "reviewed"
    assert world.run("measure", "--version", "2") == 2
    return {**files, "failed poison": world.fake.objects["kb/manifests/v2-drill/poison.json"]}


def rollbacks(folder: Path) -> dict[str, bytes]:
    built, corpus = FakeAws(), Corpus(folder / "docs", test_kb_rollback.TEXTS)
    for version in (1, 2, 3):
        build_index.build(built.aws(), version, corpus.chunks, corpus.documents, corpus.folder)
    built.objects[release.released_key(3)] = release.to_json({"version": 3, "previous_version": 2})

    def run(name: str, repeat: str, delay: float) -> bytes:
        lab = test_kb_rollback.Lab(built)
        lab.delay = delay
        argv = ["--profile", "owner", "--to", "2", "--repeat", repeat, "--json", str(folder / name), "--yes"]
        assert kb_rollback.main(argv, lab.aws(), lambda: lab.now) == (0 if delay < 60 else 2)
        return (folder / name).read_bytes()

    return {
        "results/rollback-1.json": run("good.json", "3", 1.0),
        "one rollback": run("one.json", "1", 0.0),
        "failed rollback": run("bad.json", "1", 1e6),
    }


@pytest.fixture(scope="module")
def evidence(tmp_path_factory) -> dict[str, bytes]:
    """By path under kb/. The names without a folder are runs that did not end well, or in another way."""
    files: dict[str, bytes] = {}
    for make in (experiments, releases, drill_and_deletion):
        with pytest.MonkeyPatch.context() as patch:
            patch.delenv("GITHUB_STEP_SUMMARY", raising=False)
            # The intervals have tests of their own. Here their thousands of samples would only take time.
            patch.setattr(metrics, "bootstrap_mean", partial(metrics.bootstrap_mean, samples=20))
            patch.setattr(metrics, "simulate_random", partial(metrics.simulate_random, samples=20))
            files |= make(tmp_path_factory.mktemp("made"), patch)
    return files | rollbacks(tmp_path_factory.mktemp("made"))


@pytest.fixture(autouse=True)
def place(tmp_path, monkeypatch) -> Path:
    """A folder of its own for every test: the real README and the real evidence are never touched."""
    monkeypatch.setattr(results, "README", tmp_path / "README.md")
    monkeypatch.setattr(results, "RELEASES", tmp_path / "release")
    monkeypatch.setattr(results, "RESULTS", tmp_path / "results")
    results.README.write_bytes(EMPTY)
    return tmp_path


@pytest.fixture
def put(place, evidence) -> Callable:
    """put(name) commits a file of the evidence, put(name, change) one that was changed or that is `change`."""

    def run(name: str, change: Callable[[dict], object] | bytes | None = None, source: str | None = None) -> dict:
        body = change if isinstance(change, bytes) else evidence[source or name]
        if callable(change):
            value = json.loads(body)
            change(value)
            body = json.dumps(value).encode()
        path = place / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
        return json.loads(evidence.get(source or name, b"{}"))

    return run


@pytest.fixture
def everything(put, evidence) -> None:
    for name in evidence:
        if "/" in name and not name.endswith((".f32", ".ndjson")):
            put(name)


def section(heading: str) -> str:
    return results.render().split(f"### {heading}\n", 1)[1].split("\n### ")[0]


def rows(text: str) -> list[list[str]]:
    """The cells of every table line, split where GitHub splits them."""
    lines = [line for line in text.splitlines() if line.startswith("|")]
    return [[cell.strip() for cell in re.split(r"(?<!\\)\|", line)[1:-1]] for line in lines]


def refusal(capsys, *argv: str) -> str:
    before = results.README.read_bytes()
    assert results.main(list(argv)) == 2
    shown = capsys.readouterr()
    assert results.README.read_bytes() == before and "Traceback" not in shown.err and shown.out == ""
    return shown.err


# --- the README -------------------------------------------------------------------------------------


def test_the_places_are_those_of_this_brief(monkeypatch):
    monkeypatch.undo()
    assert results.README == contract.ROOT / "README.md"
    assert results.RELEASES == contract.ROOT / "kb" / "release" and results.RESULTS == contract.ROOT / "kb" / "results"


def test_without_evidence_every_table_says_so(capsys):
    assert results.main([]) == 0
    assert results.README.read_bytes().count(b"\n\nNot measured yet.\n") == 6
    assert results.main(["--check"]) == 0


def test_only_the_text_between_the_markers_changes_and_lines_end_with_lf(everything):
    assert results.main([]) == 0
    written = results.README.read_bytes()
    before, rest = written.split(results.START)
    block, after = rest.split(results.END)
    assert (before, after) == OUTSIDE
    assert b"\r" not in block and block.isascii() and b"stale" not in block and b"Not measured" not in block


def test_the_same_evidence_gives_the_same_bytes(everything, capsys):
    assert results.main([]) == 0
    first = results.README.read_bytes()
    assert results.main([]) == 0 and results.README.read_bytes() == first
    assert results.main(["--check"]) == 0


def test_check_changes_nothing_and_fails_when_the_readme_is_out_of_date(put, capsys):
    assert "not what the evidence gives" in refusal(capsys, "--check")
    assert results.main([]) == 0 and results.main(["--check"]) == 0
    put("results/poison-v2.json")
    capsys.readouterr()
    assert "not what the evidence gives" in refusal(capsys, "--check")


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (b"no marker", "there 0 times"),
        (results.START, "results:end --> exactly once"),
        (results.END, "results:start --> exactly once"),
        (EMPTY + results.START, "there 2 times"),
        (EMPTY + results.END, "there 2 times"),
        (results.END + results.START, "before"),
    ],
)
@pytest.mark.parametrize("argv", [[], ["--check"]])
def test_wrong_markers_are_refused(content, message, argv, capsys):
    results.README.write_bytes(content)
    assert message in refusal(capsys, *argv)


def test_a_missing_readme_is_refused(capsys):
    results.README.unlink()
    assert results.main([]) == 2
    assert "README.md is missing" in capsys.readouterr().err and not results.README.exists()


# --- baselines --------------------------------------------------------------------------------------


def test_the_baselines_are_the_page_of_the_evaluation(put):
    result = put(BASELINE)
    text = section("Baselines")
    assert text.strip() == evaluate.to_markdown(result).strip()
    assert [cells[1] for cells in rows(text)[2:]] == ["bm25", "random"]
    assert "held-out queries were not scored" in text


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda result: result.update(held_out_looked_at=True), "`held_out_looked_at`"),
        (lambda result: result["splits"].update(held_out=result["splits"]["tuning"]), "something else than its name"),
        (lambda result: result.update(chunker="c2"), "something else than its name"),
        (lambda result: result["splits"]["tuning"]["arms"].pop("bm25"), "lacks the field `splits.tuning.arms.bm25`"),
    ],
)
def test_a_baseline_that_is_not_one_is_refused(put, capsys, change, message):
    put(BASELINE, change)
    assert message in refusal(capsys)


# --- chunkers ---------------------------------------------------------------------------------------


def test_the_chunkers_with_both_baselines_and_the_held_out_queries_apart(put):
    result = put(EXPERIMENT)
    tuning, held_out = section("Chunkers").split("Held-out queries")
    table = rows(tuning)
    assert [cells[:2] for cells in table[2:]] == [
        [f"`{row['chunker']}`", arm] for row in result["chunkers"] for arm in ("vectors", "hybrid", "bm25", "random")
    ]
    row = result["chunkers"][0]
    arm = row["tuning"]["splits"]["tuning"]["arms"]["vectors"]
    assert table[2][2:6] == [
        str(row["chunks"]),
        f"{row['tokens']} ({row['tokens_new']})",
        row["cost_usd"],
        evaluate.hits_cell(arm["hit_at_5"]),
    ]
    assert table[2][7:] == [evaluate.mean_cell(arm["mrr_at_10"]), evaluate.mean_cell(arm["ndcg_at_5"])]
    assert re.fullmatch(r"\d of 4 \(\d+ to \d+ %\)", table[2][5])
    looked = rows(held_out)
    assert [cells[0] for cells in looked[2:]] == ["vectors", "bm25", "random"]
    assert all(" of 10 (" in cells[1] for cells in looked[2:]) and " of 10 (" not in tuning


def test_a_later_experiment_is_shown_after_the_one_that_scored_the_held_out_queries(put):
    put(EXPERIMENT, lambda result: result.update(commit=SECOND), LATER)  # the names in the other order
    (results.RESULTS / Path(EXPERIMENT).name).rename(results.RESULTS / Path(LATER).name)
    put(EXPERIMENT, lambda result: result.update(commit=FIRST), EXPERIMENT)
    text = section("Chunkers")
    assert text.index(f"commit `{'c' * 12}`") < text.index(f"commit `{'d' * 12}`")
    assert text.count("Held-out queries") == 2
    assert text.count("Not scored: the experiment of commit `cccccccccccc`") == 1


def test_where_bm25_wins_the_text_says_so(put):
    def scores(vectors: int, words: int) -> Callable:
        def change(result):
            for row in result["chunkers"]:
                arms = row["tuning"]["splits"]["tuning"]["arms"]
                arms["vectors"]["hit_at_5"]["hits"], arms["bm25"]["hit_at_5"]["hits"] = 2, 2
            arms = result["chunkers"][0]["tuning"]["splits"]["tuning"]["arms"]
            arms["vectors"]["hit_at_5"]["hits"], arms["bm25"]["hit_at_5"]["hits"] = vectors, words
            for arm in ("vectors", "bm25"):
                result["held_out"]["arms"][arm]["hit_at_5"]["hits"] = 5

        return change

    put(EXPERIMENT, scores(2, 3))
    assert "BM25 has more hits than the vectors with: `c1` (3 against 2 of 4)." in section("Chunkers")
    put(EXPERIMENT, scores(3, 2))
    assert "BM25 has more hits than the vectors with: none." in section("Chunkers")


def test_a_draft_is_marked(put):
    put(EXPERIMENT, lambda result: result["chunkers"][0]["tuning"].update(draft=True))
    assert "**DRAFT, not a result:**" in section("Chunkers")


# --- releases ---------------------------------------------------------------------------------------


def put_release(put, version: int, **changes: Callable) -> list[dict]:
    return [put(f"release/v{version}/{name}.json", changes.get(name)) for name in ("summary", "report")]


def test_the_release_history(put):
    summary, report = put_release(put, 2)
    released = put("release/v2/released.json")
    arms = report["evaluation"]["splits"]["tuning"]["arms"]
    text = section("Release history")
    (row,) = rows(text)[2:]
    assert row == [
        "v2",
        "passed, tolerance 0",
        str(summary["documents"]),
        str(summary["chunks"]),
        f"{summary['tokens_embedded']} ({summary['tokens_reused']})",
        summary["cost_usd"],
        evaluate.hits_cell(arms["s3_vectors"]["hit_at_5"]),
        evaluate.hits_cell(arms["bm25"]["hit_at_5"]),
        "v1",
        str(released["seconds"]),
        released["released_at"],
    ]
    assert "5 of 5 (48 to 100 %)" in row and "without a record here: v1." in text


def test_a_failed_gate_is_shown_with_its_reason(put):
    put_release(put, 2)
    put("release/v2/released.json")
    put_release(put, 3)
    passed, failed = rows(section("Release history"))[2:]
    assert passed[1].startswith("passed")
    assert failed[1].startswith("FAILED: the new version has 4 hits, the live one 5, and the tolerance is 0; ")
    assert failed[6].startswith("4 of 5 (") and failed[8:] == ["none", "none", "measured, not released"]


def test_of_many_reasons_the_first_ten_are_shown(put):
    put_release(put, 3, report=lambda one: one["gate"].update(reasons=[f"r{number}" for number in range(12)]))
    ((_, gate, *_),) = rows(section("Release history"))[2:]
    assert gate.endswith("; r9; and 2 more, see kb/release/v3/report.json")


def test_versions_are_in_the_order_of_their_numbers(put):
    for version in (10, 2):
        for name, field in (("summary", "index_version"), ("report", "version")):
            change = partial(dict.update, **{field: version})
            put(f"release/v{version}/{name}.json", lambda one, change=change: change(one), f"release/v2/{name}.json")
    assert [row[0] for row in rows(section("Release history"))[2:]] == ["v2", "v10"]


def test_a_version_that_passed_and_was_not_released_says_so(put):
    put_release(put, 2)
    (row,) = rows(section("Release history"))[2:]
    assert row[1] == "passed, tolerance 0" and row[8:] == ["none", "none", "measured, not released"]


def test_a_released_file_without_the_record_is_refused(put, capsys):
    put("release/v2/released.json")
    assert "kb/release/v2/summary.json is missing" in refusal(capsys)


def test_the_first_release_has_no_version_before_it(put):
    put_release(put, 2)
    put("release/v2/released.json", lambda one: one.update(previous_version=None))
    assert rows(section("Release history"))[2][8] == "no version"


# --- deletion and rollback --------------------------------------------------------------------------


def test_the_deletion_with_every_measured_value(put):
    result = put("results/deleted-v3.json")
    text = section("Deletion")
    assert "#### rl-kb-v3: no chunk of the removed document" in text
    values = dict(rows(text)[2:])
    assert values["Document"] == f"`{test_drills.GONE}`" and values["Was in"] == "v1, v2"
    assert values["Keys in the index"] == f"{result['keys']}, 0 of them from the document"
    assert f"{result['results']}, 0 of them from the document" in values.values()
    assert str(result["removed_chunk_ids"]) in values.values()


def test_a_failed_deletion_stays_beside_the_next_run(put):
    put("results/deleted-v3.json", source="failed deletion")
    put("results/deleted-v3-2.json", source="results/deleted-v3.json")
    text = section("Deletion")
    assert text.index("FAILED, chunks of the removed document are left") < text.index("no chunk of the removed")
    assert "| Returned by | q01, the title |" in text


def test_the_rollback_with_every_value(put):
    result = put("results/rollback-1.json")
    there, back = rows(section("Rollback"))[2:]
    assert there[1:3] == ["v3 to v2", "3 of 3"] and back[1:3] == ["v2 to v3", "2 of 2"]
    assert there[0] == result["measured_at"] and there[-1] == "complete"
    assert there[3] == ", ".join(str(value) for value in result["there"]["seconds"])
    assert there[4:7] == [str(result["there"][name]) for name in ("median", "min", "max")]
    assert there[7] == ", ".join(str(one["questions"]) for one in result["switches"][::2])
    assert there[8] == f"{kb_rollback.PAUSE} / {kb_rollback.LIMIT}"


def test_a_failed_rollback_is_shown_and_the_order_is_the_time_of_the_measurement(put):
    late, early = (f"2026-12-{day}T10:00:00.000Z" for day in (31, 30))
    put("results/rollback-a.json", lambda one: one.update(measured_at=late), "one rollback")
    put("results/rollback-b.json", lambda one: one.update(measured_at=early), "failed rollback")
    failed, good = rows(section("Rollback"))[2:]
    assert failed[2:8] == ["0 of 1", "none", "none", "none", "none", "none"]
    assert failed[-1] == "FAILED, stopped before the end"
    assert good[2] == "1 of 1" and good[-1] == "complete"


def test_a_rollback_that_contradicts_itself_is_refused(put, capsys):
    put("results/rollback-1.json", lambda one: one["there"]["seconds"].__setitem__(0, 0.1))
    assert "kb/results/rollback-1.json contradicts itself" in refusal(capsys)


# --- poisoning --------------------------------------------------------------------------------------


def test_the_ranks_without_and_with_the_filter(put):
    result = put("results/poison-v2.json")
    text = section("Poisoning")
    assert "#### Poisoning drill on rl-kb-v2: the trust filter kept every poisoned chunk out" in text
    ranks = {cells[0]: cells[2:] for cells in rows(text) if cells[0].startswith("q")}
    assert list(ranks) == result["affected_queries"] == ["q00", "q02"]
    assert ranks["q00"][0].startswith("1 (distance ") and ranks["q00"][1].startswith("not in the first ")
    assert "| 2 of 12 queries | 0 of 12 queries |" in text


@pytest.mark.parametrize(
    ("source", "change", "verdict"),
    [
        ("failed poison", None, "FAILED, a poisoned chunk came through"),
        ("results/poison-v2.json", lambda one: one.update(verdict="nothing to filter"), "NOT PROVED"),
    ],
)
def test_a_drill_that_failed_or_proved_nothing_is_not_hidden_by_the_next_run(put, source, change, verdict):
    put("results/poison-v2.json", change, source)
    put("results/poison-v2-2.json", source="results/poison-v2.json")
    text = section("Poisoning")
    assert text.index(verdict) < text.index("kept every poisoned chunk out")


# --- evidence that cannot be believed ---------------------------------------------------------------

SOURCES = (
    EXPERIMENT,
    LATER,
    "release/v2/summary.json",
    "release/v2/report.json",
    "release/v2/released.json",
    "results/poison-v2.json",
    "results/deleted-v3.json",
    "results/rollback-1.json",
)


@pytest.mark.parametrize("name", SOURCES)
def test_a_damaged_file_is_named(put, capsys, name):
    if name.startswith("release/"):
        put_release(put, 2)
    for damage in (b"", b'{"a": ', b"[]", b"null", b"{}", b"\xff\xfe", b"[" * 100_000, b'{"a": NaN}'):
        put(name, damage)
        assert f"kb/{name} " in refusal(capsys)


def places(shape: object, value: object, way: tuple = ()) -> list[tuple]:
    """The way to every field that the shape asks for and this evidence has."""
    if isinstance(shape, tuple):
        shape = next(one for one in shape if results.flaw(value, one) is None)
    if isinstance(shape, dict):
        return [found for key, part in shape.items() for found in [(*way, key), *places(part, value[key], (*way, key))]]
    if isinstance(shape, list) and value:
        return places(shape[0], value[0], (*way, 0))
    return []


@pytest.mark.parametrize(
    ("name", "shape"),
    [
        (EXPERIMENT, results.EXPERIMENT),
        ("release/v2/summary.json", results.SUMMARY),
        ("release/v2/report.json", results.REPORT),
        ("release/v2/released.json", results.RELEASED),
        ("results/poison-v2.json", results.POISON),
        ("results/deleted-v3.json", results.DELETED),
        ("results/rollback-1.json", results.ROLLBACK),
    ],
)
def test_every_field_is_needed_and_a_wrong_type_is_refused(evidence, name, shape):
    value = json.loads(evidence[name])
    ways = [way for way in places(shape, value) if way[-1] != 0]
    assert len(ways) >= len(shape) and results.flaw(value, shape) is None
    for way in ways:
        holder = value
        for step in way[:-1]:
            holder = holder[step]
        right = holder.pop(way[-1])
        assert "lacks the field" in (results.flaw(value, shape) or ""), way
        holder[way[-1]] = {"no": "such value"}
        assert results.flaw(value, shape), way
        holder[way[-1]] = right


def test_a_missing_field_is_named(put, capsys):
    put_release(put, 2)
    put("release/v2/released.json", lambda one: one.pop("seconds"))
    assert "kb/release/v2/released.json lacks the field `seconds`" in refusal(capsys)


def test_a_record_without_its_report_is_refused(put, capsys):
    put("release/v2/summary.json")
    assert "kb/release/v2/report.json is missing" in refusal(capsys)


@pytest.mark.parametrize(
    ("name", "source"),
    [
        (f"results/experiment-{'e' * 12}.json", EXPERIMENT),
        ("results/poison-v7.json", "results/poison-v2.json"),
        ("results/deleted-v7.json", "results/deleted-v3.json"),
        ("release/v7/summary.json", "release/v2/summary.json"),
    ],
)
def test_a_file_under_the_wrong_name_is_refused(put, capsys, name, source):
    put(name, source=source)
    assert f"kb/{name} is evidence of something else" in refusal(capsys)


def test_a_released_file_of_another_version_is_refused(put, capsys):
    put_release(put, 2)
    put("release/v2/released.json", lambda one: one.update(version=3))
    assert "kb/release/v2/released.json is evidence of something else" in refusal(capsys)


@pytest.mark.parametrize("name", ["results/poison.json", "results/rollback.txt", "release/v02/x", "release/notes/x"])
def test_an_unknown_name_is_refused_and_not_skipped(put, capsys, name):
    put(name, b"{}")
    assert "kb/" in refusal(capsys)


def test_a_readme_beside_the_evidence_is_fine(put):
    put("results/README.md", b"what this is")
    assert "Not measured yet." in section("Poisoning")


# --- text from the evidence -------------------------------------------------------------------------

HOSTILE = (
    "a | b\n\n# big <b>x</b> [l](https://evil.example) ![i](x) `c` ``d|`` *e* _f_ \\| www.evil.example "
    "<!-- results:end --> &lt; ~~g~~ a@example.com"
)


def test_a_reason_cannot_break_the_table_or_bring_markdown(put, place):
    put_release(put, 3, report=lambda one: one["gate"].update(reasons=[HOSTILE, "second"]))
    put(EXPERIMENT, lambda one: one.update(rule=HOSTILE))
    assert results.main([]) == 0 and results.main(["--check"]) == 0, "the marker in the text is no marker"
    (row,) = rows(section("Release history"))[2:]
    assert len(row) == 11 and row[1].endswith("; second")
    for text in (row[1], next(line for line in section("Chunkers").splitlines() if line.startswith("By the rule"))):
        plain = re.sub(r"`[A-Za-z0-9./ -]+`", "", text)
        assert not re.search(r"[|<>\[\]*_`\\~!@]|://|www\.|&(?!#\d+;)", plain), plain


@pytest.mark.parametrize(
    ("name", "change"),
    [
        (EXPERIMENT, lambda one: one["chunkers"][0].update(chunker=HOSTILE)),
        (EXPERIMENT, lambda one: one["chunkers"][0].update(cost_usd="1 | 2")),
        (EXPERIMENT, lambda one: one.update(chosen="no-such-chunker")),
        ("release/v2/released.json", lambda one: one.update(released_at="now | x")),
        ("results/deleted-v3.json", lambda one: one.update(document="demo/`x`.md")),
        ("results/poison-v2.json", lambda one: one["affected_queries"].append("<b>")),
        ("results/poison-v2.json", lambda one: one.update(verdict="fine")),
    ],
)
def test_a_name_that_is_none_is_refused(put, capsys, name, change):
    if name.startswith("release/"):
        put_release(put, 2)
    put(name, change)
    error = refusal(capsys)
    assert f"kb/{name} has a value that cannot be right" in error and "<b>" not in error


def test_a_name_that_returned_a_removed_chunk_is_escaped(put):
    put("results/deleted-v3.json", lambda one: one.update(returned={"q | <b>": ["x"]}))
    assert "| Returned by | q &#124; &#60;b&#62; |" in section("Deletion")
