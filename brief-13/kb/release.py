"""Measure an index version, decide whether it may be released, and release it.

    python -m kb.release measure --version 3    (after kb.build_index --version 3, from brief-13/)
    python -m kb.release switch --version 3
    python -m kb.release status --version 3     (after a switch that failed or was stopped; changes nothing)

They run only in .github/workflows/kb-release.yml, as the role rl-data-ci-index: `measure` in the job `index`,
`switch` in the job `switch`. The owner approves each job, the second one with the numbers of the first. The jobs
share no disk, so `switch` believes only the record in the documents bucket (PLAN.md, D13 and D16).

The live version that a new one is compared with must be in the release history: released, or live before a
release. Otherwise a version that was made live by mistake would become the measure of the next one, and the
cleanup would delete the last good one. Before the
first release there is no history, and then only a version that was built and never measured may be live.

`measure` changes nothing that is live:

1. Ask the new index and the live one for every golden query. Only the tuning queries are scored.
2. Build the same input a second time, with fresh embeddings, in a temporary index. The difference in hits is
   the tolerance (D6). That index is deleted in every case.
3. Compare the hits of the queries whose relevant documents are in both versions (D7).
4. Write the record, report.json last, also when the gate failed. Then exit with code 2 if it failed.

`switch` is written so that a version that was not tested does not stay live:

1. Check the record against the bucket, the index and the live pointer.
2. Ask the search function before the change. The role may not read the switch /rl/data/kb/enabled, and the
   function says `kb disabled` for a switch that is off and for a pointer without a version alike:
   * With a live version, only that version is the right answer. `disabled` means that the switch is off, a test
     after the change could not succeed, and nothing is changed.
   * Without one, `disabled` is the right answer and says only that the function runs. If the switch is off,
     that shows after the change, and the pointer goes back to `none`, where it was.
3. Write the pointer, ask until the new version answers, and write released.json. If any of the three fails, the
   old pointer value is put back.
4. Delete old indexes (D12). It comes last, because until then the way back must stay open. The release is
   complete by then, so a problem here is a warning and not a failure.

report.json, next to the other files of the record (kb/measure.py):

    version, index, golden_sha256, manifest_sha256
    evaluation   what kb.evaluate returned for the tuning queries, with the arm `s3_vectors`
    gate         passed, reasons
                 compared_with   the live version, or null when there was none
                 hits            of `new`, `live` (or null) and `twin`, each out of the queries in `compared`
                 tolerance       a number of queries
                 compared        IDs of the tuning queries with all their documents in each version asked
                 neighbours      `missed` places of the exact first ten, `of` how many, and how many are `allowed`
                                 (kb/replay.py); null when the record could not be read
                 left_out        the other tuning queries, each with the documents that are missing somewhere

released.json is written by `switch` only and never replaced: version, previous_version (or null), released_at,
seconds. These files are the release history: `previous_version` is what was live before, not the number minus 1.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import yaml

from kb import build_index, contract, evaluate, manifest, measure, metrics
from kb.build_index import Aws, BuildError
from kb.evaluate import Query

ARM = "s3_vectors"
CONTENT_TYPES = {".ndjson": "application/x-ndjson", ".json": "application/json", ".f32": "application/octet-stream"}

NO_VERSION = "none"  # the pointer before the first release, as Terraform sets it
FUNCTION = "rl-data-fn-kb-search"
SMOKE_TEST = {"query": "release check: does the search answer", "k": 1}
TRIES = 30  # one per second
DEADLINE = 90.0  # seconds for all tries: one call can hang for 3 minutes, and the job has to outlive two rounds
REASONS_SHOWN = 10


@dataclass(frozen=True)
class Asked:
    """What one index answered. `chunks` is the payload of its manifest by chunk ID, `hits` a list by query ID."""

    index: str
    chunks: Mapping[str, Mapping]
    hits: Mapping[str, Sequence[measure.Hit]]

    def documents(self) -> set[str]:
        return {chunk["doc_id"] for chunk in self.chunks.values()}

    def ranked(self, query: Query) -> list[Mapping]:
        found = [self.chunks[hit.chunk_id] for hit in self.hits[query.id]]
        return metrics.without_ignored(found, query.ignore_docs)

    def count(self, queries: Sequence[Query]) -> int:
        return sum(metrics.hit(self.ranked(query), query.relevant_docs) for query in queries)


@dataclass
class Cleanup:
    deleted: list[str] = field(default_factory=list)
    left: dict[str, str] = field(default_factory=dict)  # index name: why it was not deleted
    problem: str | None = None


def to_json(value: object) -> bytes:
    return (json.dumps(value, indent=2, sort_keys=True) + "\n").encode("utf-8")


def reason(error: BaseException) -> str:
    return str(error) if isinstance(error, BuildError) else contract.error_code(error)


def released_key(version: int) -> str:
    return measure.release_prefix(version) + measure.RELEASED_FILE


def kind_of(aws: Aws, version: int) -> str | None:
    summary = build_index.read_object(aws, build_index.summary_key(version))
    return json.loads(summary).get("kind") if summary else None


def pointed_at(pointer: str) -> int | None:
    """The version that the live pointer names, or None. Any other text stops the run."""
    if pointer == NO_VERSION:
        return None
    if not re.fullmatch(r"[1-9][0-9]{0,5}", pointer):
        raise BuildError(f"the live pointer holds neither a version nor `{NO_VERSION}`")
    return int(pointer)


def named(version: int | None) -> str:
    return f"v{version}" if version else "no version"


def unrecorded(version: int) -> BuildError:
    """Set by hand, or by a `switch` that was killed half way: nothing says that the search answered from it."""
    return BuildError(f"v{version} is live, but not recorded as released: set the pointer to the version before it")


# --- measure --------------------------------------------------------------------------------------


def payloads(events: Sequence[Mapping]) -> dict[str, Mapping]:
    return {event["payload"]["chunk_id"]: event["payload"] for event in events}


def ask(
    aws: Aws,
    index: str,
    chunks: Mapping[str, Mapping],
    queries: Sequence[Query],
    vectors: Mapping[str, Sequence[float]],
) -> Asked:
    hits = {query.id: measure.search_index(aws, index, vectors[query.id]) for query in queries}
    if any(hit.chunk_id not in chunks for found in hits.values() for hit in found):
        raise BuildError(f"{index} returned a chunk that its manifest does not name")
    return Asked(index, chunks, hits)


def ask_twin(aws: Aws, chunks: Sequence[dict], by_id: Mapping[str, Mapping], queries: Sequence[Query]) -> Asked:
    """The same input built and asked once more, nothing from the cache. The index is gone afterwards."""
    index = measure.temporary_index("twin")
    try:
        embeddings = [build_index.embedding(aws, chunk, use_cache=False) for chunk in chunks]
        build_index.write_index(aws, index, chunks, embeddings)  # deletes what an earlier run left behind
        vectors = measure.query_embeddings(aws, queries, use_cache=False)
        return ask(aws, index, by_id, queries, {name: found.vector for name, found in vectors.items()})
    finally:
        if build_index.index_exists(aws, index):
            delete_index(aws, index)


def delete_index(aws: Aws, name: str) -> None:
    build_index.patiently(aws, lambda: aws.vectors.delete_index(vectorBucketName=aws.vector_bucket, indexName=name))


def flaws(asked: Asked, queries: Sequence[Query]) -> list[str]:
    """Reasons not to believe the lists of one index, whatever they hit."""
    unreviewed = [
        query.id
        for query in queries
        if any(asked.chunks[hit.chunk_id]["trust"] != contract.TRUSTED for hit in asked.hits[query.id])
    ]
    trusted = [chunk for chunk in asked.chunks.values() if chunk["trust"] == contract.TRUSTED]
    # The chunks of an ignored document take places in the list. Too few others would count as a miss.
    short = [
        query.id
        for query in queries
        if len(asked.ranked(query)) < min(metrics.DEPTH, len(metrics.without_ignored(trusted, query.ignore_docs)))
    ]
    found = []
    if unreviewed:
        found.append(f"{asked.index} returned chunks that are not reviewed, for {', '.join(unreviewed)}")
    if short:
        found.append(f"{asked.index} returned too few chunks besides the ignored documents, for {', '.join(short)}")
    return found


def decide(queries: Sequence[Query], new: Asked, live: Asked | None, twin: Asked, compared_with: int | None) -> dict:
    """The gate of D6 and D7, without the check of the record."""
    everywhere = new.documents() & live.documents() if live else new.documents()
    tuning = [query for query in queries if query.split != "held_out"]
    compared = [query for query in tuning if set(query.relevant_docs) <= everywhere]
    hits = {"new": new.count(compared), "live": live.count(compared) if live else None, "twin": twin.count(compared)}
    tolerance = abs(hits["new"] - hits["twin"])
    reasons = [text for asked in (new, live, twin) if asked for text in flaws(asked, queries)]
    if not compared:
        reasons.append("there is no query left to compare")
    if live and hits["new"] < hits["live"] - tolerance:
        reasons.append(
            f"the new version has {hits['new']} hits, the live one {hits['live']}, and the tolerance is {tolerance}"
        )
    return {
        "passed": not reasons,
        "reasons": reasons,
        "compared_with": compared_with,
        "hits": hits,
        "tolerance": tolerance,
        "compared": [query.id for query in compared],
        "left_out": [
            {"id": query.id, "documents": sorted(set(query.relevant_docs) - everywhere)}
            for query in tuning
            if query not in compared
        ],
    }


def replayed(files: Mapping[str, bytes]) -> tuple[list[str], dict | None]:
    """The problems of the record, and how many exact neighbours the search missed."""
    # Imported here: the replay is needed only for this, and `switch` does without it.
    from kb.replay import missed_neighbours, record_problems

    return record_problems(files), missed_neighbours(files)


def history(aws: Aws) -> dict[int, int | None]:
    """Every released version with the one that was live before it."""
    found = {}
    for version in build_index.finished_versions(aws):
        if data := build_index.read_object(aws, released_key(version)):
            found[version] = json.loads(data)["previous_version"]
    return found


def in_history(version: int, released: Mapping[int, int | None]) -> bool:
    return version in released or version in released.values()


def live_index(aws: Aws, version: int) -> dict[str, Mapping]:
    """The chunks of the live version. A drill or an unreleased version is refused: the next release would call
    it `previous`."""
    data = build_index.read_object(aws, build_index.manifest_key(version))
    if data is None:
        raise BuildError(f"the live pointer is at v{version}, which has no manifest")
    if kind_of(aws, version) != "release":
        raise BuildError(f"the live pointer is at v{version}, which is not a release: set the pointer back first")
    released = history(aws)
    # Before the first release the owner sets the pointer to a version that was only built. One with a report was
    # measured to be released: it is live only because its switch was killed.
    measured = build_index.read_object(aws, measure.release_prefix(version) + measure.REPORT_FILE) is not None
    if (released or measured) and not in_history(version, released):
        raise BuildError(f"the live pointer is at v{version}, which was never released: set the pointer back first")
    return payloads(manifest.parse(data))


def measure_version(
    aws: Aws, version: int, chunks: Sequence[dict], documents: Sequence[dict], golden: bytes, folder: Path
) -> dict | None:
    """Write the record into `folder` and the bucket and return its report, or None when v<n> was released before."""
    golden = golden.replace(b"\r\n", b"\n")
    queries = evaluate.parse_golden(yaml.safe_load(golden))
    if reasons := evaluate.draft_reasons(queries):
        raise BuildError(f"the golden set is still a draft: {'; '.join(reasons)}")
    planned = build_index.plan(chunks, documents, version)
    built = build_index.read_object(aws, build_index.manifest_key(version))
    if built is None:
        raise BuildError(f"v{version} has no manifest: build it first")
    if not manifest.same_input(manifest.parse(built), planned):
        raise BuildError(f"the local chunks are not the input that v{version} was built from")
    if kind_of(aws, version) != "release":
        raise BuildError(f"v{version} is not of the kind `release`")
    if build_index.read_object(aws, released_key(version)) is not None:
        return None
    compared_with = pointed_at(build_index.live_version(aws))
    if compared_with == version:
        raise unrecorded(version)

    by_id = payloads(planned)
    vectors = {name: found.vector for name, found in measure.query_embeddings(aws, queries).items()}
    new = ask(aws, contract.index_name(version), by_id, queries, vectors)
    live = None
    if compared_with:
        live = ask(aws, contract.index_name(compared_with), live_index(aws, compared_with), queries, vectors)
    # A deleted document stays in the golden set. Its queries are listed in the report and not counted.
    gone = {doc for query in queries for doc in query.relevant_docs} - new.documents()
    evaluation = evaluate.evaluate(chunks, queries, {ARM: measure.as_ranking(new.hits)}, exclude_docs=sorted(gone))
    gate = decide(queries, new, live, ask_twin(aws, chunks, by_id, queries), compared_with)

    chunk_vectors = [build_index.embedding(aws, chunk).vector for chunk in chunks]  # from the cache, as the build did
    files = {
        measure.MANIFEST_FILE: built,
        measure.SUMMARY_FILE: build_index.read_object(aws, build_index.summary_key(version)) or b"",
        measure.CHUNK_VECTORS_FILE: measure.pack_vectors(chunk_vectors),
        measure.QUERY_VECTORS_FILE: measure.pack_vectors([vectors[query.id] for query in queries]),
        measure.RESULTS_FILE: to_json(measure.recorded_results(new.index, queries, new.hits)),
    }
    problems, gate["neighbours"] = replayed(files)
    gate["reasons"] += problems
    gate["passed"] = not gate["reasons"]
    report = {
        "version": version,
        "index": new.index,
        "golden_sha256": hashlib.sha256(golden).hexdigest(),
        "manifest_sha256": hashlib.sha256(built).hexdigest(),
        "evaluation": evaluation,
        "gate": gate,
    }
    write_record(aws, version, {**files, measure.REPORT_FILE: to_json(report)}, folder)
    return report


def write_record(aws: Aws, version: int, files: Mapping[str, bytes], folder: Path) -> None:
    """The report goes last: `switch` reads only the report, so a record with one is complete."""
    target = measure.release_folder(version, folder)
    target.mkdir(parents=True, exist_ok=True)
    for name in measure.RELEASE_FILES:
        (target / name).write_bytes(files[name])
    for name in measure.RELEASE_FILES:
        key = measure.release_prefix(version) + name
        build_index.write_object(aws, key, files[name], CONTENT_TYPES[Path(name).suffix])


def measured_page(report: dict) -> str:
    """What the owner reads before the second approval."""
    gate, version, live = report["gate"], report["version"], report["gate"]["compared_with"]
    total = len(gate["compared"])

    def share(hits: int | None) -> str:
        if hits is None:
            return "none, so there is nothing to compare with"
        if not total:
            return "no query to count"
        low, high = metrics.clopper_pearson(hits, total)
        return f"{hits} of {total} ({low * 100:.0f} to {high * 100:.0f} %)"

    lines = [f"## Index v{version}: the gate {'passed' if gate['passed'] else 'FAILED'}", ""]
    if gate["passed"]:
        place = f"in place of v{live}" if live else "(no version is live now)"
        lines.append(f"Nothing is released yet. Approving the job `switch` makes v{version} live {place}.")
    else:
        lines += [f"v{version} must not be released:", "", *(f"- {text}" for text in gate["reasons"][:REASONS_SHOWN])]
        if (more := len(gate["reasons"]) - REASONS_SHOWN) > 0:
            lines.append(f"- and {more} more, see {measure.REPORT_FILE}")
    lines += [
        "",
        "| Index | Queries with a relevant chunk among the first five |",
        "|---|---|",
        f"| New, v{version} | {share(gate['hits']['new'])} |",
        f"| Live{f', v{live}' if live else ''} | {share(gate['hits']['live'])} |",
        f"| v{version} built a second time | {share(gate['hits']['twin'])} |",
        "",
        "In brackets: exact 95 percent interval (Clopper-Pearson). Tuning queries only.",
        "",
        f"Tolerance: {gate['tolerance']}. It is the difference between the two builds of the same input.",
    ]
    if gate["tolerance"] == 0:
        lines.append("With 0 the gate forgives nothing: one hit less than the live version fails.")
    if found := gate["neighbours"]:
        names = f": {', '.join(found['missed'])}" if found["missed"] else ""
        lines += ["", f"The search missed {len(found['missed'])} of {found['of']} exact neighbours, "
                  f"{found['allowed']} are allowed{names}."]  # fmt: skip
    lines.append("")
    if gate["left_out"]:
        names = "; ".join(f"{query['id']} ({', '.join(query['documents'])})" for query in gate["left_out"])
        lines.append(f"Not compared, because a relevant document is not in every version: {names}.")
    else:
        lines.append("No tuning query was left out of the comparison.")
    return "\n".join(lines) + f"\n\n### All numbers of v{version}\n\n" + evaluate.to_markdown(report["evaluation"])


# --- switch ---------------------------------------------------------------------------------------


def check_record(aws: Aws, version: int, live: int | None) -> None:
    """Refuse a version that the gate did not pass, or that is not what the gate saw."""
    data = build_index.read_object(aws, measure.release_prefix(version) + measure.REPORT_FILE)
    if data is None:
        raise BuildError(f"v{version} has no record: measure it first")
    report = json.loads(data)
    if report["version"] != version or report["gate"]["passed"] is not True:
        raise BuildError(f"v{version} did not pass the gate")
    if kind_of(aws, version) != "release":
        raise BuildError(f"v{version} is not of the kind `release`")
    built = build_index.read_object(aws, build_index.manifest_key(version)) or b""
    if hashlib.sha256(built).hexdigest() != report["manifest_sha256"]:
        raise BuildError(f"the manifest of v{version} is not the one that was measured")
    if not build_index.index_exists(aws, contract.index_name(version)):
        raise BuildError(f"the index of v{version} does not exist")
    if live == version:
        raise unrecorded(version)
    if live != report["gate"]["compared_with"]:
        raise BuildError(
            f"the gate compared v{version} with {named(report['gate']['compared_with'])}, "
            f"but the live pointer names {named(live)}: measure again"
        )


def search_state(aws: Aws) -> str:
    """What the search function answers now, in words that are safe to print: `v3`, `disabled` or a problem."""
    try:
        reply = aws.functions.invoke(FunctionName=FUNCTION, Payload=json.dumps(SMOKE_TEST).encode("utf-8"))
        answer = json.loads(reply["Payload"].read())
        if "FunctionError" in reply:
            return "a crash of the function"
        if answer["status"] == "ok":
            return f"v{int(answer['index_version'])}" + ("" if answer["results"] else " without a result")
        if answer["status"] == "disabled":
            return "disabled"
        code = str(answer["message"])
        return f"error {code}" if re.fullmatch(r"[A-Za-z]{1,64}", code) else "an error"
    except Exception as error:
        return contract.error_code(error)


def wait_for(aws: Aws, expected: str) -> None:
    started, tries = time.monotonic(), 0
    while tries < TRIES and (not tries or time.monotonic() - started < DEADLINE):
        if tries:
            aws.sleep(1.0)
        tries += 1
        if (answer := search_state(aws)) == expected:
            return
    hint = ", so /rl/data/kb/enabled is probably off (only the owner can set it)" if answer == "disabled" else ""
    raise BuildError(f"the search did not answer `{expected}` in {tries} tries, but at last `{answer}`{hint}")


def write_pointer(aws: Aws, value: str) -> None:
    aws.ssm.put_parameter(Name=build_index.POINTER, Value=value, Overwrite=True)


def put_back(aws: Aws, version: int, live: int | None) -> str:
    """Undo the switch and say what is live now, from what the pointer holds and not from what was written."""
    before = str(live or NO_VERSION)
    try:
        if build_index.live_version(aws) == str(version):  # else it never changed, or a person has set it since
            build_index.patiently(aws, lambda: write_pointer(aws, before))
        now = pointed_at(build_index.live_version(aws))
    except Exception as error:
        return f"UNKNOWN which version is live ({reason(error)}): set the pointer to `{before}` by hand"
    if now == version:
        return f"v{version} is STILL LIVE: set the pointer to `{before}` by hand"
    return f"live now: {named(now)}"


def write_history(aws: Aws, version: int, body: bytes) -> None:
    """A write whose answer was lost has happened. Taking the version back then would make the history wrong."""
    key = released_key(version)
    try:
        build_index.write_object(aws, key, body, "application/json", IfNoneMatch="*")
    except Exception:
        if build_index.patiently(aws, lambda: build_index.read_object(aws, key)) != body:
            raise


def release(aws: Aws, version: int, live: int | None) -> dict:
    """Switch from `live` to `version`, or leave everything as it was."""
    check_record(aws, version, live)
    try:
        wait_for(aws, named(live) if live else "disabled")
    except BuildError as error:
        raise BuildError(f"nothing was changed, live is still {named(live)}: {error}") from None

    started = time.monotonic()  # before the write, so that the number never looks better than it is
    try:
        write_pointer(aws, str(version))
        wait_for(aws, named(version))
        released = {
            "version": version,
            "previous_version": live,
            "seconds": round(time.monotonic() - started, 1),
            "released_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
        }
        # Inside, because a live version without this file would be missing in the history.
        write_history(aws, version, to_json(released))
    except BaseException as error:  # an interrupted run must not leave it live either
        raise BuildError(f"v{version} is not released: {reason(error)}; {put_back(aws, version, live)}") from None
    return released


def index_names(aws: Aws) -> Iterator[str]:
    token = {}
    while True:
        page = aws.vectors.list_indexes(vectorBucketName=aws.vector_bucket, **token)
        yield from (index["indexName"] for index in page["indexes"])
        if not page.get("nextToken"):
            return
        token = {"nextToken": page["nextToken"]}


def retired(aws: Aws, version: int, previous: int | None, left: dict[str, str]) -> list[str]:
    """The indexes to delete. The others go to `left` with the reason, except the two that are kept."""
    finished = build_index.finished_versions(aws)
    names = []
    for name in list(index_names(aws)):
        match = re.fullmatch(r"rl-kb-v([1-9][0-9]*)", name)
        number = int(match[1]) if match else None
        if number is not None and number in (version, previous):
            continue
        if name.startswith(measure.temporary_index("")):
            names.append(name)
        elif number is None:
            left[name] = "unknown name"
        elif number not in finished:
            left[name] = "unfinished build"
        elif kind_of(aws, number) == "drill" or (previous and number < min(version, previous)):
            names.append(name)
        else:
            left[name] = "finished, but not known to be older than the previous release"
    return names


def clean_up(aws: Aws, version: int, previous: int | None) -> Cleanup:
    """Never raises: the release before it is complete, and its result must reach the page."""
    done = Cleanup()
    try:
        for name in retired(aws, version, previous, done.left):
            # The owner may go back at any moment, and then this version is no longer the one to clean up after.
            if build_index.live_version(aws) != str(version):
                raise BuildError(f"the live pointer is not at v{version} any more")
            delete_index(aws, name)
            done.deleted.append(name)
    except Exception as error:
        done.problem = reason(error)
    return done


def switch_version(aws: Aws, version: int) -> None:
    live = pointed_at(build_index.live_version(aws))
    record = build_index.read_object(aws, released_key(version))
    if record is None:
        released = release(aws, version, live)
        build_index.publish(released_page(released))
    elif live == version:
        released = json.loads(record)
        build_index.publish(f"## Index v{version} was released before and is live\n\nOnly the cleanup runs again.\n")
    else:
        raise BuildError(f"v{version} was released before, but live is {named(live)}: go forward with a new version")
    done = clean_up(aws, version, released["previous_version"])
    build_index.publish(cleanup_page(done))
    if done.problem:
        print(f"::warning title=kb-release::v{version} is released, but old indexes are left: {done.problem}")


def released_page(released: dict) -> str:
    return (
        f"## Index v{released['version']} is live\n\n| | |\n|---|---|\n"
        f"| Live before | {named(released['previous_version'])} |\n"
        f"| Seconds from the switch to the first answer of v{released['version']} | {released['seconds']} |\n"
    )


def cleanup_page(done: Cleanup) -> str:
    left = "; ".join(f"`{name}` ({why})" for name, why in sorted(done.left.items()))
    lines = ["", "### Old indexes", "", f"Deleted: {', '.join(f'`{name}`' for name in done.deleted) or 'none'}."]
    lines += ["", f"Left alone: {left or 'none'}."]
    if done.problem:
        lines += ["", f"**The cleanup did not finish: {done.problem}.** The release stands. Run `switch` again."]
    return "\n".join(lines) + "\n"


# --- commands -------------------------------------------------------------------------------------


def run_measure(aws: Aws, version: int) -> int:
    chunks = list(contract.read_ndjson(contract.CHUNKS))
    documents = list(contract.read_ndjson(contract.DOCUMENTS))
    try:
        report = measure_version(
            aws, version, chunks, documents, contract.GOLDEN.read_bytes(), contract.BUILD / "release"
        )
    except evaluate.EvaluationError as error:
        raise BuildError(str(error)) from None
    if report is None:
        build_index.publish(f"## Index v{version} was released before\n\nNothing measured, its record is kept.\n")
        return 0
    build_index.publish(measured_page(report))
    if not report["gate"]["passed"]:
        raise BuildError(f"v{version} did not pass the gate")
    return 0


def run_switch(aws: Aws, version: int) -> int:
    switch_version(aws, version)
    return 0


def run_status(aws: Aws, version: int) -> int:
    """A job that was killed could not put the pointer back. This says so, instead of the next release."""
    live, released = pointed_at(build_index.live_version(aws)), history(aws)
    build_index.publish(f"## After a switch that did not finish\n\nLive now: {named(live)}.\n")
    if live and (live == version or released) and not in_history(live, released):
        raise BuildError(f"v{live} is live but was never released: set the pointer back by hand")
    return 0


COMMANDS = {"measure": run_measure, "status": run_status, "switch": run_switch}


def main(argv: Sequence[str] | None = None, aws: Aws | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m kb.release", description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=sorted(COMMANDS))
    parser.add_argument("--version", type=build_index.positive, required=True)
    args = parser.parse_args(argv)
    return build_index.guarded("release", lambda: COMMANDS[args.command](aws or build_index.connect(), args.version))


if __name__ == "__main__":
    sys.exit(main())
