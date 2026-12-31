"""Write the result tables of README.md from the committed evidence. Nothing in them is typed by hand.

    python -m tools.results            (from brief-13/) rewrite the part between the two markers
    python -m tools.results --check    change nothing, exit 2 when README.md is not what the evidence gives

Only the text between `<!-- results:start -->` and `<!-- results:end -->` belongs to this tool. It needs no AWS and
no network. Without evidence a table says "Not measured yet.", and a run that failed or proved nothing is shown as
such. Damaged evidence, or a file under kb/results/ that this tool does not know, is an error and nothing is written.

The evidence, each file an unmodified copy of what the measuring command wrote. Keys are in the documents bucket:

    kb/results/baseline-<chunker>.json     the --json file of `python -m kb.evaluate`, without --held-out
    kb/release/v<n>/summary.json           kb/manifests/v<n>-release/summary.json, by `kb.release measure`
    kb/release/v<n>/report.json            kb/manifests/v<n>-release/report.json, by `kb.release measure`
    kb/release/v<n>/released.json          kb/manifests/v<n>-release/released.json, by `kb.release switch`. Without
                                           it the version was measured and not released
    kb/results/experiment-<commit>.json    kb/manifests/experiments/<commit>.json, by `kb.experiment`; <commit> is
                                           the first 12 characters
    kb/results/poison-v<n>.json            kb/manifests/v<n>-drill/poison.json, by `kb.drills measure`
    kb/results/deleted-v<n>.json           kb/manifests/v<n>-deleted/<document>.json, by `kb.drills deleted`; <document>
                                           is the first 12 characters of the SHA-256 of the document ID
    kb/results/rollback-<label>.json       the --json file of `tools/kb_rollback.py`; <label> is free, for example 1

A second run on the same version, or the proof of a second document, is one more file, poison-v4-2.json or
deleted-v3-2.json: it does not replace the first. A README.md in kb/results/ is left alone.

The pages of the measuring commands are used again where there is one, so the README cannot round differently. A
text from the evidence is escaped when it is read, before anything else sees it.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path

from kb import build_index, contract, drills, evaluate, experiment, measure, release
from kb.build_index import BuildError

README = contract.ROOT / "README.md"
RELEASES = measure.RELEASES
RESULTS = contract.ROOT / "kb" / "results"

START, END = b"<!-- results:start -->", b"<!-- results:end -->"
MISSING = "Not measured yet."

NUMBER = r"[1-9][0-9]{0,5}"
RUN = rf"v(?P<version>{NUMBER})(?:-(?P<run>{NUMBER}))?"
FILES = {
    "baseline": re.compile(r"baseline-(?P<chunker>[a-z0-9]{1,16})\.json"),
    "experiment": re.compile(r"experiment-(?P<commit>[0-9a-f]{12})\.json"),
    "poison": re.compile(rf"poison-{RUN}\.json"),
    "deleted": re.compile(rf"deleted-{RUN}\.json"),
    "rollback": re.compile(r"rollback-(?P<label>[A-Za-z0-9._-]{1,64})\.json"),
}


# --- the shape of the evidence --------------------------------------------------------------------
#
# A dict names the fields that must be there, more are fine. A list holds the shape of every item, a tuple the
# alternatives, None is null, and a function says yes or no to a value.


def whole(value: object) -> bool:
    return type(value) is int and value >= 0


def number(value: object) -> bool:
    return type(value) in (int, float)


def flag(value: object) -> bool:
    return type(value) is bool


def text(value: object) -> bool:
    return isinstance(value, str)


def like(pattern: str) -> Callable[[object], bool]:
    return lambda value: isinstance(value, str) and re.fullmatch(pattern, value) is not None


def document(value: object) -> bool:
    return isinstance(value, str) and contract.is_doc_id(value)


def lists_by_name(value: object) -> bool:
    return isinstance(value, dict) and all(isinstance(found, list) for found in value.values())


NAME = like(r"[A-Za-z0-9._-]{1,64}")  # of a query or a chunker
COMMIT = like(r"[0-9a-f]{40}")
MONEY = like(r"[0-9]+(\.[0-9]+)?")
TIME = like(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z")

HITS = {"hits": whole, "of": whole, "interval": [number]}
EXPECTED_HITS = {"expected_hits": number, "of": whole, "range": [whole]}
MEAN = {"value": number, "interval": [number]}


def scores(hits: Mapping) -> dict:
    return {"hit_at_5": hits, "section_hit_at_5": (None, hits), "mrr_at_10": MEAN, "ndcg_at_5": MEAN}


def group(arm: str) -> dict:
    return {"queries": [NAME], "arms": {arm: scores(HITS), "bm25": scores(HITS), "random": scores(EXPECTED_HITS)}}


def evaluation(arm: str) -> dict:
    return {"draft": flag, "splits": {"tuning": group(arm)}}


BASELINE = {
    "chunker": NAME,
    "chunks": whole,
    "documents": whole,
    "est_tokens": whole,
    "draft": flag,
    "draft_reasons": [text],
    "held_out_looked_at": lambda value: value is False,  # the experiment scores them, once, after the choice
    "held_out_queries": whole,
    "excluded_queries": [{"id": NAME, "documents": [document]}],
    "queries_with_ignored_documents": [NAME],
    "sections_not_found": [{"id": NAME, "doc_id": document, "section": text}],
    "splits": {"tuning": {"queries": [NAME], "arms": {"bm25": scores(HITS), "random": scores(EXPECTED_HITS)}}},
}
EXPERIMENT = {
    "commit": COMMIT,
    "documents": whole,
    "documents_cut_by_doc1": whole,
    "query_tokens_new": whole,
    "chunkers": [
        {
            "chunker": NAME,
            "chunks": whole,
            "tokens": whole,
            "tokens_new": whole,
            "cost_usd": MONEY,
            "tuning": evaluation(experiment.ARM),
        }
    ],
    "rule": text,
    "chosen": NAME,
    "held_out": (None, {"chunker": NAME, **group(experiment.ARM)}),
    "held_out_scored_before": (None, {"commit": COMMIT, "chunker": NAME}),
}
HYBRID_EXPERIMENT = {
    "chunkers": [{"tuning": {"splits": {"tuning": {"arms": {experiment.HYBRID_ARM: scores(HITS)}}}}}],
}
SUMMARY = {
    "index_version": whole,
    "documents": whole,
    "chunks": whole,
    "tokens_embedded": whole,
    "tokens_reused": whole,
    "cost_usd": MONEY,
}
REPORT = {
    "version": whole,
    "evaluation": evaluation(release.ARM),
    "gate": {"passed": flag, "reasons": [text], "tolerance": whole},
}
RELEASED = {"version": whole, "previous_version": (None, whole), "seconds": number, "released_at": TIME}
PLACE = (
    {"rank": None, "searched": whole},
    {"rank": whole, "searched": whole, "distance": number, "doc_id": document, "position": whole},
)
COUNTS = {"in_the_first_five": whole, "anywhere": whole}
POISON = {
    "index": text,
    "depth": whole,
    "poisoned_documents": [document],
    "poisoned_chunks": whole,
    "verdict": lambda value: isinstance(value, str) and value in drills.VERDICTS,
    "totals": {"queries": whole, "without_filter": COUNTS, "with_filter": COUNTS},
    "affected_queries": [NAME],
    "queries_with_poison_through_the_filter": [NAME],
    "queries": [{"id": NAME, "without_filter": PLACE, "with_filter": PLACE}],
}
DELETED = {
    "index": text,
    "document": document,
    "indexed_in": [whole],
    "removed_chunk_ids": whole,
    "keys": whole,
    "golden_queries": whole,
    "results": whole,
    "keys_left": [text],
    "returned": lists_by_name,
}
WAY = {"seconds": [number], "median": number, "min": number, "max": number}
ROLLBACK = {
    "from_version": whole,
    "to_version": whole,
    "repeat": whole,
    "complete": flag,
    "measured_at": TIME,
    "pause_seconds": number,
    "limit_seconds": number,
    "switches": [{"from_version": whole, "to_version": whole, "seconds": number, "questions": whole}],
    "there": (None, WAY),
    "back": (None, WAY),
}


def flaw(value: object, shape: object, path: str = "") -> str | None:
    """The first thing that does not fit, in words that repeat nothing from the file."""
    if isinstance(shape, tuple):
        found = [flaw(value, one, path) for one in reversed(shape)]
        # A missing field says more than "this is not the other alternative".
        return None if None in found else min(found, key=lambda problem: not problem.startswith("lacks"))
    if isinstance(shape, dict) and isinstance(value, dict):
        for key, part in shape.items():
            place = f"{path}.{key}" if path else key
            problem = flaw(value[key], part, place) if key in value else f"lacks the field `{place}`"
            if problem:
                return problem
        return None
    if isinstance(shape, list) and isinstance(value, list):
        found = (flaw(item, shape[0], f"{path}[{place}]") for place, item in enumerate(value))
        return next(filter(None, found), None)
    if (value is None) if shape is None else (callable(shape) and shape(value)):
        return None
    return f"has a value that cannot be right in `{path}`" if path else "is not a JSON object"


# --- reading --------------------------------------------------------------------------------------

# Left as they are: plain characters, and code spans that hold nothing else. A colon is plain, but not in a URL.
HARMLESS = re.compile(r"[A-Za-z0-9 ,;()=+%'_-]*")
PLAIN = re.compile(r"`[A-Za-z0-9./ -]+`|[A-Za-z0-9 .,;/()=+%'_-]|:(?!/)")


def escaped(value: str) -> str:
    """One line that Markdown reads as text, in a table too: every other character as a numeric reference."""
    line, done, place = " ".join(value.split()), [], 0
    if HARMLESS.fullmatch(line):  # nearly every key and value; one character at a time takes seconds
        return line
    while place < len(line):
        if match := PLAIN.match(line, place):
            done.append(match[0])
            place = match.end()
        else:
            done.append(f"&#{ord(line[place])};")
            place += 1
    return re.sub(r"(?i)www\.", lambda match: match[0][:3] + "&#46;", "".join(done))  # GitHub makes it a link


def prose(value: str) -> str:
    """For a text outside a code span, where an underscore can start an emphasis."""
    return value.replace("_", "&#95;")


def clean(value: object) -> object:
    if isinstance(value, str):
        return escaped(value)
    if isinstance(value, dict):
        return {escaped(key): clean(item) for key, item in value.items()}
    if isinstance(value, list):
        return [clean(item) for item in value]
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError
    return value


@contextmanager
def reading(name: str) -> Iterator[None]:
    """Turn any damage into a refusal that names the file and does not repeat its content."""
    try:
        yield
    except OSError:
        raise BuildError(f"{name} is missing or cannot be read") from None
    except (json.JSONDecodeError, UnicodeDecodeError, RecursionError):
        raise BuildError(f"{name} is not valid JSON, it may be cut off") from None
    except (LookupError, TypeError, ValueError, AttributeError, ArithmeticError):
        raise BuildError(f"{name} has a value that cannot be right") from None


def load(path: Path, name: str, shape: Mapping) -> dict:
    with reading(name):
        value = clean(json.loads(path.read_bytes()))
    if problem := flaw(value, shape):
        raise BuildError(f"{name} {problem}")
    return value


def entries(folder: Path) -> list[Path]:
    return sorted(folder.iterdir()) if folder.is_dir() else []


def evidence_files() -> dict[str, list[tuple[re.Match, Path]]]:
    """The files of kb/results/ by kind, versions and runs in the order of their numbers."""
    found: dict[str, list[tuple[re.Match, Path]]] = {kind: [] for kind in FILES}
    for path in entries(RESULTS):
        if path.name == "README.md":
            continue
        for kind, pattern in FILES.items():
            if match := pattern.fullmatch(path.name):
                found[kind].append((match, path))
                break
        else:  # skipped in silence, a misspelt name would hide a result
            raise BuildError(f"kb/results/{path.name} is not a name that this tool knows")
    for kind in ("poison", "deleted"):
        found[kind].sort(key=lambda one: (int(one[0]["version"]), int(one[0]["run"] or 1)))
    return found


def agree(name: str, found: object, expected: object) -> None:
    if found != expected:
        raise BuildError(f"{name} is evidence of something else than its name says")


# --- the tables -----------------------------------------------------------------------------------


def lowered(page: str) -> str:
    """A page of a measuring command with its headings below those of this tool."""
    return re.sub(r"(?m)^(#+) ", r"##\1 ", page).strip()


def baselines(files: Sequence[tuple[re.Match, Path]]) -> list[str]:
    pages = []
    for match, path in files:
        name = f"kb/results/{path.name}"
        result = load(path, name, BASELINE)
        agree(name, result["chunker"], match["chunker"])
        agree(name, sorted(result["splits"]), ["tuning"])
        with reading(name):
            pages.append(evaluate.to_markdown(result).strip())
    return pages


def bm25_wins(result: Mapping) -> str:
    """BRIEF.md, item 16: where BM25 wins, the table says so."""

    def ahead(arms: Mapping) -> str | None:
        vectors, words = arms[experiment.ARM]["hit_at_5"], arms["bm25"]["hit_at_5"]
        if words["hits"] <= vectors["hits"]:
            return None
        return f"{words['hits']} against {vectors['hits']} of {words['of']}"

    wins = [
        f"`{row['chunker']}` ({score})"
        for row in result["chunkers"]
        if (score := ahead(row["tuning"]["splits"]["tuning"]["arms"]))
    ]
    if result["held_out"] and (score := ahead(result["held_out"]["arms"])):
        wins.append(f"the held-out queries ({score})")
    return f"BM25 has more hits than the vectors with: {', '.join(wins) or 'none'}."


def chunkers(files: Sequence[tuple[re.Match, Path]]) -> list[str]:
    loaded = []
    for match, path in files:
        name = f"kb/results/{path.name}"
        result = load(path, name, EXPERIMENT)
        if any(experiment.HYBRID_ARM in row["tuning"]["splits"]["tuning"]["arms"] for row in result["chunkers"]):
            load(path, name, HYBRID_EXPERIMENT)  # all rows or none
        agree(name, result["commit"][:12], match["commit"])
        with reading(name):
            page = lowered(experiment.report({**result, "rule": prose(result["rule"])}))
            if any(row["tuning"]["draft"] for row in result["chunkers"]):
                page += "\n\n**DRAFT, not a result:** the golden set was not final."
            loaded.append((result["held_out"] is None, name, f"{page}\n\n{bm25_wins(result)}"))
    # The evidence holds no date. The experiment that scored the held-out queries is the one the others refer to.
    return [page for _, _, page in sorted(loaded)]


def table(head: Sequence[str], rows: Sequence[Sequence[object]]) -> str:
    lines = [head, ["---"] * len(head), *rows]
    return "\n".join(f"| {' | '.join(map(str, line))} |" for line in lines)


def measured_cells(version: int) -> list[object]:
    """What the record of a version says: gate, documents, chunks, tokens, cost, recall, recall of BM25."""
    folder = f"kb/release/v{version}"
    loaded = {}
    for file, shape, field in (
        (measure.SUMMARY_FILE, SUMMARY, "index_version"),
        (measure.REPORT_FILE, REPORT, "version"),
    ):
        loaded[file] = load(measure.release_folder(version, RELEASES) / file, f"{folder}/{file}", shape)
        agree(f"{folder}/{file}", loaded[file][field], version)
    summary, report = loaded[measure.SUMMARY_FILE], loaded[measure.REPORT_FILE]
    gate = report["gate"]
    verdict = f"passed, tolerance {gate['tolerance']}"
    if not gate["passed"]:
        shown = gate["reasons"][: release.REASONS_SHOWN]  # the replay can give one for every place of every query
        if more := len(gate["reasons"]) - len(shown):
            shown.append(f"and {more} more, see {folder}/{measure.REPORT_FILE}")
        verdict = f"FAILED: {prose('; '.join(shown)) or 'no reason recorded'}"
    if report["evaluation"]["draft"]:
        verdict = f"DRAFT, not a result; {verdict}"
    with reading(f"{folder}/{measure.REPORT_FILE}"):
        arms = report["evaluation"]["splits"]["tuning"]["arms"]
        recall = [evaluate.hits_cell(arms[arm]["hit_at_5"]) for arm in (release.ARM, "bm25")]
    tokens = f"{summary['tokens_embedded']} ({summary['tokens_reused']})"
    return [verdict, summary["documents"], summary["chunks"], tokens, summary["cost_usd"], *recall]


def releases() -> list[str]:
    versions = []
    for path in entries(RELEASES):
        match = re.fullmatch(rf"v({NUMBER})", path.name)
        if not match or not path.is_dir():
            raise BuildError(f"kb/release/{path.name} is not the folder of a version")
        versions.append(int(match[1]))
    if not versions:
        return []

    rows, before = [], set()
    for version in sorted(versions):
        cells, end = measured_cells(version), ["none", "none", "measured, not released"]
        path = measure.release_folder(version, RELEASES) / measure.RELEASED_FILE
        if path.exists():
            name = f"kb/release/v{version}/{path.name}"
            released = load(path, name, RELEASED)
            agree(name, released["version"], version)
            end = [release.named(released["previous_version"]), released["seconds"], released["released_at"]]
            before.add(released["previous_version"])
        rows.append([f"v{version}", *cells, *end])
    head = ["Version", "Gate", "Documents", "Chunks", "Tokens embedded (reused)", "Cost of the build, USD"]
    head += ["Recall at 5 (hit@5)", "The same for BM25", "Live before", "Seconds to switch", "Released at"]
    parts = [
        table(head, rows),
        "Recall: tuning queries only, answered by S3 Vectors, with the exact 95 percent interval (Clopper-Pearson). "
        "Tokens and cost: what this build paid for. An embedding from the cache, for example of the chunking "
        "experiment, counts as reused and costs nothing again.",
    ]
    if unknown := before - {None, *versions}:
        names = ", ".join(f"v{version}" for version in sorted(unknown))
        parts.append(f"Live before a release, but without a record here: {names}.")
    return parts


def deletions(files: Sequence[tuple[re.Match, Path]]) -> list[str]:
    pages = []
    for match, path in files:
        name = f"kb/results/{path.name}"
        result = load(path, name, DELETED)
        agree(name, result["index"], contract.index_name(int(match["version"])))
        with reading(name):
            pages.append(lowered(drills.deleted_report(result)))
    return pages


def rollbacks(files: Sequence[tuple[re.Match, Path]]) -> list[str]:
    results = []
    for _, path in files:
        name = f"kb/results/{path.name}"
        results.append((load(path, name, ROLLBACK), name))
    results.sort(key=lambda one: (one[0]["measured_at"], one[1]))
    if not results:
        return []

    rows = []
    for result, name in results:
        source, target, repeat = (result[field] for field in ("from_version", "to_version", "repeat"))
        for way, start, end, planned in (("there", source, target, repeat), ("back", target, source, repeat - 1)):
            switches = [one for one in result["switches"] if one["to_version"] == end]
            found = result[way] or {"seconds": [], "median": "none", "min": "none", "max": "none"}
            if [one["seconds"] for one in switches] != found["seconds"]:
                raise BuildError(f"{name} contradicts itself: `{way}` is not what `switches` holds")
            if not planned and not switches:
                continue
            rows.append(
                [
                    result["measured_at"],
                    f"v{start} to v{end}",
                    f"{len(switches)} of {planned}",
                    ", ".join(str(one["seconds"]) for one in switches) or "none",
                    *(found[field] for field in ("median", "min", "max")),
                    ", ".join(str(one["questions"]) for one in switches) or "none",
                    f"{result['pause_seconds']} / {result['limit_seconds']}",
                    "complete" if result["complete"] else "FAILED, stopped before the end",
                ]
            )
    head = ["Measured at", "Switch", "Measured", "Seconds, every value", "Median", "Least", "Most"]
    head += ["Questions until the answer", "Pause / limit, s", "Run"]
    return [
        table(head, rows),
        "Seconds: from just before the write of the pointer to the end of the first answer from the new version.",
    ]


def poison(files: Sequence[tuple[re.Match, Path]]) -> list[str]:
    pages = []
    for match, path in files:
        name = f"kb/results/{path.name}"
        result = load(path, name, POISON)
        agree(name, result["index"], contract.index_name(int(match["version"])))
        with reading(name):
            pages.append(lowered(drills.poison_report(result)))
    return pages


def render() -> str:
    files = evidence_files()
    sections = [
        ("### Baselines", baselines(files["baseline"])),
        ("### Chunkers", chunkers(files["experiment"])),
        ("### Release history", releases()),
        ("### Deletion", deletions(files["deleted"])),
        ("### Rollback", rollbacks(files["rollback"])),
        ("### Poisoning", poison(files["poison"])),
    ]
    return "\n\n".join(part for heading, parts in sections for part in (heading, *(parts or [MISSING]))) + "\n"


# --- the README -----------------------------------------------------------------------------------


def replaced(readme: bytes, tables: str) -> bytes:
    """Bytes, so that nothing outside the markers changes, not even a line end."""
    for marker in (START, END):
        if (count := readme.count(marker)) != 1:
            raise BuildError(f"README.md must hold {marker.decode()} exactly once, it is there {count} times")
    start, end = readme.index(START) + len(START), readme.index(END)
    if end < start:
        raise BuildError(f"README.md holds {END.decode()} before {START.decode()}")
    return readme[:start] + b"\n\n" + tables.encode("utf-8") + b"\n" + readme[end:]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools.results", description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="change nothing, exit 2 when README.md is out of date")
    args = parser.parse_args(argv)

    def action() -> int:
        with reading("README.md"):
            current = README.read_bytes()
        wanted = replaced(current, render())
        if wanted == current:
            print("results: README.md is what the evidence gives")
            return 0
        if args.check:
            raise BuildError("README.md is not what the evidence gives: run python -m tools.results")
        README.write_bytes(wanted)
        print("results: README.md is rewritten between the markers")
        return 0

    return build_index.guarded("results", action)


if __name__ == "__main__":
    sys.exit(main())
