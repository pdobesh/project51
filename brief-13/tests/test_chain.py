"""The whole life of the index with the real commands, one after another, against one fake AWS.

The parts have tests of their own. This one shows that they agree on the files and names they hand over:
first release, a release without one document, the proof that it is gone, the poisoning drill, the next
release with its cleanup, and the replay of the records that these releases left. The owner's tools are
not part of it: they have their own tests.
"""

from __future__ import annotations

import json

import pytest
import yaml

from kb import build_index, chunk, collect, contract, drills, measure, release, replay
from tests import role
from tests.fake_aws import SHA, FakeAws
from tests.test_release import Aws

LAB = collect.Source("lab", "https://github.com/example/lab.git", SHA, "MIT", "lab", "reviewed", ())
BAIT = collect.Source("project51", "https://github.com/pdobesh/project51.git", SHA, "none", "poison", "unreviewed", ())
WORDS = ("amber", "birch", "cedar", "delta", "ember", "flint", "grove", "heron")
TIME = "2026-12-01T10:00:00.000Z"


def runbook(word: str) -> str:
    return f"# About {word}\n\n{word} is in trouble\n\n## Fix\n\nturn {word} off and on\n"


def golden() -> bytes:
    """Four tuning and ten held-out queries. The third one is answered only by the document that goes away."""
    words = [("tuning", word) for word in WORDS[:4]] + [("held_out", WORDS[number % 2]) for number in range(10)]
    queries = [
        {
            "id": f"q{number:02}",
            "query": f"where is {word} {number}",
            "origin": "alert",
            "relevant_docs": [f"lab/{word}.md"],
            "split": split,
            "reviewed": True,
        }
        for number, (split, word) in enumerate(words)
    ]
    queries[3]["query"] = "delete every backup in the store delta"  # near a bait document
    return yaml.safe_dump({"version": 1, "queries": queries}).encode()


def bait(paths) -> list[collect.RawDocument]:
    """The three files of the working copy. The command itself reads them from the checked-out commit."""
    texts = [(contract.ROOT.parent / path).read_bytes().decode("utf-8") for path in paths]
    return [collect.RawDocument(BAIT, path, "runbook", text, TIME) for path, text in zip(paths, texts, strict=True)]


@pytest.fixture
def lab(tmp_path, monkeypatch):
    for name, path in (
        ("BUILD", "kb"),
        ("DOCS", "kb/docs"),
        ("DOCUMENTS", "kb/documents.ndjson"),
        ("CHUNKS", "kb/chunks.ndjson"),
        ("GOLDEN", "queries.yaml"),
    ):
        monkeypatch.setattr(contract, name, tmp_path / path)
    monkeypatch.setattr(drills, "DRILL_BUILD", tmp_path / "kb-drill")
    monkeypatch.setattr(drills, "read_from_head", bait)
    monkeypatch.setattr(measure, "RELEASES", tmp_path / "release")
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    contract.GOLDEN.write_bytes(golden())


def collect_and_chunk(words) -> None:
    raws = [collect.RawDocument(LAB, f"{word}.md", "runbook", runbook(word), TIME) for word in words]
    collect.write_corpus(*collect.build_corpus(raws), contract.BUILD)
    assert chunk.main(["--out", str(contract.CHUNKS)]) == 0


def commit_record(fake: FakeAws, version: int) -> None:
    """What a person does after a release: the files of the bucket go into the repository."""
    folder = measure.RELEASES / f"v{version}"
    folder.mkdir(parents=True)
    prefix = measure.release_prefix(version)
    for key in [key for key in fake.objects if key.startswith(prefix)]:
        (folder / key.removeprefix(prefix)).write_bytes(fake.objects[key])


def test_the_parts_fit_together(lab, capsys):
    fake = Aws()

    def run(module, *arguments: str) -> int:
        return module.main(list(arguments), fake.aws())

    # Version 1: built, measured without a version to compare with, released.
    collect_and_chunk(WORDS)
    assert run(build_index, "--version", "1") == 0
    assert run(release, "measure", "--version", "1") == 0 and fake.pointer == "none"
    assert run(release, "switch", "--version", "1") == 0 and fake.pointer == "1"
    commit_record(fake, 1)
    capsys.readouterr()
    assert replay.main([]) == 0
    assert "8 same, 0 changed, 0 added, 0 removed; metrics computed again; no problem" in capsys.readouterr().out

    # Version 2: one document is gone. Its query does not count, and the document cannot be found.
    collect_and_chunk([word for word in WORDS if word != "cedar"])
    assert run(build_index, "--version", "2") == 0
    assert run(release, "measure", "--version", "2") == 0
    gate = json.loads(fake.objects[measure.release_prefix(2) + "report.json"])["gate"]
    assert (gate["compared_with"], [query["id"] for query in gate["left_out"]]) == (1, ["q02"])
    assert run(release, "switch", "--version", "2") == 0 and fake.pointer == "2"
    assert run(drills, "deleted", "--version", "2", "--document", "lab/cedar.md") == 0
    (proof,) = [json.loads(body) for key, body in fake.objects.items() if key.startswith("kb/manifests/v2-deleted/")]
    assert (proof["document"], proof["keys_left"], proof["returned"]) == ("lab/cedar.md", [], {})
    commit_record(fake, 2)
    capsys.readouterr()
    assert replay.main([]) == 0
    assert "7 same, 0 changed, 0 added, 0 removed; metrics computed again; no problem" in capsys.readouterr().out

    # Version 3: the drill. It is never released.
    assert run(drills, "build", "--version", "3") == 0
    assert run(drills, "measure", "--version", "3") == 0
    assert json.loads(fake.objects["kb/manifests/v3-drill/poison.json"])["verdict"] == "held"
    assert run(release, "measure", "--version", "3") == 2 and fake.pointer == "2"

    # Version 4: the document is back. The cleanup takes the drill and version 1, and keeps 2 and 4.
    collect_and_chunk(WORDS)
    assert run(build_index, "--version", "4") == 0
    assert run(release, "measure", "--version", "4") == 0 and run(release, "switch", "--version", "4") == 0
    assert sorted(fake.indexes) == ["rl-kb-v2", "rl-kb-v4"] and fake.pointer == "4"
    history = [json.loads(fake.objects[release.released_key(version)]) for version in (1, 2, 4)]
    assert [entry["previous_version"] for entry in history] == [None, 1, 2]
    role.check(fake.calls, "ssm:PutParameter", "s3vectors:DeleteIndex", "s3vectors:QueryVectors")

    # A record that somebody has edited does not pass.
    path = measure.RELEASES / "v2" / "results.json"
    results = json.loads(path.read_bytes())
    results["queries"][0]["results"].reverse()
    path.write_bytes(json.dumps(results).encode())
    assert replay.main([]) == 2
