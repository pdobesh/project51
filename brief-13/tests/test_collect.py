"""The collector: the selection, the records, the same bytes twice, and the errors that must stop it."""

from __future__ import annotations

import functools
import re
from collections import Counter
from pathlib import Path

import pytest

from kb import collect, contract
from kb.redact import redact_document

SHA = "0" * 39 + "1"
SOURCES = f"""
sources:
  - name: demo
    url: https://github.com/example/demo.git
    commit: "{SHA}"
    licence: Apache-2.0
    collection: lab
    trust: reviewed
    documents:
      - {{path: README.md, doc_type: readme}}
      - {{pattern: "runbooks/**/*.md", exclude: ["runbooks/**/_index.md"], doc_type: runbook}}
"""


@functools.cache
def raw_corpus() -> tuple[collect.RawDocument, ...]:
    """The real documents, read from git once for all tests. The raw text stays in memory."""
    return tuple(collect.read_all(collect.parse_sources(contract.SOURCES.read_text(encoding="utf-8"))))


def demo_source() -> collect.Source:
    return collect.parse_sources(SOURCES)[0]


def raw(path: str, text: str) -> collect.RawDocument:
    return collect.RawDocument(demo_source(), path, "readme", text, "2026-12-01T10:00:00.000Z")


def files_below(folder: Path) -> dict[str, bytes]:
    return {path.relative_to(folder).as_posix(): path.read_bytes() for path in folder.rglob("*") if path.is_file()}


# --- the real corpus ------------------------------------------------------------------------------


def test_selection():
    records, _ = collect.build_corpus(raw_corpus())
    sources = collect.parse_sources(contract.SOURCES.read_text(encoding="utf-8"))
    removed = Counter({source.name: len(source.removed) for source in sources})
    per_source = Counter(document.source.name for document in raw_corpus())
    assert per_source + removed == {
        "projekt41": 5,
        "project42": 1,
        "project43": 6,
        "project44": 16,
        "project45": 1,
        "project45b": 2,
        "project46": 1,
        "project47": 3,
        "project48": 8,
        "project49": 4,
        "project50": 8,
        "prometheus-operator/runbooks": 108,
    }
    for source in sources:
        removed[source.collection] += len(source.removed)
    assert {name: count + removed[name] for name, count in Counter(record["collection"] for record in records).items()} == {
        "lab": 55,
        "distractor": 108,
    }
    never = re.compile(r"CLAUDE\.md|PLAN\.md|TEMPLATE|_index\.md|/prompts/|evidence/|\.claude/")
    assert [record["doc_id"] for record in records if never.search(record["doc_id"])] == []


def test_a_removed_document_is_left_out_and_must_have_been_there():
    paths = ["README.md", "runbooks/a.md", "runbooks/b.md"]
    text = SOURCES.rstrip() + "\n    removed: [PATHS]\n"
    (source,) = collect.parse_sources(text.replace("PATHS", "runbooks/a.md"))
    assert list(collect.select(source, paths)) == ["README.md", "runbooks/b.md"]
    for wrong in ("runbooks/c.md", "demo/runbooks/a.md", "runbooks/a.md, runbooks/a.md"):
        (source,) = collect.parse_sources(text.replace("PATHS", wrong))
        with pytest.raises(collect.CollectError, match="is removed, but no entry selects it"):
            collect.select(source, paths)
    with pytest.raises(collect.CollectError, match="must be a list of paths"):
        collect.parse_sources(SOURCES.rstrip() + "\n    removed: runbooks/a.md\n")


def test_records_follow_the_contract():
    records, texts = collect.build_corpus(raw_corpus())
    raws = {document.doc_id: document for document in raw_corpus()}
    assert [record["doc_id"] for record in records] == sorted(raws)
    for record in records:
        document = raws[record["doc_id"]]
        assert tuple(record) == contract.DOCUMENT_FIELDS
        assert record["content_sha256"] == contract.sha256_text(document.text)
        assert record["git_sha"] == document.source.commit
        assert record["source_path"] == document.path
        assert re.fullmatch(r"[\w.-]+/[\w.-]+", record["source_repo"])
        assert re.fullmatch(r"202\d-\d\d-\d\dT\d\d:\d\d:\d\d\.000Z", record["committed_at"])
        assert record["doc_type"] in contract.DOC_TYPES
        assert record["title"]
        assert bool(record["redactions"]) == (texts[record["doc_id"]] != document.text)


def test_same_input_gives_same_bytes(tmp_path: Path):
    assert collect.build_corpus(raw_corpus()) == collect.build_corpus(tuple(reversed(raw_corpus())))
    # Files only for a part: ci/offline.sh runs the whole command twice and compares.
    part = raw_corpus()[::12]
    for name, raws in (("first", part), ("second", tuple(reversed(part)))):
        collect.write_corpus(*collect.build_corpus(raws), tmp_path / name)
    first = files_below(tmp_path / "first")
    assert first == files_below(tmp_path / "second")
    assert len(first) == len(part) + 1
    assert not any(b"\r" in content for content in first.values())


def test_redacting_the_corpus_twice_changes_nothing():
    _, texts = collect.build_corpus(raw_corpus())
    leftover = re.compile(r"\barn:aws[a-z-]*:\S|(?<![0-9A-Fa-f])[0-9]{12}(?![0-9A-Fa-f])")
    for doc_id, text in texts.items():
        assert redact_document(text) == (text, {}), doc_id
        assert not leftover.search(text), doc_id  # an own pattern, not the one under test


# --- sources.yaml ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        (f'"{SHA}"', "main", "full SHA"),
        ("https://github.com/example/demo.git", "--upload-pack=x", "url must be"),
        ("https://github.com/example/demo.git", "https://user@github.com/a/x.git", "url must be"),
        ("https://github.com/example/demo.git", "https://example.com/example/demo.git", "url must be"),
        ("name: demo", "name: ../demo", "name must be"),
        ("trust: reviewed", "trust: yes", "trust must be"),
        ("trust: reviewed", "trusted: reviewed", "missing trust"),
        ("collection: lab", "collection: other", "collection must be"),
        ("doc_type: readme", "doc_type: note", "doc_type must be"),
        ("{path: README.md,", "{path: README.md, pattern: '*.md',", "give a path, or a pattern"),
        ("{path: README.md,", "{", "give a path, or a pattern"),
        ("path: README.md", "path: '*.md'", "is a pattern"),
        ("exclude:", "excluded:", "unknown excluded"),
    ],
)
def test_bad_sources_are_refused(old: str, new: str, message: str):
    assert old in SOURCES
    with pytest.raises(collect.CollectError, match=message):
        collect.parse_sources(SOURCES.replace(old, new))


def test_source_listed_twice_is_refused():
    entry = SOURCES.split("sources:\n")[1]
    with pytest.raises(collect.CollectError, match="listed twice: demo"):
        collect.parse_sources(SOURCES + entry)


def test_glob():
    assert collect.glob_regex("a/*.md").fullmatch("a/x.md")
    assert not collect.glob_regex("a/*.md").fullmatch("a/b/x.md")
    assert not collect.glob_regex("a/*.md").fullmatch("a/xAmd")
    assert collect.glob_regex("a/**/*.md").fullmatch("a/x.md")
    assert collect.glob_regex("a/**/*.md").fullmatch("a/b/c/x.md")


def test_select():
    files = ["README.md", "LICENSE", "runbooks/_index.md", "runbooks/a.md"]
    files += ["runbooks/deep/b.md", "runbooks/deep/_index.md"]
    assert collect.select(demo_source(), files) == {
        "README.md": "readme",
        "runbooks/a.md": "runbook",
        "runbooks/deep/b.md": "runbook",
    }
    with pytest.raises(collect.CollectError, match="matches no file"):
        collect.select(demo_source(), ["README.md", "runbooks/_index.md"])
    twice = collect.parse_sources(SOURCES.replace("path: README.md", "path: runbooks/a.md"))[0]
    with pytest.raises(collect.CollectError, match="matched by two entries"):
        collect.select(twice, files)


# --- git ------------------------------------------------------------------------------------------


class FakeGit:
    """Stands in for git: a remote with two files, and a clone that may be missing or incomplete."""

    files = {"README.md": b"\xef\xbb\xbf# Demo\r\ntext\r\n", "runbooks/a.md": b"# A\n"}

    def __init__(self, cloned: bool = False, incomplete: bool = False):
        self.cloned, self.incomplete, self.calls = cloned, incomplete, []

    def __call__(self, repo: Path, *args: str, data: bytes = b"") -> bytes:
        self.calls.append(args)
        ids = {f"{number:040x}": path for number, path in enumerate(self.files)}
        if args[0] == "fetch":
            self.cloned = True
        elif args[0] == "ls-tree":
            if not self.cloned:
                raise collect.CollectError("not a tree object")
            lines = [f"100644 blob {blob}\t{path}" for blob, path in ids.items()]
            lines += [f"120000 blob {SHA}\trunbooks/link.md", f"160000 commit {SHA}\trunbooks/module.md"]
            return ("\0".join(lines) + "\0").encode()
        elif args[0] == "cat-file":
            blobs = data.decode().split()
            if self.incomplete:
                return "".join(f"{blob} missing\n" for blob in blobs).encode()
            contents = [self.files[ids[blob]] for blob in blobs]
            return b"".join(
                f"{blob} blob {len(content)}\n".encode() + content + b"\n" for blob, content in zip(blobs, contents)
            )
        elif args[0] == "show":
            return b"1766484000\n"
        return b""


def test_missing_commit_is_fetched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    git = FakeGit()
    monkeypatch.setattr(contract, "REPOS", tmp_path)
    monkeypatch.setattr(collect, "_git", git)
    documents = collect.read_source(demo_source())
    # LF line ends, no byte order mark, and neither the symbolic link nor the submodule.
    assert [(document.path, document.text) for document in documents] == [
        ("README.md", "# Demo\ntext\n"),
        ("runbooks/a.md", "# A\n"),
    ]
    assert {document.committed_at for document in documents} == {"2025-12-23T10:00:00.000Z"}
    fetch = ("fetch", "--quiet", "--no-tags", "--depth", "1", "https://github.com/example/demo.git", SHA)
    assert [args[0] for args in git.calls] == ["ls-tree", "init", "fetch", "ls-tree", "show", "cat-file"]
    assert fetch in git.calls


def test_present_commit_needs_no_network(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    git = FakeGit(cloned=True)
    monkeypatch.setattr(contract, "REPOS", tmp_path)
    monkeypatch.setattr(collect, "_git", git)
    collect.read_source(demo_source())
    assert [args[0] for args in git.calls] == ["ls-tree", "show", "cat-file"]


def test_incomplete_clone_is_an_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(contract, "REPOS", tmp_path)
    monkeypatch.setattr(collect, "_git", FakeGit(cloned=True, incomplete=True))
    with pytest.raises(collect.CollectError, match="incomplete"):
        collect.read_source(demo_source())


# --- records and files ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "title"),
    [
        ("intro\n\n# First #\n\n# Second\n", "First"),
        ("```bash\n# a comment\n```\n# Real\n", "Real"),
        ("````\n```\n# a comment\n````\n# Real\n", "Real"),
        ("---\ntitle: Front\n# note\n---\n# Heading\n", "Heading"),
        ('---\nweight: 1\ntitle: "Front matter"\n---\n## Only H2\n', "Front matter"),
        ("## Only H2\n#hashtag\n", "file.md"),
    ],
)
def test_title(text: str, title: str):
    assert collect.document_title(text, "docs/file.md") == title


def test_title_is_taken_after_redaction():
    address = "jane.roe" + "@" + "example.com"
    record, text = collect.build_record(raw("README.md", f"# Call {address}\n"))
    assert record["title"] == "Call [REDACTED:email]"
    assert record["redactions"] == {"email": 1}
    assert text == "# Call [REDACTED:email]\n"


def test_same_text_twice_is_an_error():
    with pytest.raises(collect.CollectError, match=r"demo/a\.md = demo/b\.md"):
        collect.build_corpus([raw("b.md", "same\n"), raw("a.md", "same\n"), raw("c.md", "other\n")])


def test_near_copies():
    old = " ".join(f"word{number}" for number in range(40))
    texts = {"a": old, "b": old + " and " + old.upper()[::-1], "c": "something else that nobody wrote before", "d": ""}
    assert collect.near_copies(texts) == [(1.0, "a", "b")]


def test_files_of_removed_documents_disappear(tmp_path: Path):
    both = collect.build_corpus([raw("a.md", "a\n"), raw("old/b.md", "b\n")])
    one = collect.build_corpus([raw("a.md", "a\n")])
    collect.write_corpus(*both, tmp_path)
    assert (tmp_path / "docs" / "demo" / "old" / "b.md").is_file()
    collect.write_corpus(*one, tmp_path)
    assert files_below(tmp_path).keys() == {"documents.ndjson", "docs/demo/a.md"}
    assert not (tmp_path / "docs" / "demo" / "old").exists()


@pytest.mark.parametrize("path", ["../../x.md", "a/../../x.md", "C:/x.md", "a\\x.md", "a//x.md"])
def test_unsafe_path_is_refused(tmp_path: Path, path: str):
    with pytest.raises(collect.CollectError, match="unsafe path"):
        collect.write_corpus(*collect.build_corpus([raw(path, "x\n")]), tmp_path)
    assert files_below(tmp_path) == {}


def test_paths_that_differ_only_in_case_are_refused(tmp_path: Path):
    with pytest.raises(collect.CollectError, match="upper and lower case"):
        collect.write_corpus(*collect.build_corpus([raw("a.md", "x\n"), raw("A.md", "y\n")]), tmp_path)
