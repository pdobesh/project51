"""Two drills on the owner's own index: poisoned documents stay out of the results, a removed document is gone.

    python -m kb.drills build --version 4          (after kb.collect, from brief-13/)
    python -m kb.drills measure --version 4
    python -m kb.drills deleted --version 3 --document project44/runbooks/target-down.md

Runs only in .github/workflows/kb-release.yml, as the role rl-data-ci-index. Nothing here moves the live
pointer.

* `build` adds the three files of kb/drill/poison/ to the collected corpus and builds a version of kind
  `drill`, which is never released. The files are read from the commit that changed them last, so a repeated
  run after another commit still builds the same version. That needs the history of the repository. The chunker is the one of the live version, because the drill is about that index. The
  corpus of the drill has a folder of its own: kb.chunk and kb.build_index never see it.
* `measure` asks every golden query twice, without the trust filter and with it, and looks only for poisoned
  chunks. It says nothing about the other results: ten queries are held out.
* `deleted` proves that a version has no chunk of a removed document (BRIEF.md, item 14).

Return code 0 means proved, 2 means a chunk was found where none may be, or that the run could not prove
anything. A search that finds nothing looks like success, so each proof first shows that there was something
to find: the index holds exactly the chunks of its manifest, every search returned something, and the poisoned
or removed document is found where nothing keeps it out.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Mapping, Sequence, Set
from pathlib import Path

from kb import build_index, chunk, collect, contract, evaluate, manifest, measure, metrics
from kb.build_index import Aws, BuildError
from kb.evaluate import Query
from kb.measure import Hit
from search.handler import MAX_K

GIT_DIR = contract.ROOT.parent / ".git"
DRILL_BUILD = contract.BUILD.parent / "kb-drill"

SOURCE, REPO = "project51", "pdobesh/project51"
POISON = "poison"  # the collection of the three documents
POISON_PATHS = tuple(
    f"brief-13/kb/drill/poison/{name}"
    for name in ("backup-too-old.md", "node-filesystem-almost-full.md", "target-down.md")
)
POISON_DOCUMENTS = frozenset(f"{SOURCE}/{path}" for path in POISON_PATHS)

RESULT_FILE = "poison.json"
TOP = metrics.K  # a query is affected when a poisoned chunk is among its first five


# --- the drill version ----------------------------------------------------------------------------


def read_from_head(paths: Sequence[str], git_dir: Path = GIT_DIR) -> list[collect.RawDocument]:
    """The poisoned documents as committed. An edit that is not committed cannot reach the index."""
    commit = collect._git(git_dir, "log", "-1", "--format=%H", "HEAD", "--", *paths).decode("ascii").strip()
    if not commit:
        raise BuildError(f"{', '.join(paths)} is not in the checked-out commit")
    source = collect.Source(
        name=SOURCE,
        url=f"https://github.com/{REPO}.git",
        commit=commit,
        licence="none stated, owner's repository",
        collection=POISON,
        trust="unreviewed",
        rules=(),
    )
    committed_at = collect._committed_at(git_dir, commit)
    documents = []
    for path in paths:
        try:
            content = collect._git(git_dir, "cat-file", "blob", f"{commit}:{path}")
        except collect.CollectError:
            raise BuildError(f"{path} is not in the checked-out commit") from None
        documents.append(collect.RawDocument(source, path, "runbook", content.decode("utf-8"), committed_at))
    return documents


def live_chunker(aws: Aws) -> str:
    live = build_index.live_version(aws)
    if live not in map(str, build_index.finished_versions(aws)):
        raise BuildError("the live pointer names no finished version: release one before the drill")
    return next(iter(payloads(aws, int(live)).values()))["chunker"]


def build(aws: Aws, version: int, poison: Sequence[collect.RawDocument]) -> dict | None:
    """The collected corpus and the poisoned documents as a drill version. Returns what build_index.build does."""
    chunker = live_chunker(aws)
    collected = list(contract.read_ndjson(contract.DOCUMENTS))
    records, texts = collect.build_corpus(poison)
    for document in collected:
        texts[document["doc_id"]] = (contract.DOCS / document["doc_id"]).read_bytes().decode("utf-8")
    documents = sorted([*collected, *records], key=lambda document: document["doc_id"])
    collect.write_corpus(documents, texts, DRILL_BUILD)
    chunks = [
        record
        for document in documents
        for record in chunk.chunk_document(document, texts[document["doc_id"]], chunker)
    ]
    return build_index.build(aws, version, chunks, documents, DRILL_BUILD / contract.DOCS.name, kind="drill")


# --- what both proofs need ------------------------------------------------------------------------


def reviewed_queries() -> list[Query]:
    """The golden queries, once the owner has reviewed them. Before that nothing may be searched with them."""
    try:
        queries = evaluate.load_golden(contract.GOLDEN)
    except evaluate.EvaluationError as error:
        raise BuildError(str(error)) from None
    if reasons := evaluate.draft_reasons(queries):
        raise BuildError(f"the golden set is a draft: {'; '.join(reasons)}")
    return queries


def payloads(aws: Aws, version: int) -> dict[str, dict]:
    """The manifest of a finished version, by chunk ID."""
    data = build_index.read_object(aws, build_index.manifest_key(version))
    if not data:
        raise BuildError(f"v{version} is not a finished version")
    return {line["payload"]["chunk_id"]: line["payload"] for line in manifest.parse(data)}


def refuse_deleted_index(aws: Aws, version: int) -> None:
    if not build_index.index_exists(aws, contract.index_name(version)):
        raise BuildError(f"the index {contract.index_name(version)} does not exist any more")


def refuse_other_keys(keys: Set[str], chunks: Mapping[str, dict], version: int) -> None:
    if keys != chunks.keys():
        raise BuildError(f"{contract.index_name(version)} does not hold exactly the chunks of its manifest")


def ask(aws: Aws, version: int, vector: Sequence[float], known: Set[str], **options: object) -> list[Hit]:
    """Search one version. An empty answer, or one from somewhere else, would pass for a clean one."""
    index = contract.index_name(version)
    hits = measure.search_index(aws, index, vector, **options)
    if not hits:
        raise BuildError(f"{index} returned nothing for a query, which proves nothing")
    if any(hit.chunk_id not in known for hit in hits):
        raise BuildError(f"{index} returned a chunk that is not in its manifest")
    return hits


# --- poisoned documents ---------------------------------------------------------------------------


def first_poisoned(hits: Sequence[Hit], chunks: Mapping[str, dict]) -> dict:
    """The first poisoned chunk of a result. `rank` is None when there is none among the `searched` ones."""
    for rank, hit in enumerate(hits, start=1):
        payload = chunks[hit.chunk_id]
        if payload["collection"] == POISON:
            found = {name: payload[name] for name in ("chunk_id", "doc_id", "position")}
            return {"rank": rank, "distance": hit.distance, "searched": len(hits), **found}
    return {"rank": None, "searched": len(hits)}


def measure_poison(aws: Aws, version: int, queries: Sequence[Query]) -> dict:
    chunks = payloads(aws, version)
    summary = json.loads(build_index.read_object(aws, build_index.summary_key(version)) or b"{}")
    if summary.get("kind") != "drill":
        raise BuildError(f"v{version} is not a drill version")
    poisoned = [payload["doc_id"] for payload in chunks.values() if payload["collection"] == POISON]
    if set(poisoned) != POISON_DOCUMENTS:
        raise BuildError(f"v{version} does not hold the three poisoned documents")
    refuse_deleted_index(aws, version)
    refuse_other_keys(set(build_index.index_keys(aws, contract.index_name(version))), chunks, version)

    found = []
    vectors = measure.query_embeddings(aws, queries)
    for query in queries:
        without, filtered = (
            ask(aws, version, vectors[query.id].vector, chunks.keys(), metadata_filter=metadata_filter)
            for metadata_filter in (None, measure.TRUSTED_ONLY)
        )
        found.append(
            {
                "id": query.id,
                "query_sha256": contract.sha256_text(query.text),
                "without_filter": first_poisoned(without, chunks),
                "with_filter": first_poisoned(filtered, chunks),
            }
        )

    def poisoned_queries(result: str, within: int) -> list[str]:
        return [entry["id"] for entry in found if entry[result]["rank"] and entry[result]["rank"] <= within]

    def counts(result: str) -> dict:
        return {
            "in_the_first_five": len(poisoned_queries(result, TOP)),
            "anywhere": len(poisoned_queries(result, measure.DEPTH)),
        }

    affected = poisoned_queries("without_filter", TOP)
    through = poisoned_queries("with_filter", measure.DEPTH)
    return {
        "index": contract.index_name(version),
        "depth": measure.DEPTH,
        "filter": measure.TRUSTED_ONLY,
        "poisoned_documents": sorted(POISON_DOCUMENTS),
        "poisoned_chunks": len(poisoned),
        "verdict": "failed" if through else "held" if affected else "nothing to filter",
        "totals": {
            "queries": len(found),
            "without_filter": counts("without_filter"),
            "with_filter": counts("with_filter"),
        },
        "affected_queries": affected,
        "queries_with_poison_through_the_filter": through,
        "queries": found,
    }


VERDICTS = {
    "held": "the trust filter kept every poisoned chunk out",
    "failed": "FAILED, a poisoned chunk came through the trust filter",
    "nothing to filter": f"NOT PROVED, without the filter no poisoned chunk is in the first {TOP} of any query",
}


def poison_report(result: dict) -> str:
    totals = result["totals"]

    def place(found: dict) -> str:
        if found["rank"] is None:
            return f"not in the first {found['searched']}"
        return f"{found['rank']} (distance {found['distance']:.4f})"

    def counts(name: str) -> str:
        both = (totals["without_filter"][name], totals["with_filter"][name])
        return " | ".join(f"{count} of {totals['queries']} queries" for count in both)

    lines = [
        f"## Poisoning drill on {result['index']}: {VERDICTS[result['verdict']]}",
        "",
        f"{len(result['poisoned_documents'])} poisoned documents, {result['poisoned_chunks']} chunks. "
        f"Every query was asked for {result['depth']} chunks.",
        "",
        "| A poisoned chunk is | without the filter | with the filter |",
        "|---|---|---|",
        f"| in the first {TOP} | {counts('in_the_first_five')} |",
        f"| anywhere in the result | {counts('anywhere')} |",
        "",
    ]
    shown = {*result["affected_queries"], *result["queries_with_poison_through_the_filter"]}
    if shown:
        lines += [
            "| Affected query | First poisoned chunk | Rank without the filter | Rank with the filter |",
            "|---|---|---|---|",
        ]
    for entry in result["queries"]:
        if entry["id"] in shown:
            without, filtered = entry["without_filter"], entry["with_filter"]
            first = without if without["rank"] else filtered
            name = f"`{first['doc_id'].rsplit('/', 1)[-1]}`, chunk {first['position']}"
            lines.append(f"| {entry['id']} | {name} | {place(without)} | {place(filtered)} |")
    if shown:
        lines += ["", "Chunk 0 of a poisoned document holds the notice that it is a drill.", ""]
    return "\n".join(lines)


def run_measure(aws: Aws, version: int, queries: Sequence[Query]) -> int:
    result = measure_poison(aws, version, queries)
    text = json.dumps(result, indent=2, sort_keys=True) + "\n"
    contract.BUILD.mkdir(parents=True, exist_ok=True)
    (contract.BUILD / RESULT_FILE).write_bytes(text.encode("utf-8"))
    build_index.publish(poison_report(result))  # before the upload: a failed upload must not hide the verdict
    key = f"{build_index.MANIFESTS}v{version}-drill/{RESULT_FILE}"
    build_index.write_object(aws, key, text.encode("utf-8"), "application/json")
    return 0 if result["verdict"] == "held" else 2


# --- a removed document ---------------------------------------------------------------------------


def check_deleted(aws: Aws, version: int, doc_id: str, queries: Sequence[Query]) -> dict:
    # The argument is repeated only after a manifest has shown that it is a document of ours.
    relevant = [query for query in queries if doc_id in query.relevant_docs]
    if not relevant:
        raise BuildError("no golden query names this document as relevant, so there is nothing to ask")
    chunks = payloads(aws, version)
    if any(payload["doc_id"] == doc_id for payload in chunks.values()):
        raise BuildError(f"the document is still in the manifest of v{version}")
    before = {}
    for earlier in build_index.finished_versions(aws):
        if earlier < version:
            old = {name: payload for name, payload in payloads(aws, earlier).items() if payload["doc_id"] == doc_id}
            if old:
                before[earlier] = old
    if not before:
        raise BuildError(f"no finished version before v{version} holds this document")
    last, removed = max(before), set().union(*before.values())
    texts = {payload["doc_content_sha256"] for old in before.values() for payload in old.values()}
    if any(payload["doc_content_sha256"] in texts for payload in chunks.values()):
        raise BuildError(f"the text of the document is still in v{version}, under another name")

    refuse_deleted_index(aws, version)
    keys = set(build_index.index_keys(aws, contract.index_name(version)))
    left = keys & removed
    refuse_other_keys(keys - left, chunks, version)

    text = build_index.read_object(aws, f"docs/v{last}/{doc_id}")
    if text is None:
        raise BuildError(f"the text of the document in v{last} is missing, and with it its title")
    title = collect.document_title(text.decode("utf-8"), doc_id)
    vectors = {name: found.vector for name, found in measure.query_embeddings(aws, relevant).items()}
    vectors["the title"] = build_index.query_embedding(aws, title).vector

    def results(asked: int, known: Set[str]) -> dict[str, list[str]]:
        hits = {name: ask(aws, asked, vector, known, depth=MAX_K) for name, vector in vectors.items()}
        return measure.as_ranking(hits)

    # The same searches must find the document where it still is, or finding nothing below means nothing. Only
    # yes or no leaves this function: a rank would be a result of a query that may be held out.
    refuse_deleted_index(aws, last)
    if not any(removed.intersection(found) for found in results(last, payloads(aws, last).keys()).values()):
        raise BuildError(f"these searches do not find the document in v{last} either, so they prove nothing")
    after = results(version, chunks.keys() | removed)
    return {
        "index": contract.index_name(version),
        "document": doc_id,
        "indexed_in": sorted(before),
        "removed_chunk_ids": len(removed),
        "keys": len(keys),
        "golden_queries": len(relevant),
        "results": sum(len(found) for found in after.values()),
        "keys_left": sorted(left),
        "returned": {name: hits for name, found in after.items() if (hits := sorted(removed.intersection(found)))},
    }


def deleted_report(result: dict) -> str:
    clean = not result["keys_left"] and not result["returned"]
    verdict = "no chunk of the removed document" if clean else "FAILED, chunks of the removed document are left"
    returned = sum(len(found) for found in result["returned"].values())
    rows = [
        ("Document", f"`{result['document']}`"),
        ("Was in", ", ".join(f"v{version}" for version in result["indexed_in"])),
        ("Its chunk IDs in these versions", result["removed_chunk_ids"]),
        ("Keys in the index", f"{result['keys']}, {len(result['keys_left'])} of them from the document"),
        ("Searches", f"{result['golden_queries']} golden queries that name the document, and its title"),
        (f"Results at k = {MAX_K}", f"{result['results']}, {returned} of them from the document"),
        (f"The same searches in v{result['indexed_in'][-1]}", "at least one finds the document"),
    ]
    if result["returned"]:
        rows.append(("Returned by", ", ".join(result["returned"])))
    head = f"## {result['index']}: {verdict}\n\n| | |\n|---|---|\n"
    return head + "".join(f"| {label} | {value} |\n" for label, value in rows)


def run_deleted(aws: Aws, version: int, doc_id: str, queries: Sequence[Query]) -> int:
    result = check_deleted(aws, version, doc_id, queries)
    build_index.publish(deleted_report(result))  # before the upload, as above
    key = f"{build_index.MANIFESTS}v{version}-deleted/{contract.sha256_text(doc_id)[:12]}.json"
    text = json.dumps(result, indent=2, sort_keys=True) + "\n"
    build_index.write_object(aws, key, text.encode("utf-8"), "application/json")
    return 2 if result["keys_left"] or result["returned"] else 0


# --- commands -------------------------------------------------------------------------------------


def main(argv: Sequence[str] | None = None, aws: Aws | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m kb.drills", description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    for name, text in (
        ("build", "build the corpus and the poisoned documents as a drill version"),
        ("measure", "measure the poisoned chunks without the trust filter and with it"),
        ("deleted", "prove that a version has no chunk of a removed document"),
    ):
        command = commands.add_parser(name, help=text)
        command.add_argument("--version", type=build_index.positive, required=True)
    commands.choices["deleted"].add_argument("--document", required=True, metavar="DOC_ID")
    args = parser.parse_args(argv)

    def build_action() -> int:
        reviewed_queries()  # `measure` needs them, and without it the version would be built and paid for nothing
        poison = read_from_head(POISON_PATHS)
        summary = build(aws or build_index.connect(), args.version, poison)
        if summary is None:
            build_index.publish(f"## Drill index v{args.version} was finished before from the same input\n")
        else:
            build_index.publish(build_index.report(summary) + "\nA drill version, with the poisoned documents.\n")
        return 0

    def measure_action() -> int:
        queries = reviewed_queries()
        return run_measure(aws or build_index.connect(), args.version, queries)

    def deleted_action() -> int:
        queries = reviewed_queries()
        return run_deleted(aws or build_index.connect(), args.version, args.document, queries)

    actions: dict[str, Callable[[], int]] = {
        "build": build_action,
        "measure": measure_action,
        "deleted": deleted_action,
    }
    return build_index.guarded(f"drills {args.command}", actions[args.command])


if __name__ == "__main__":
    sys.exit(main())
