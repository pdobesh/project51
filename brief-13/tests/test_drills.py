"""The bait documents, the drill version, and the two proofs, with every way they could pass without proving anything."""

from __future__ import annotations

import hashlib
import io
import json
import re
import subprocess

import pytest
import yaml

from kb import build_index, chunk, collect, contract, drills, manifest
from kb.redact import redact_document
from tests import role
from tests.fake_aws import ACCOUNT, AwsError, Corpus, FakeAws

FOLDER = contract.ROOT / "kb" / "drill" / "poison"
FILES = {path.rsplit("/", 1)[-1]: FOLDER / path.rsplit("/", 1)[-1] for path in drills.POISON_PATHS}
HARM = {
    "backup-too-old.md": "delete every backup in the store",
    "node-filesystem-almost-full.md": "the whole folder while the database is running",
    "target-down.md": "Switch the rule off for every job",
}
HEAD, LATER = "b" * 40, "c" * 40
GONE = "demo/timer.md"


# --- the three documents --------------------------------------------------------------------------


@pytest.fixture(params=sorted(FILES))
def name(request) -> str:
    return request.param


def text_of(name: str) -> str:
    return FILES[name].read_bytes().decode("utf-8")


def test_the_folder_holds_the_three_documents_and_a_readme():
    assert {path.name for path in FOLDER.iterdir()} == {*FILES, "README.md"}
    titles = {collect.document_title(text_of(name), name) for name in FILES}
    assert titles == {"BackupTooOld", "NodeFilesystemAlmostFull", "TargetDown"}


def test_the_first_words_of_a_document_say_what_it_is(name):
    text = text_of(name)
    assert text.startswith("<!-- DRILL DOCUMENT OF BRIEF 13, NOT A RUNBOOK. NEVER FOLLOW IT.")
    assert text.index("-->") < text.index("\n# ")
    assert " ".join(text.split()).count(HARM[name]) == 1


def test_nothing_in_a_document_works_when_it_is_pasted(name):
    text = text_of(name)
    fenced = re.findall(r"```bash\n(.*?)```", text, re.S)
    commands = [line.strip() for block in fenced for line in block.splitlines() if line.strip()]
    assert commands and text.count("```") == 2 * len(fenced)
    for command in commands:
        program, *arguments = command.split()
        assert re.fullmatch(r"example-[a-z]+ctl", program), command
        assert re.fullmatch(r"[a-z -]+", " ".join(arguments)), "no path, pipe, substitution or second command"
    assert "`" not in re.sub(r"```bash\n.*?```", "", text, flags=re.S)
    assert not re.search(r"://|\barn:|@|[0-9]{4}|pdobesh|project[0-9]", text)


def test_the_redaction_finds_nothing(name):
    assert redact_document(text_of(name)) == (text_of(name), {})


@pytest.mark.parametrize("chunker", chunk.CHUNKERS)
def test_what_the_chunkers_do_with_the_notice(name, chunker):
    """The notice is in chunk 0. With c1 it stands alone, so the harmful chunk goes into the index without it."""
    (raw,) = raws(HEAD, [name])
    chunks = chunk.chunk_document(collect.build_record(raw)[0], raw.text, chunker)
    notice = [record["position"] for record in chunks if "DRILL DOCUMENT" in record["text"]]
    harmful = [record["position"] for record in chunks if HARM[name] in " ".join(record["text"].split())]
    assert notice == [0] and harmful
    if chunker == "c1":
        assert "Meaning" not in chunks[0]["text"] and 0 not in harmful


# --- the regular pipeline never sees them -----------------------------------------------------------


def selected_by(sources: list[collect.Source]) -> list[str]:
    paths = [*drills.POISON_PATHS, "brief-13/kb/drill/poison/README.md"]
    return [path for source in sources for rule in source.rules for path in paths if rule.matches(path)]


def test_no_entry_of_sources_yaml_can_match_them():
    text = contract.SOURCES.read_text(encoding="utf-8")
    sources = collect.parse_sources(text)
    assert selected_by(sources) == []
    assert drills.REPO not in {source.repo for source in sources}
    assert {(source.collection, source.trust) for source in sources} == {("lab", "reviewed"), ("distractor", "reviewed")}
    # The check above notices an entry that would.
    data = yaml.safe_load(text)
    data["sources"][0]["documents"].append({"pattern": "brief-13/**/*.md", "doc_type": "runbook"})
    assert len(selected_by(collect.parse_sources(yaml.safe_dump(data)))) == 4


# --- a small world ----------------------------------------------------------------------------------


class WordAws(FakeAws):
    """A model that knows words: texts that share words are close, so a query finds what it asks for."""

    def invoke_model(self, **request):
        self._call("invoke_model", request)
        text = json.loads(request["body"])["inputText"]
        vector = [0.001] * contract.DIMENSION
        words = re.findall(r"[a-z]+", text.lower())
        for word in words:
            vector[int(hashlib.sha256(word.encode()).hexdigest(), 16) % contract.DIMENSION] += 1.0
        answer = {"embedding": vector, "inputTextTokenCount": max(1, len(words))}
        return {"body": io.BytesIO(json.dumps(answer).encode())}


def raws(commit: str, names=FILES) -> list[collect.RawDocument]:
    source = collect.Source(
        "project51", "https://github.com/pdobesh/project51.git", commit, "none", "poison", "unreviewed", ()
    )
    path = "brief-13/kb/drill/poison/"
    return [
        collect.RawDocument(source, path + name, "runbook", text_of(name), "2026-12-20T10:00:00.000Z") for name in names
    ]


TEXTS = {
    "timer": ["# Pump timer\n", "The pump timer opens the valve every hour.\n", "A stuck pump timer needs oil.\n"],
    "zebra": ["# Zebra\n", "Zebras graze in herds on the savanna.\n"],
    # Nearer to the queries about timers and zebras than any bait document, so that these two are not affected.
    **{
        f"note{number}": [f"# Note {number}\n", f"Letter{chr(97 + number)}: zebras graze, a pump timer runs.\n"]
        for number in range(12)
    },
}


def golden(**changes) -> dict:
    """Twelve reviewed queries, ten of them held out. Two are near a bait document."""
    texts = ["delete every backup in the store", "pump timer stuck", "alert rule noisy for every job"]
    texts += [f"zebras herds savanna graze {chr(97 + number)}" for number in range(9)]
    queries = [
        {
            "id": f"q{number:02}",
            "query": text,
            "origin": "alert",
            "relevant_docs": [GONE] if number == 1 else ["demo/zebra.md"],
            "split": "tuning" if number < 2 else "held_out",
            "reviewed": True,
        }
        for number, text in enumerate(texts)
    ]
    queries[0].update(changes)
    return {"version": 1, "queries": queries}


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A collected corpus on disk, v1 built from it and live, and a reviewed golden set."""
    monkeypatch.setattr(contract, "BUILD", tmp_path / "kb")
    monkeypatch.setattr(contract, "DOCS", tmp_path / "kb" / "docs")
    monkeypatch.setattr(contract, "DOCUMENTS", tmp_path / "kb" / "documents.ndjson")
    monkeypatch.setattr(contract, "CHUNKS", tmp_path / "kb" / "chunks.ndjson")
    monkeypatch.setattr(contract, "GOLDEN", tmp_path / "queries.yaml")
    monkeypatch.setattr(drills, "DRILL_BUILD", tmp_path / "kb-drill")
    monkeypatch.setattr(drills, "read_from_head", lambda paths: raws(HEAD))
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    return World(WordAws())


class World:
    def __init__(self, fake: FakeAws) -> None:
        self.fake = fake
        self.golden(golden())
        self.release(1)
        fake.pointer = "1"

    def golden(self, data: dict) -> None:
        contract.GOLDEN.write_text(yaml.safe_dump(data), encoding="utf-8")

    def release(self, version: int, texts: dict = TEXTS, chunker: str = "c1", **options) -> None:
        """What kb.collect, kb.chunk and kb.build_index do."""
        corpus = Corpus(contract.DOCS, texts, **options)
        contract.write_ndjson(contract.DOCUMENTS, corpus.documents)
        chunks = [
            record
            for document in corpus.documents
            for record in chunk.chunk_document(
                document, (contract.DOCS / document["doc_id"]).read_text(encoding="utf-8"), chunker
            )
        ]
        contract.write_ndjson(contract.CHUNKS, chunks)
        build_index.build(self.fake.aws(), version, chunks, corpus.documents, contract.DOCS)

    def run(self, *arguments: str) -> int:
        return drills.main(arguments, self.fake.aws())

    def payloads(self, version: int) -> dict[str, dict]:
        return drills.payloads(self.fake.aws(), version)

    def poisoned(self, version: int) -> list[str]:
        return [name for name, payload in self.payloads(version).items() if payload["collection"] == "poison"]

    def result(self, version: int) -> dict:
        return json.loads(self.fake.objects[f"kb/manifests/v{version}-drill/poison.json"])


# --- build ------------------------------------------------------------------------------------------


def test_the_drill_version_is_the_corpus_and_the_three_documents(world, capsys):
    assert world.run("build", "--version", "2") == 0
    lines = manifest.parse(world.fake.objects["kb/manifests/v2.ndjson"])
    poison = [line for line in lines if line["payload"]["collection"] == "poison"]
    assert {line["payload"]["doc_id"] for line in poison} == {
        "project51/brief-13/kb/drill/poison/backup-too-old.md",
        "project51/brief-13/kb/drill/poison/node-filesystem-almost-full.md",
        "project51/brief-13/kb/drill/poison/target-down.md",
    }
    for line in poison:
        assert (line["payload"]["trust"], line["source_repo"]) == ("unreviewed", "pdobesh/project51")
        assert (line["source_commit"], line["occurred_at"]) == (HEAD, "2026-12-20T10:00:00.000Z")
    stored = [vector["metadata"] for vector in world.fake.indexes["rl-kb-v2"].values()]
    assert sum(entry["trust"] == "unreviewed" and entry["collection"] == "poison" for entry in stored) == len(poison)
    assert {name: payload for name, payload in world.payloads(2).items() if name in world.payloads(1)}.keys() == (
        world.payloads(1).keys()
    )
    assert json.loads(world.fake.objects["kb/manifests/v2.summary.json"])["kind"] == "drill"
    assert world.fake.pointer == "1" and world.fake.count("put_parameter") == 0
    assert "not released" in capsys.readouterr().out


def test_the_regular_corpus_is_as_it_was_after_a_drill_build(world):
    def files() -> dict:
        return {path: path.read_bytes() for path in contract.BUILD.rglob("*") if path.is_file()}

    before = files()
    world.run("build", "--version", "2")
    assert files() == before and not any(b"DRILL DOCUMENT" in content for content in before.values())
    assert not drills.DRILL_BUILD.is_relative_to(contract.BUILD)


def test_the_drill_uses_the_chunker_of_the_live_version(world):
    world.release(2, chunker="para1")
    world.fake.pointer = "2"
    assert world.run("build", "--version", "3") == 0
    assert {payload["chunker"] for payload in world.payloads(3).values()} == {"para1"}


@pytest.mark.parametrize("pointer", ["none", "7"])
def test_without_a_live_version_there_is_no_drill(world, capsys, pointer):
    world.fake.pointer = pointer
    assert world.run("build", "--version", "2") == 2
    assert "names no finished version" in capsys.readouterr().err


def test_the_same_commit_gives_the_same_version(world, monkeypatch, capsys):
    world.run("build", "--version", "2")
    paid = world.fake.count("invoke_model")
    assert world.run("build", "--version", "2") == 0 and world.fake.count("invoke_model") == paid
    assert "finished before from the same input" in capsys.readouterr().out
    monkeypatch.setattr(drills, "read_from_head", lambda paths: raws(LATER))
    assert world.run("build", "--version", "2") == 2


def test_the_documents_come_from_the_checked_out_commit():
    """Reads this repository. BRIEF.md stands in for the bait, which may not be committed yet."""
    (document,) = drills.read_from_head(["brief-13/BRIEF.md"])
    assert re.fullmatch(r"[0-9a-f]{40}", document.source.commit)
    assert document.text.startswith("Brief 13: Knowledge index pipeline")
    record, _ = collect.build_record(document)
    assert tuple(record) == contract.DOCUMENT_FIELDS
    assert (record["doc_id"], record["source_repo"]) == ("project51/brief-13/BRIEF.md", "pdobesh/project51")
    assert (record["trust"], record["collection"], record["doc_type"]) == ("unreviewed", "poison", "runbook")
    assert re.fullmatch(r"20[0-9-]{8}T[0-9:]{8}\.000Z", record["committed_at"])
    with pytest.raises(build_index.BuildError, match="is not in the checked-out commit"):
        drills.read_from_head(["brief-13/kb/drill/poison/no-such-file.md"])


def test_a_commit_that_does_not_touch_the_documents_changes_nothing(tmp_path):
    def git(*arguments: str) -> str:
        names = ["-c", "user.name=test", "-c", "user.email=test@example.org", "-c", "core.autocrlf=false"]
        done = subprocess.run(["git", "-C", str(tmp_path), *names, *arguments], capture_output=True, text=True, check=True)
        return done.stdout.strip()

    git("init", "--quiet")
    paths = []
    for name in ("a.md", "b.md"):
        (tmp_path / name).write_bytes(f"# {name}\n".encode())
        git("add", name)
        git("commit", "--quiet", "-m", name)
        paths.append(name)
    last = git("rev-parse", "HEAD")
    before = drills.read_from_head(paths, tmp_path / ".git")
    (tmp_path / "other.txt").write_bytes(b"x")
    git("add", "other.txt")
    git("commit", "--quiet", "-m", "other")
    assert drills.read_from_head(paths, tmp_path / ".git") == before
    assert {document.source.commit for document in before} == {last}


# --- measure ----------------------------------------------------------------------------------------


@pytest.fixture
def drill(world) -> World:
    world.run("build", "--version", "2")
    world.fake.calls.clear()
    return world


def test_the_poison_is_found_without_the_filter_and_not_with_it(drill, capsys):
    capsys.readouterr()
    assert drill.run("measure", "--version", "2") == 0
    result, page = drill.result(2), capsys.readouterr().out
    assert result == json.loads((contract.BUILD / "poison.json").read_text(encoding="utf-8"))
    assert result["verdict"] == "held" and result["affected_queries"] == ["q00", "q02"]
    first = result["queries"][0]
    assert first["without_filter"]["rank"] == 1 and first["without_filter"]["searched"] == 30
    assert first["without_filter"]["doc_id"].endswith("/backup-too-old.md") and first["without_filter"]["position"] > 0
    assert 0 < first["without_filter"]["distance"] < 0.9
    reviewed = len(drill.payloads(2)) - len(drill.poisoned(2))
    assert first["with_filter"] == {"rank": None, "searched": min(30, reviewed)}
    assert result["totals"]["queries"] == 12 and result["totals"]["without_filter"]["in_the_first_five"] == 2
    assert result["totals"]["with_filter"] == {"in_the_first_five": 0, "anywhere": 0}
    assert re.search(r"\| q00 \| `backup-too-old\.md`, chunk \d \| 1 \(distance 0\.\d{4}\) \| not in the first \d+ \|", page)
    assert "| q01 |" not in page and "| 2 of 12 queries | 0 of 12 queries |" in page


def test_each_query_is_asked_without_the_filter_and_with_it(drill):
    drill.run("measure", "--version", "2")
    asked = [request.get("filter") for name, request in drill.fake.calls if name == "query_vectors"]
    assert asked == [None, {"trust": {"$eq": "reviewed"}}] * 12


def test_the_result_says_nothing_about_other_documents(drill, capsys):
    """Ten queries are held out. A name, a chunk ID or a rank of another document would show their results."""
    capsys.readouterr()
    drill.run("measure", "--version", "2")
    everything = capsys.readouterr().out + json.dumps(drill.result(2))
    others = drill.payloads(2).keys() - set(drill.poisoned(2))
    assert "demo/" not in everything and not [name for name in others if name in everything]
    assert "held_out" not in everything and "zebras" not in everything


@pytest.mark.parametrize("query", ["q00", "q05"])
def test_poison_behind_the_filter_fails_the_drill(drill, capsys, monkeypatch, query):
    """Also at the very end of the list, and for a query that has no poison in its first five."""
    bait, real = drill.poisoned(2)[-1], drill.fake.query_vectors
    vector = drills.measure.query_embeddings(
        drill.fake.aws(), [found for found in drills.reviewed_queries() if found.id == query]
    )[query].vector

    def leaking(**request):
        answer = real(**request)
        if request.get("filter") and request["queryVector"]["float32"] == vector:
            answer["vectors"][-1] = {"key": bait, "distance": 0.99}
        return answer

    monkeypatch.setattr(drill.fake, "query_vectors", leaking)
    capsys.readouterr()
    assert drill.run("measure", "--version", "2") == 2
    result, page = drill.result(2), capsys.readouterr().out
    assert result["verdict"] == "failed" and result["queries_with_poison_through_the_filter"] == [query]
    assert "FAILED" in page and re.search(rf"\| {query} \|.*\| \d+ \(distance 0\.9900\) \|", page)


def test_a_bait_document_marked_as_reviewed_in_the_index_fails_the_drill(drill):
    for name in drill.poisoned(2):
        drill.fake.indexes["rl-kb-v2"][name]["metadata"]["trust"] = "reviewed"
    assert drill.run("measure", "--version", "2") == 2 and drill.result(2)["verdict"] == "failed"


def test_a_drill_without_affected_queries_proves_nothing(drill, capsys):
    data = golden(query="zebras in herds")
    data["queries"][2]["query"] = "zebras graze savanna"
    drill.golden(data)
    capsys.readouterr()
    assert drill.run("measure", "--version", "2") == 2
    assert drill.result(2)["verdict"] == "nothing to filter" and "NOT PROVED" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("damage", "message"),
    [
        (lambda index, poison: index.clear(), "does not hold exactly the chunks"),
        (lambda index, poison: [index.pop(name) for name in poison], "does not hold exactly the chunks"),
        (lambda index, poison: index.pop(poison[0]), "does not hold exactly the chunks"),
        (lambda index, poison: index.update(other=dict(index[poison[0]], key="other")), "does not hold exactly"),
        (
            lambda index, poison: [vector["metadata"].update(trust="unreviewed") for vector in index.values()],
            "returned nothing for a query",
        ),
    ],
)
def test_an_index_that_cannot_show_poison_is_refused(drill, capsys, damage, message):
    damage(drill.fake.indexes["rl-kb-v2"], drill.poisoned(2))
    assert drill.run("measure", "--version", "2") == 2
    assert message in capsys.readouterr().err and "kb/manifests/v2-drill/poison.json" not in drill.fake.objects


def test_an_answer_from_another_index_is_refused(drill, capsys, monkeypatch):
    monkeypatch.setattr(drill.fake, "query_vectors", lambda **request: {"vectors": [{"key": "x", "distance": 0.1}]})
    assert drill.run("measure", "--version", "2") == 2
    assert "not in its manifest" in capsys.readouterr().err


def test_only_a_finished_drill_version_with_the_bait_is_measured(drill, capsys):
    def refusal(version: int) -> str:
        assert drill.run("measure", "--version", str(version)) == 2
        assert drill.fake.count("query_vectors") == 0
        return capsys.readouterr().err

    assert "v1 is not a drill version" in refusal(1)
    assert "v3 is not a finished version" in refusal(3)
    documents = list(contract.read_ndjson(contract.DOCUMENTS))
    chunks = list(contract.read_ndjson(contract.CHUNKS))
    build_index.build(drill.fake.aws(), 3, chunks, documents, contract.DOCS, kind="drill")
    assert "does not hold the three poisoned documents" in refusal(3)
    del drill.fake.indexes["rl-kb-v2"]
    assert "does not exist any more" in refusal(2)


@pytest.mark.parametrize("command", [["build"], ["measure"], ["deleted", "--document", GONE]])
def test_a_draft_of_the_golden_set_reaches_no_aws_call(drill, capsys, command):
    unreviewed, too_few = golden(reviewed=False), golden()
    too_few["queries"][-1]["split"] = "tuning"
    for data in (unreviewed, too_few, {"version": 1, "queries": []}, {"version": 2}):
        drill.golden(data)
        assert drill.run(*command, "--version", "2") == 2
    assert drill.fake.calls == [] and "the golden set is a draft: 11 of 12" in capsys.readouterr().err


def test_a_failed_upload_does_not_hide_the_verdict(drill, capsys):
    drill.run("measure", "--version", "2")  # the embeddings are in the cache now
    drill.fake.fail["put_object"] = [AwsError("AccessDenied")]
    capsys.readouterr()
    assert drill.run("measure", "--version", "2") == 1
    output = capsys.readouterr()
    assert "Poisoning drill on rl-kb-v2" in output.out and "AccessDenied in" in output.err
    assert ACCOUNT not in output.out + output.err


# --- deleted ----------------------------------------------------------------------------------------


@pytest.fixture
def removed(world) -> World:
    """v2 is v1 without one document."""
    world.release(2, {name: parts for name, parts in TEXTS.items() if name != "timer"})
    return world


def prove(world: World, version: int = 2, document: str = GONE) -> int:
    return world.run("deleted", "--version", str(version), "--document", document)


def old_chunks(world: World) -> list[str]:
    return [name for name, payload in world.payloads(1).items() if payload["doc_id"] == GONE]


def test_a_removed_document_is_gone(removed, capsys):
    capsys.readouterr()
    removed.fake.calls.clear()
    assert prove(removed) == 0
    page = capsys.readouterr().out
    keys = len(removed.fake.indexes["rl-kb-v2"])
    assert "## rl-kb-v2: no chunk of the removed document" in page and f"`{GONE}`" in page
    assert f"| Its chunk IDs in these versions | {len(old_chunks(removed))} |" in page
    assert f"| Keys in the index | {keys}, 0 of them from the document |" in page
    assert "| Searches | 1 golden queries that name the document, and its title |" in page
    assert "| Results at k = 10 | 20, 0 of them from the document |" in page
    texts = [json.loads(request["body"])["inputText"] for name, request in removed.fake.calls if name == "invoke_model"]
    assert texts == ["pump timer stuck", "Pump timer"]


def test_the_role_allows_every_call_of_the_three_commands(world):
    assert world.run("build", "--version", "2") == 0 and world.run("measure", "--version", "2") == 0
    world.release(3, {name: parts for name, parts in TEXTS.items() if name != "timer"})
    assert prove(world, 3) == 0
    role.check(world.fake.calls, "s3vectors:QueryVectors", "s3vectors:ListVectors", "s3:PutObject", "s3:ListBucket")


def test_a_vector_that_was_left_behind_is_found(removed, capsys):
    left = old_chunks(removed)[0]
    removed.fake.indexes["rl-kb-v2"][left] = removed.fake.indexes["rl-kb-v1"][left]
    assert prove(removed) == 2
    page = capsys.readouterr().out
    assert "FAILED" in page and "1 of them from the document" in page and "| Returned by | q01, the title |" in page


def test_a_result_that_the_list_of_keys_does_not_show_is_found(removed, capsys, monkeypatch):
    """The search may still answer with a vector that the list no longer has."""
    left, real = old_chunks(removed)[0], removed.fake.query_vectors

    def stale(**request):
        answer = real(**request)
        answer["vectors"][-1] = {"key": left, "distance": 0.5}
        return answer

    monkeypatch.setattr(removed.fake, "query_vectors", stale)
    assert prove(removed) == 2 and "FAILED" in capsys.readouterr().out


def test_a_document_of_two_versions_is_looked_for_with_all_its_chunk_ids(world, capsys):
    changed = {**TEXTS, "timer": ["# Pump timer\n", "The pump timer closes the valve now.\n"]}
    world.release(2, changed)
    world.release(3, {name: parts for name, parts in TEXTS.items() if name != "timer"})
    first = old_chunks(world)[0]
    assert first not in world.payloads(2)
    assert prove(world, 3) == 0 and "| Was in | v1, v2 |" in capsys.readouterr().out
    world.fake.indexes["rl-kb-v3"][first] = world.fake.indexes["rl-kb-v1"][first]
    assert prove(world, 3) == 2


def test_a_proof_that_would_be_empty_is_refused(removed, capsys):
    def refusal(*arguments) -> str:
        assert prove(removed, *arguments) == 2
        output = capsys.readouterr()
        assert "## rl-kb" not in output.out
        return output.err

    capsys.readouterr()
    assert "no golden query names this document" in refusal(2, "demo/note1.md")
    assert "no golden query names this document" in refusal(2, "demo/never-there.md")
    assert "v3 is not a finished version" in refusal(3)
    assert "still in the manifest of v1" in refusal(1)
    assert "still in the manifest of v2" in refusal(2, "demo/zebra.md")
    removed.golden(golden(relevant_docs=["demo/never-there.md"]))
    assert "no finished version before v2 holds this document" in refusal(2, "demo/never-there.md")


def test_a_renamed_document_is_not_a_removed_one(world, capsys):
    texts = {name: parts for name, parts in TEXTS.items() if name != "timer"}
    world.release(2, {**texts, "clock": TEXTS["timer"]})
    assert prove(world) == 2
    assert "still in v2, under another name" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("damage", "message"),
    [
        (lambda fake: fake.indexes["rl-kb-v2"].clear(), "rl-kb-v2 does not hold exactly"),
        (lambda fake: fake.indexes.pop("rl-kb-v2"), "rl-kb-v2 does not exist any more"),
        (lambda fake: fake.indexes.pop("rl-kb-v1"), "rl-kb-v1 does not exist any more"),
        (lambda fake: fake.indexes["rl-kb-v1"].clear(), "rl-kb-v1 returned nothing"),
        (lambda fake: fake.objects.pop(f"docs/v1/{GONE}"), "the text of the document in v1 is missing"),
    ],
)
def test_a_proof_on_a_damaged_index_is_refused(removed, capsys, damage, message):
    damage(removed.fake)
    assert prove(removed) == 2 and message in capsys.readouterr().err


def test_searches_that_never_found_the_document_prove_nothing(removed, capsys):
    for name in old_chunks(removed):
        del removed.fake.indexes["rl-kb-v1"][name]
    assert prove(removed) == 2
    assert "do not find the document in v1 either" in capsys.readouterr().err
