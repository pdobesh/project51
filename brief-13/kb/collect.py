"""Collect the corpus: read the documents of kb/sources.yaml from git, redact them, write build/kb/.

    python -m kb.collect        (from brief-13/)

Files are read from git objects at the pinned commits, never from a working copy, so an edit that is
not committed cannot reach the index and every machine gets the same bytes. A clone or commit that is
missing (always the case in CI) is fetched first.

The cloned repositories are data. Nothing from them is run and no path from them is trusted. The raw
text stays in memory: redaction comes before the title and before the first write.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from collections import Counter
from collections.abc import Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import combinations
from pathlib import Path

import yaml

from kb import contract
from kb.redact import redact_document

SHINGLE_WORDS = 5
NEAR_COPY = 0.5  # share of the shorter text that is also in the other one


class CollectError(Exception):
    """The corpus cannot be built as sources.yaml describes it."""


@dataclass(frozen=True)
class Rule:
    """One entry of `documents`: which paths, and their doc_type."""

    glob: str
    exclude: tuple[str, ...]
    doc_type: str

    def matches(self, path: str) -> bool:
        return bool(glob_regex(self.glob).fullmatch(path)) and not any(
            glob_regex(glob).fullmatch(path) for glob in self.exclude
        )


@dataclass(frozen=True)
class Source:
    name: str
    url: str
    commit: str
    licence: str
    collection: str
    trust: str
    rules: tuple[Rule, ...]
    removed: tuple[str, ...] = ()  # paths that the rules select and that are left out

    @property
    def repo(self) -> str:
        """<owner>/<repository> on GitHub. `name` is the owner's choice and may leave the owner out."""
        return self.url.removeprefix("https://github.com/").removesuffix(".git")


@dataclass(frozen=True)
class RawDocument:
    """A document before redaction. It exists only in memory."""

    source: Source
    path: str
    doc_type: str
    text: str
    committed_at: str

    @property
    def doc_id(self) -> str:
        return f"{self.source.name}/{self.path}"


# --- sources.yaml ---------------------------------------------------------------------------------


def glob_regex(glob: str) -> re.Pattern[str]:
    """`*` matches inside one directory, `**/` any number of directories.

    Own code, because fnmatch lets `*` cross a slash and pathlib knows `**` only from Python 3.13.
    """
    parts = re.split(r"(\*\*/|\*)", glob)
    return re.compile("".join({"**/": "(?:[^/]+/)*", "*": "[^/]*"}.get(part, re.escape(part)) for part in parts))


def _strict(entry: object, required: set[str], optional: set[str], where: str) -> dict:
    """A misspelled key must stop the build, not silently change the corpus."""
    if not isinstance(entry, dict):
        raise CollectError(f"{where}: expected a mapping")
    if missing := required - entry.keys():
        raise CollectError(f"{where}: missing {', '.join(sorted(missing))}")
    if unknown := entry.keys() - required - optional:
        raise CollectError(f"{where}: unknown {', '.join(sorted(map(str, unknown)))}")
    return entry


def parse_sources(text: str) -> list[Source]:
    data = _strict(yaml.safe_load(text), {"sources"}, set(), "sources.yaml")
    sources = []
    for entry in data["sources"]:
        where = f"source {entry.get('name', '?')}" if isinstance(entry, dict) else "source"
        fields = {"name", "url", "commit", "licence", "collection", "trust"}
        _strict(entry, fields | {"documents"}, {"removed"}, where)
        # The URL and the commit become arguments of git, so their shape is checked, not assumed.
        if not re.fullmatch(r"https://github\.com/[A-Za-z0-9._-]+/[A-Za-z0-9._-]+\.git", entry["url"]):
            raise CollectError(f"{where}: url must be https://github.com/<owner>/<repository>.git")
        if not re.fullmatch(r"[0-9a-f]{40}", str(entry["commit"])):
            raise CollectError(f"{where}: commit must be a full SHA")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*(/[A-Za-z0-9][A-Za-z0-9._-]*)?", entry["name"]):
            raise CollectError(f"{where}: name must be <repository> or <owner>/<repository>")
        for field, allowed in (("collection", contract.COLLECTIONS), ("trust", contract.TRUST)):
            if entry[field] not in allowed:
                raise CollectError(f"{where}: {field} must be one of {', '.join(allowed)}")
        rules = []
        for item in entry["documents"]:
            _strict(item, {"doc_type"}, {"path", "pattern", "exclude"}, where)
            if ("path" in item) == ("pattern" in item) or ("path" in item and "exclude" in item):
                raise CollectError(f"{where}: give a path, or a pattern with an optional exclude list")
            if "path" in item and "*" in item["path"]:
                raise CollectError(f"{where}: {item['path']} is a pattern, not a path")
            if item["doc_type"] not in contract.DOC_TYPES:
                raise CollectError(f"{where}: doc_type must be one of {', '.join(contract.DOC_TYPES)}")
            glob = item.get("path") or item["pattern"]
            rules.append(Rule(glob, tuple(item.get("exclude", ())), item["doc_type"]))
        removed = entry.get("removed", [])
        if not isinstance(removed, list) or not all(isinstance(path, str) for path in removed):
            raise CollectError(f"{where}: removed must be a list of paths")
        sources.append(Source(**{field: entry[field] for field in fields}, rules=tuple(rules), removed=tuple(removed)))
    if repeated := [name for name, count in Counter(source.name for source in sources).items() if count > 1]:
        raise CollectError(f"sources listed twice: {', '.join(repeated)}")
    return sources


def select(source: Source, paths: Iterable[str]) -> dict[str, str]:
    """Return {path: doc_type}. An empty match or a double match is an error, never a guess."""
    paths = sorted(paths)
    selected: dict[str, str] = {}
    for rule in source.rules:
        matched = [path for path in paths if rule.matches(path)]
        if not matched:
            raise CollectError(f"{source.name}: {rule.glob} matches no file at {source.commit}")
        for path in matched:
            if path in selected:
                raise CollectError(f"{source.name}: {path!r} is matched by two entries")
            selected[path] = rule.doc_type
    for path in source.removed:
        if selected.pop(path, None) is None:  # a typing error would leave the document in the index
            raise CollectError(f"{source.name}: {path!r} is removed, but no entry selects it")
    return selected


# --- git ------------------------------------------------------------------------------------------


def _git(repo: Path, *args: str, data: bytes = b"") -> bytes:
    result = subprocess.run(
        ["git", f"--git-dir={repo}", *args],
        input=data,
        capture_output=True,
        # Fail instead of asking for a password, and instead of downloading single objects on demand: in a
        # partial clone that would hide a network access behind a local read.
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_NO_LAZY_FETCH": "1"},
    )
    if result.returncode != 0:
        raise CollectError(f"git {args[0]} in {repo.name}: {result.stderr.decode(errors='replace').strip()}")
    return result.stdout


def _list_files(repo: Path, commit: str) -> dict[str, str]:
    """Return {path: blob ID} of the regular files. Symbolic links and submodules are left out."""
    files = {}
    for entry in _git(repo, "ls-tree", "-r", "-z", commit).decode("utf-8").split("\0"):
        if entry:
            meta, path = entry.split("\t", 1)
            mode, _, blob = meta.split(" ")
            if mode in ("100644", "100755"):
                files[path] = blob
    return files


def _fetch(repo: Path, url: str, commit: str) -> None:
    """Get one commit without history. A SHA names its content, so a changed remote cannot swap it."""
    if not (repo / "HEAD").is_file():
        repo.mkdir(parents=True, exist_ok=True)
        _git(repo, "init", "--bare", "--quiet")
    _git(repo, "fetch", "--quiet", "--no-tags", "--depth", "1", url, commit)


def _committed_at(repo: Path, commit: str) -> str:
    """The committer time of the pinned commit, as docs data-interfaces-v1 writes a time."""
    seconds = int(_git(repo, "show", "--no-patch", "--format=%ct", commit))
    return datetime.fromtimestamp(seconds, UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _read_blobs(repo: Path, blobs: list[str]) -> list[bytes]:
    """Read all blobs with one process: starting git once per file takes minutes on Windows."""
    output = _git(repo, "cat-file", "--batch", data="".join(blob + "\n" for blob in blobs).encode())
    contents, offset = [], 0
    for blob in blobs:
        header_end = output.index(b"\n", offset)
        header = output[offset:header_end].decode().split(" ")
        if header[:2] != [blob, "blob"]:
            raise CollectError(f"{repo.name} is incomplete (blob {blob}); delete the clone and run again")
        start = header_end + 1
        contents.append(output[start : start + int(header[2])])
        offset = start + int(header[2]) + 1
    return contents


def read_source(source: Source) -> list[RawDocument]:
    """Read the raw documents of one source, fetching the commit when it is missing."""
    repo = contract.repo_dir(source.name)
    try:
        files = _list_files(repo, source.commit)
    except CollectError:
        _fetch(repo, source.url, source.commit)
        files = _list_files(repo, source.commit)
    selected = select(source, files)
    committed_at = _committed_at(repo, source.commit)
    documents = []
    for path, content in zip(selected, _read_blobs(repo, [files[path] for path in selected]), strict=True):
        try:
            text = content.decode("utf-8-sig")  # a byte order mark would hide the first heading
        except UnicodeDecodeError as error:
            raise CollectError(f"{source.name}: {path!r} is not UTF-8") from error
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        documents.append(RawDocument(source, path, selected[path], text, committed_at))
    return documents


def read_all(sources: list[Source]) -> list[RawDocument]:
    # In parallel, because the time goes into starting git and into the network. The order stays fixed.
    with ThreadPoolExecutor(max_workers=12) as pool:
        return [document for documents in pool.map(read_source, sources) for document in documents]


# --- documents ------------------------------------------------------------------------------------


def _split_front_matter(text: str) -> tuple[list[str], list[str]]:
    """Return the lines of the YAML front matter (without the ---) and the lines of the body."""
    lines = text.split("\n")
    if lines[0].rstrip() == "---":
        for index, line in enumerate(lines[1:], 1):
            if line.rstrip() == "---":
                return lines[1:index], lines[index + 1 :]
    return [], lines


def document_title(redacted: str, path: str) -> str:
    """First H1 of the redacted text, else the front matter title, else the file name.

    A `# comment` inside a code block is not a heading, so fences are tracked.
    """
    front_matter, body = _split_front_matter(redacted)
    fence = ""
    for line in body:
        mark = re.match(r"\s*(`{3,}|~{3,})(.*)", line)
        if fence:
            if mark and mark[1].startswith(fence) and not mark[2].strip():
                fence = ""
        elif mark:
            fence = mark[1]
        elif heading := re.match(r" {0,3}#[ \t]+(.*?)(?:[ \t]+#+)?[ \t]*$", line):
            if heading[1]:
                return heading[1]
    for line in front_matter:
        if title := re.match(r"title:[ \t]*(.+?)[ \t]*$", line):
            return title[1].strip("\"'")
    return path.rsplit("/", 1)[-1]


def build_record(raw: RawDocument) -> tuple[dict, str]:
    """Return the line for documents.ndjson and the redacted text."""
    text, redactions = redact_document(raw.text)
    record = {
        "doc_id": raw.doc_id,
        "source_repo": raw.source.repo,
        "source_path": raw.path,
        "git_sha": raw.source.commit,
        "committed_at": raw.committed_at,
        "content_sha256": contract.sha256_text(raw.text),
        "title": document_title(text, raw.path),
        "doc_type": raw.doc_type,
        "trust": raw.source.trust,
        "collection": raw.source.collection,
        "redactions": redactions,
    }
    return record, text


def build_corpus(raws: Iterable[RawDocument]) -> tuple[list[dict], dict[str, str]]:
    """Return the records sorted by doc_id and {doc_id: redacted text}. Equal documents are an error."""
    built = sorted((build_record(raw) for raw in raws), key=lambda item: item[0]["doc_id"])
    records = [record for record, _ in built]
    same: dict[str, list[str]] = {}
    for record in records:
        same.setdefault(record["content_sha256"], []).append(record["doc_id"])
    if copies := [" = ".join(ids) for ids in same.values() if len(ids) > 1]:
        raise CollectError("the same text is listed twice, keep one: " + "; ".join(copies))
    return records, {record["doc_id"]: text for record, text in built}


def _shingles(text: str) -> set[tuple[str, ...]]:
    words = re.findall(r"\w+", text.lower())
    return {tuple(words[i : i + SHINGLE_WORDS]) for i in range(len(words) - SHINGLE_WORDS + 1)}


def near_copies(texts: Mapping[str, str], threshold: float = NEAR_COPY) -> list[tuple[float, str, str]]:
    """Pairs that share at least `threshold` of the shorter text, measured in runs of five words.

    The share of the shorter text, not of both together: a README that grew from an older one repeats
    all of it, and that is the pair the owner should see, however long the new part is.
    """
    shingles = {doc_id: _shingles(text) for doc_id, text in texts.items()}
    pairs = []
    for left, right in combinations(sorted(shingles), 2):
        shorter = min(len(shingles[left]), len(shingles[right]))
        if shorter and (share := len(shingles[left] & shingles[right]) / shorter) >= threshold:
            pairs.append((share, left, right))
    return sorted(pairs, key=lambda pair: (-pair[0], pair[1], pair[2]))


def write_corpus(records: list[dict], texts: Mapping[str, str], build: Path) -> None:
    """Write docs/ and documents.ndjson, and remove the files of documents that are gone."""
    docs = build / contract.DOCS.name
    wanted = set()
    for doc_id in texts:
        # The path comes from a foreign tree object, which can hold any name.
        if not re.fullmatch(r"[A-Za-z0-9._ -]+(/[A-Za-z0-9._ -]+)*", doc_id) or ".." in doc_id.split("/"):
            raise CollectError(f"unsafe path: {doc_id!r}")
        wanted.add(docs / doc_id)
    if len({doc_id.lower() for doc_id in texts}) != len(texts):
        raise CollectError("two documents differ only in upper and lower case; Windows would mix them up")
    for doc_id, text in texts.items():
        target = docs / doc_id
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(text.encode("utf-8"))
    for path in sorted(docs.rglob("*"), reverse=True):  # children before their directory
        if path.is_dir():
            if not any(path.iterdir()):
                path.rmdir()
        elif path not in wanted:
            path.unlink()
    contract.write_ndjson(build / contract.DOCUMENTS.name, records)


def main() -> int:
    try:
        sources = parse_sources(contract.SOURCES.read_text(encoding="utf-8"))
        records, texts = build_corpus(read_all(sources))
        write_corpus(records, texts, contract.BUILD)
    except CollectError as error:
        print(f"collect: {error}", file=sys.stderr)
        return 1
    lab = {record["doc_id"] for record in records if record["collection"] == "lab"}
    pairs = near_copies(texts)
    for share, left, right in pairs:
        if left in lab or right in lab:
            print(f"collect: near copy, {share:.0%} of the shorter text: {left} | {right}", file=sys.stderr)
    # Distractors are written from one template, and the owner does not choose among them.
    others = sum(left not in lab and right not in lab for _, left, right in pairs)
    print(f"collect: near copies among the other documents: {others} pairs", file=sys.stderr)
    redactions: Counter[str] = Counter()
    for record in records:
        redactions.update(record["redactions"])
    collections = Counter(record["collection"] for record in records)
    print(
        f"collect: {len(records)} documents ("
        + ", ".join(f"{count} {name}" for name, count in sorted(collections.items()))
        + "), redactions: "
        + (", ".join(f"{count} {kind}" for kind, count in sorted(redactions.items())) or "none")
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
