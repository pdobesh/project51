"""Check the committed record of every release and reproduce its ranking, without AWS.

    python -m kb.replay        (after kb.collect, from brief-13/)

Part of the required check of a pull request. It reads the folders kb/release/v<n>/ (their files are described
in kb/measure.py) and writes nothing. Without a record it says so and passes. PLAN.md, D10 and D16.

1. Every version: the files belong together, the report was written for this very manifest, and a recorded
   result is a reviewed chunk of it.
2. Every version: NumPy ranks the recorded vectors exactly, and the first ten places of each query are those
   that S3 Vectors returned. That search is approximate, so two chunks may change places when their distances
   differ by less than 0.002. It may also miss a neighbour: such a chunk is left out of the comparison and
   counted, and one in a hundred compared places may be missed, 4 of 400 for 40 queries. A recorded distance
   may differ from the one of its vector by less than 0.002 too. Both were 0.0001 until the first release, which
   measured up to 0.00078. A larger difference or a wrong order of what was returned is always a problem.
3. The newest version against the corpus that kb.collect has just written: a document whose source text is the
   one of the release must still give the same chunks. The hash of the source text is taken before redaction, so
   this fails when the redaction rules or a chunker changed and kept the name. Documents that were changed, added
   or removed since are normal and only counted: a pull request may change the corpus.
4. The newest version, when neither the chunks nor the golden queries have changed since: the metrics of
   report.json are computed again from the recorded results.

An older version is not compared with today's corpus: its documents and its chunker may be gone. A record comes
from a file that may be damaged, and the log is public: a problem names IDs, places and distances, never text.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass

import numpy as np

from kb import build_index, chunk, contract, evaluate, manifest, measure
from kb.build_index import BuildError
from kb.measure import Hit

PLACES = 10  # compared per query; the metrics look no deeper
TOLERANCE = 0.002  # cosine distance; measured deviation of S3 Vectors on 2026-12-29: at most 0.00078
PLACES_PER_MISS = 100  # one missed neighbour is allowed for so many compared places
ARM = "s3_vectors"  # the name of the recorded results in the evaluation of report.json
POISON = "poison"  # the collection of the drill, which kb.collect does not write

CHUNK_ID = "[0-9a-f]{64}"
QUERY_ID = "[A-Za-z0-9._-]{1,64}"


@dataclass(frozen=True)
class Asked:
    """One golden query of results.json."""

    id: str
    text_sha256: str
    hits: tuple[Hit, ...]


@dataclass(frozen=True)
class Record:
    version: int  # this and the chunker as the manifest names them
    chunker: str
    chunks: list[dict]  # the payloads of the manifest
    chunk_vectors: np.ndarray
    queries: list[Asked]
    query_vectors: np.ndarray
    summary: dict
    results: dict
    report: dict | None  # None before the release has written it


# --- reading a record -----------------------------------------------------------------------------


@contextmanager
def _reading(name: str) -> Iterator[None]:
    """Turn any damage of a file into a refusal that does not repeat its content."""
    try:
        yield
    except (json.JSONDecodeError, UnicodeDecodeError, RecursionError):
        raise BuildError(f"{name} is not valid JSON, it may be cut off") from None
    except (LookupError, TypeError, ValueError, AttributeError, OverflowError):
        raise BuildError(f"{name} lacks a field, or a field has a value that cannot be right") from None


def _matching(pattern: str, value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise ValueError
    return value


def _hit(result: Mapping) -> Hit:
    distance = result["distance"]
    if isinstance(distance, bool) or not isinstance(distance, int | float) or not math.isfinite(distance):
        raise ValueError
    return Hit(_matching(CHUNK_ID, result["chunk_id"]), float(distance))


def _mapping(files: Mapping[str, bytes], name: str) -> dict:
    with _reading(name):
        value = json.loads(files[name])
        if not isinstance(value, dict):
            raise TypeError
        return value


def _vectors(files: Mapping[str, bytes], name: str, rows: int) -> np.ndarray:
    try:
        vectors = measure.unpack_vectors(files[name], rows)
    except BuildError as error:
        raise BuildError(f"{name}: {error}") from None
    if not np.isfinite(vectors).all() or not vectors.any(axis=1).all():  # such a row has no cosine distance
        raise BuildError(f"{name} holds a vector that is zero or not finite")
    return vectors


def read_record(files: Mapping[str, bytes]) -> Record:
    """The record from the bytes of its files, or a BuildError when it cannot be read at all."""
    with _reading(measure.MANIFEST_FILE):
        chunks = [line["payload"] for line in manifest.parse(files[measure.MANIFEST_FILE])]
        for payload in chunks:
            _matching(CHUNK_ID, payload["chunk_id"])
            _matching(CHUNK_ID, payload["doc_content_sha256"])
            for field in ("doc_id", "trust", "collection", "chunker"):
                _matching(".+", payload[field])
            if type(payload["index_version"]) is not int:
                raise TypeError
        origins = {(payload["index_version"], payload["chunker"]) for payload in chunks}
    if len(origins) != 1:
        raise BuildError(f"{measure.MANIFEST_FILE} must hold chunks of exactly one version and one chunker")
    ((version, chunker),) = origins

    results = _mapping(files, measure.RESULTS_FILE)
    with _reading(measure.RESULTS_FILE):
        queries = [
            Asked(
                _matching(QUERY_ID, entry["id"]),
                _matching(CHUNK_ID, entry["query_sha256"]),
                tuple(_hit(result) for result in entry["results"]),
            )
            for entry in results["queries"]
        ]
    if not queries:
        raise BuildError(f"{measure.RESULTS_FILE} has no query")
    return Record(
        version=version,
        chunker=chunker,
        chunks=chunks,
        chunk_vectors=_vectors(files, measure.CHUNK_VECTORS_FILE, len(chunks)),
        queries=queries,
        query_vectors=_vectors(files, measure.QUERY_VECTORS_FILE, len(queries)),
        summary=_mapping(files, measure.SUMMARY_FILE),
        results=results,
        report=_mapping(files, measure.REPORT_FILE) if measure.REPORT_FILE in files else None,
    )


# --- checks 1 and 2: the record by itself ---------------------------------------------------------


def _repeated(values: Sequence[str]) -> list[str]:
    return sorted(value for value, count in Counter(values).items() if count > 1)


def consistency_problems(record: Record) -> list[str]:
    problems = []
    index = contract.index_name(record.version)
    named = [
        (measure.SUMMARY_FILE, record.summary.get("index_version"), record.version),
        (measure.RESULTS_FILE, record.results.get("index"), index),
    ]
    if record.report is not None:
        named += [
            (measure.REPORT_FILE, record.report.get("version"), record.version),
            (measure.REPORT_FILE, record.report.get("index"), index),
        ]
    for name, found, expected in named:
        if found != expected:
            problems.append(f"{name} does not name {expected}, the manifest is of v{record.version}")
    if record.results.get("depth") != measure.DEPTH or record.results.get("filter") != measure.TRUSTED_ONLY:
        problems.append(f"{measure.RESULTS_FILE} was not asked with the depth and the filter of kb.measure")

    for repeated in _repeated([payload["chunk_id"] for payload in record.chunks]):
        problems.append(f"{measure.MANIFEST_FILE} has chunk {repeated} twice")
    for repeated in _repeated([query.id for query in record.queries]):
        problems.append(f"{measure.RESULTS_FILE} has query {repeated} twice")

    trust = {payload["chunk_id"]: payload["trust"] for payload in record.chunks}
    for query in record.queries:
        if len(query.hits) > measure.DEPTH:
            problems.append(f"{query.id}: {len(query.hits)} results, only {measure.DEPTH} were asked for")
        for repeated in _repeated([hit.chunk_id for hit in query.hits]):
            problems.append(f"{query.id}: chunk {repeated} is returned twice")
        for place, hit in enumerate(query.hits, start=1):
            if hit.chunk_id not in trust:
                problems.append(f"{query.id}, place {place}: chunk {hit.chunk_id} is not in the manifest")
            elif trust[hit.chunk_id] != contract.TRUSTED:
                problems.append(f"{query.id}, place {place}: chunk {hit.chunk_id} is not {contract.TRUSTED}")
    return problems


@dataclass(frozen=True)
class Comparison:
    """The recorded order against the exact one (PLAN.md, D10)."""

    problems: list[str]
    missed: list[str]  # "q001 place 3": where the exact order has a chunk that the search did not return
    places: int

    @property
    def allowed(self) -> int:
        return self.places // PLACES_PER_MISS


def compare_ranking(record: Record) -> Comparison:
    problems, missed, places = [], [], 0
    rows = [row for row, payload in enumerate(record.chunks) if payload["trust"] == contract.TRUSTED]
    chunk_ids = [record.chunks[row]["chunk_id"] for row in rows]
    vectors = record.chunk_vectors[rows]
    for query, vector in zip(record.queries, record.query_vectors, strict=True):
        ranked = measure.rank_exactly(chunk_ids, vectors, vector)
        exact = {hit.chunk_id: hit.distance for hit in ranked}
        expected, found = ranked[:PLACES], query.hits[:PLACES]
        places += len(expected)
        returned = {hit.chunk_id for hit in query.hits}
        # Closer than something that was returned. A chunk at the very end of a short answer is not missed: the
        # answer is too short, or the chunk is as near as the one that has its place.
        farthest = max((exact[hit.chunk_id] for hit in found if hit.chunk_id in exact), default=-math.inf)
        lost = {
            hit.chunk_id: place
            for place, hit in enumerate(expected, start=1)
            if hit.chunk_id not in returned and hit.distance <= farthest - TOLERANCE
        }
        missed += [f"{query.id} place {place}" for place in lost.values()]
        if len(found) < len(expected):
            problems.append(f"{query.id}: {len(found)} results are recorded, at least {len(expected)} expected")
        # Without the missed ones, or every place below them would look wrong.
        order = [hit for hit in ranked if hit.chunk_id not in lost]
        for place, (right, hit) in enumerate(zip(order, found, strict=False), start=1):
            if hit.chunk_id not in exact:
                continue  # consistency_problems has named it
            distance = exact[hit.chunk_id]
            if hit.chunk_id != right.chunk_id and not abs(distance - right.distance) < TOLERANCE:
                problems.append(
                    f"{query.id}, place {place}: chunk {hit.chunk_id} at distance {distance:.6f} is recorded, "
                    f"chunk {right.chunk_id} at distance {right.distance:.6f} belongs there"
                )
            if not abs(hit.distance - distance) < TOLERANCE:
                problems.append(
                    f"{query.id}, place {place}: chunk {hit.chunk_id} is recorded at distance {hit.distance:.6f}, "
                    f"its vector gives {distance:.6f}"
                )
    compared = Comparison(problems, missed, places)
    if len(missed) > compared.allowed:
        problems.append(
            f"the search missed {len(missed)} of {places} exact neighbours, {compared.allowed} are allowed: "
            f"{', '.join(missed)}"
        )
    return compared


def examine(files: Mapping[str, bytes]) -> tuple[Record | None, list[str]]:
    """The record, or None when it cannot be read, and the problems of checks 1 and 2."""
    problems = []
    if unknown := sorted(files.keys() - set(measure.RELEASE_FILES)):
        problems.append(f"files that do not belong to a record: {', '.join(unknown)}")
    if missing := [name for name in measure.RELEASE_FILES if name not in files and name != measure.REPORT_FILE]:
        return None, [*problems, f"missing files: {', '.join(missing)}"]
    try:
        record = read_record(files)
    except BuildError as error:
        return None, [*problems, str(error)]
    if record.report is not None:
        written = hashlib.sha256(files[measure.MANIFEST_FILE]).hexdigest()
        if record.report.get("manifest_sha256") != written:
            problems.append(f"{measure.REPORT_FILE} was written for another {measure.MANIFEST_FILE}")
    return record, [*problems, *consistency_problems(record), *compare_ranking(record).problems]


def record_problems(files: Mapping[str, bytes]) -> list[str]:
    """Checks 1 and 2 on the bytes of one record by file name; an empty list means fine.

    kb.release calls this before it writes report.json, so that file may be missing here.
    """
    return examine(files)[1]


def missed_neighbours(files: Mapping[str, bytes]) -> dict | None:
    """How many exact neighbours the search missed, for the report. None when the record cannot be read."""
    record, _ = examine(files)
    if record is None:
        return None
    compared = compare_ranking(record)
    return {"missed": compared.missed, "of": compared.places, "allowed": compared.allowed}


# --- checks 3 and 4: the newest version against today's corpus ------------------------------------


def offline_corpus() -> list[tuple[dict, str]]:
    """Every document of build/kb/ with its redacted text."""
    try:
        corpus = [
            (document, (contract.DOCS / document["doc_id"]).read_bytes().decode("utf-8"))
            for document in contract.read_ndjson(contract.DOCUMENTS)
        ]
    except (OSError, ValueError, LookupError, TypeError):
        corpus = []
    if not corpus:  # nothing to compare with would look like a corpus without a changed document
        raise BuildError("the offline corpus is missing or damaged: run kb.collect first")
    return corpus


def compare_corpus(record: Record, corpus: Sequence[tuple[dict, str]]) -> tuple[list[dict], str, list[str]]:
    """Today's chunks by the released chunker, the counts for the log, and the problems."""
    if record.chunker not in chunk.CHUNKERS:
        raise BuildError("the chunker of this release is gone from kb.chunk: keep it and give a new one a new name")
    released: dict[tuple[str, str], list[str]] = {}
    for payload in record.chunks:
        if payload["collection"] != POISON:
            key = payload["doc_id"], payload["doc_content_sha256"]
            released.setdefault(key, []).append(payload["chunk_id"])
    released_ids = {doc_id for doc_id, _ in released}

    chunks, counts, problems = [], Counter(), []
    for document, text in corpus:
        doc_id = document["doc_id"]
        made = chunk.chunk_document(document, text, record.chunker)
        chunks += made
        expected = released.get((doc_id, document["content_sha256"]))
        if expected is None:
            counts["changed" if doc_id in released_ids else "added"] += 1
            continue
        counts["same"] += 1
        if [one["chunk_id"] for one in made] != expected:
            problems.append(
                f"{doc_id}: the source text is the one of the release and the chunks are not. "
                f"The redaction rules or the chunker {record.chunker} changed without a new name"
            )
    counts["removed"] = len(released_ids - {document["doc_id"] for document, _ in corpus})
    line = ", ".join(f"{counts[name]} {name}" for name in ("same", "changed", "added", "removed"))
    return chunks, f"documents since then: {line}", problems


def golden_sha256() -> str:
    return contract.sha256_text(contract.GOLDEN.read_bytes().decode("utf-8").replace("\r\n", "\n"))


def _metrics(splits: Mapping) -> dict[str, object]:
    """The parts of `splits` by a name that can be printed."""
    parts: dict[str, object] = {}
    for split, group in splits.items():
        parts[f"{split}, queries"] = group["queries"]
        for arm, result in group["arms"].items():
            parts.update({f"{split}, {arm}, {metric}": value for metric, value in result.items()})
    return parts


def _same(left: object, right: object) -> bool:
    """Equal, but the last digits of a float may differ: another processor may add in another order."""
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(_same(left[key], right[key]) for key in left)
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(map(_same, left, right))
    if isinstance(left, float) and isinstance(right, float):
        return math.isclose(left, right, rel_tol=0.0, abs_tol=1e-9)
    return type(left) is type(right) and left == right


def compare_metrics(record: Record, chunks: Sequence[dict]) -> tuple[str, list[str]]:
    """What happened to the metrics, for the log, and the problems."""
    if record.report is None:
        return "metrics not computed again: there is no report", []
    with _reading(measure.REPORT_FILE):
        golden_then = _matching(CHUNK_ID, record.report["golden_sha256"])
        evaluation = record.report["evaluation"]
        held_out, recorded = evaluation["held_out_looked_at"], _metrics(evaluation["splits"])
        # The gate leaves out the queries of a removed document (PLAN.md, D7). The same ones are left out here.
        excluded = {doc_id for query in evaluation["excluded_queries"] for doc_id in query["documents"]}
        if not isinstance(held_out, bool):
            raise TypeError

    changed = []
    if {one["chunk_id"] for one in chunks} != {payload["chunk_id"] for payload in record.chunks}:
        changed.append("the corpus gives other chunks than the release")
    if golden_sha256() != golden_then:
        changed.append("the golden queries were changed")
    if changed:
        return f"metrics not computed again: {' and '.join(changed)}", []

    golden = evaluate.load_golden(contract.GOLDEN)
    asked = {query.id: query.text_sha256 for query in record.queries}
    if asked != {query.id: contract.sha256_text(query.text) for query in golden}:
        return "metrics not computed again", [f"{measure.RESULTS_FILE} does not hold exactly the golden queries"]
    ranking = measure.as_ranking({query.id: query.hits for query in record.queries})
    try:
        again = evaluate.evaluate(chunks, golden, {ARM: ranking}, held_out=held_out, exclude_docs=excluded)
    except evaluate.EvaluationError as error:
        return "metrics not computed again", [f"the recorded results cannot be evaluated: {error}"]
    computed = _metrics(json.loads(json.dumps(again["splits"])))
    return "metrics computed again", [
        f"{measure.REPORT_FILE}: {name} is not what the recorded results give"
        for name in sorted(recorded.keys() | computed.keys())
        if name not in recorded or name not in computed or not _same(recorded[name], computed[name])
    ]


# --- the command ----------------------------------------------------------------------------------


def _released_version(data: bytes) -> object:
    try:
        return json.loads(data)["version"]
    except (ValueError, KeyError, TypeError):
        return None


def _gate(report: object) -> dict:
    gate = report.get("gate") if isinstance(report, dict) else None
    return gate if isinstance(gate, dict) else {}


def _newest_passed(versions: Sequence[int]) -> int | None:
    """Only a version that passed has to agree with today's corpus: after a failed one the corpus was changed."""
    for version in sorted(versions, reverse=True):
        try:
            report = json.loads((measure.release_folder(version, measure.RELEASES) / measure.REPORT_FILE).read_bytes())
        except (OSError, ValueError):
            continue  # check_version names it
        if _gate(report).get("passed") is True:
            return version
    return None


def check_version(version: int, *, newest: bool) -> tuple[str, list[str]]:
    """One line for the log and the problems of the folder of one version."""
    folder = measure.release_folder(version, measure.RELEASES)
    files = {entry.name: entry.read_bytes() if entry.is_file() else b"" for entry in folder.iterdir()}
    released = files.pop(measure.RELEASED_FILE, None)
    record, problems = examine(files)
    if released is not None and _released_version(released) != version:
        problems.append(f"{measure.RELEASED_FILE} is not of v{version}")
    if measure.REPORT_FILE not in files:
        problems.append(f"missing files: {measure.REPORT_FILE}")
    failed = False
    if record is not None and measure.REPORT_FILE in files:
        gate = _gate(record.report)
        failed = gate.get("passed") is False
        if failed and released is not None:
            problems.append(f"{measure.RELEASED_FILE}: this version did not pass the gate, so it cannot be released")
        elif failed:  # a failed run stays in the table; what made it fail is no news
            reasons = gate.get("reasons")
            problems = [problem for problem in problems if not (isinstance(reasons, list) and problem in reasons)]
        elif gate.get("passed") is not True:
            problems.append(f"{measure.REPORT_FILE} holds no verdict of the gate")
    if record is None:
        return "the record cannot be read", problems
    if record.version != version:
        problems.append(f"the record in this folder is of v{record.version}")
    compared = compare_ranking(record)
    done = [
        f"{len(record.chunks)} chunks, {len(record.queries)} queries",
        f"{len(compared.missed)} of {compared.places} exact neighbours missed, {compared.allowed} allowed",
    ]
    if failed:
        done.append("did not pass the gate, kept as a failed run")
    if newest:
        try:
            chunks, line, found = compare_corpus(record, offline_corpus())
            done.append(line)
            problems += found
            line, found = compare_metrics(record, chunks)
            done.append(line)
            problems += found
        except BuildError as error:
            problems.append(str(error))
    return "; ".join(done), problems


def replay() -> int:
    entries = sorted(measure.RELEASES.iterdir()) if measure.RELEASES.is_dir() else []
    if not entries:
        print("replay: kb/release/ holds no record of a release yet, nothing to check")
        return 0
    versions, problems = [], []
    for entry in entries:
        if entry.is_dir() and (match := re.fullmatch(r"v([1-9][0-9]{0,5})", entry.name)):
            versions.append(int(match[1]))
        else:
            problems.append(f"kb/release/{entry.name} is not the folder of a version")
    newest = _newest_passed(versions)
    for version in sorted(versions):
        line, found = check_version(version, newest=version == newest)
        print(f"replay: v{version}: {line}; {len(found) or 'no'} problem{'' if len(found) == 1 else 's'}")
        problems += [f"v{version}: {problem}" for problem in found]
    for problem in problems:
        print(f"replay: {problem}", file=sys.stderr)
    return 2 if problems else 0


def main(argv: Sequence[str] | None = None) -> int:
    argparse.ArgumentParser(prog="python -m kb.replay", description=__doc__.splitlines()[0]).parse_args(argv)
    return build_index.guarded("replay", replay)


if __name__ == "__main__":
    sys.exit(main())
