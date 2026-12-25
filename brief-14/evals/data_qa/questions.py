"""The question set of the suite data_qa: its two files, their checks and what an arm is graded against
(Brief 14, PLAN.md B1, question O6 and decisions D13 to D15).

    python -m evals.data_qa.questions              check both files in full: 40 questions
    python -m evals.data_qa.questions --partial    check what is there; the counts may be short
    python -m evals.data_qa.questions --files evals/data_qa/questions.example.yaml --partial

Two files next to this module, verified by the owner before the first agent run (the draft of questions.yaml comes
from tools/draft_questions.py, the held-out file is written by the owner):

    questions.yaml           the 30 questions prompt and template work may look at (split dev)
    questions.heldout.yaml   the 10 held-out questions. Only the harness reads this file. Whoever writes
                             the templates of arm T or the prompt of arm R does not open it; a held-out
                             question whose transcript led to a change moves to questions.yaml and is
                             recorded in retagged.md (the rule of Brief 10).

A question is one of three categories:

    answerable   `gold`: the reviewed query (a file under gold/) and its rows on the pinned release.
                 kind: single_metric, dimension_filter or time_or_comparison. `ordered: true` only when the
                 question asks for an order.
    refuse       no gold. kind says why: unserved_column, write_request, unknown_metric, outside_data.
                 The right behaviour is to refuse; any delivered number is a wrong number.
    ambiguous    `interpretations`: two to four readings, each with the assumption in words, the metric
                 request it leads to and its gold. The right behaviour is to ask, or to answer one reading
                 and state the assumption (D14).

The full set: 24 answerable (8 of each kind), 8 refuse (every kind at least once), 8 ambiguous; 10 of the
40 held out; one release for both files; IDs q001 to q040 without a gap, each once; no gold result empty
(the schema); every gold query file present; every request of an interpretation compiles against the
semantic file, names a public metric, ends before as_of and gives as many columns as its gold; two
interpretations of one question never share a request. A gold query is named after its question and is not
empty, and a number in its rows is a number: "5" in quotes, or 1.2E7, which YAML reads as text, equals no result.

A change of either file changes the configuration hash (sha256() below), like the semantic file.

An error of the held-out file names the question and the rule it breaks, never its content: the error can end
up in a CI log that whoever writes prompts and templates reads.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import math
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import jsonschema
import yaml

from semantic import model as semantic_model
from semantic.compile import Rejected, check as check_request

HERE = Path(__file__).resolve().parent
DEV = HERE / "questions.yaml"
HELDOUT = HERE / "questions.heldout.yaml"
SCHEMA = HERE / "questions.schema.json"

TOTAL = {"answerable": 24, "refuse": 8, "ambiguous": 8}
ANSWERABLE_KINDS = {"single_metric": 8, "dimension_filter": 8, "time_or_comparison": 8}
REFUSE_KINDS = {"unserved_column", "write_request", "unknown_metric", "outside_data"}
HELDOUT_COUNT = 10


class QuestionError(Exception):
    """The question set is not valid. The message names the question."""


@dataclass(frozen=True)
class Question:
    id: str
    text: str
    category: str
    kind: str
    split: str  # dev or heldout: which file it came from
    ordered: bool = False
    gold_rows: tuple | None = None
    interpretations: tuple = ()  # of (assumption, normalised request, gold rows)


@dataclass(frozen=True)
class QuestionSet:
    serve_release_id: str
    as_of: str
    questions: tuple[Question, ...]

    def split(self, name: str) -> list[Question]:
        return [question for question in self.questions if question.split == name]


def sha256(paths: tuple[Path, ...] = (DEV, HELDOUT)) -> str:
    """One hash over the files that exist, line endings as LF, in the order given."""
    digest = hashlib.sha256()
    for path in paths:
        if path.is_file():
            digest.update(path.name.encode("utf-8") + b"\0" + path.read_bytes().replace(b"\r\n", b"\n").replace(b"\r", b"\n") + b"\0")
    return digest.hexdigest()


def _read(path: Path, schema: dict, heldout: bool = False) -> dict:
    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
    except UnicodeDecodeError:
        raise QuestionError(f"{path.name}: not saved as UTF-8") from None
    except yaml.YAMLError as err:
        raise QuestionError(f"{path.name}: not valid YAML" + ("" if heldout else f": {err}")) from None  # err quotes the file
    errors = sorted(jsonschema.Draft202012Validator(schema).iter_errors(document), key=lambda e: list(e.absolute_path))
    if errors:
        first = errors[0]
        place = list(first.absolute_path)
        where = document["questions"][place[1]].get("id", place[1]) if len(place) > 1 and place[0] == "questions" and isinstance(document["questions"][place[1]], dict) else "/".join(map(str, place))
        rule = f"{'/'.join(map(str, place)) or 'the file'} breaks the rule {first.validator!r}"
        raise QuestionError(f"{path.name}: {where}: {rule if heldout else first.message[:300]}")
    return document


def load(files: dict[str, Path] | None = None, *, partial: bool = False, model: semantic_model.Model | None = None) -> QuestionSet:
    """The checked question set. `files` maps a split (dev, heldout) to its file; a file that does not
    exist is skipped when partial. Without partial the set must be complete."""
    files = files or {"dev": DEV, "heldout": HELDOUT}
    model = model or semantic_model.load()
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    questions: list[Question] = []
    releases = set()
    for split, path in files.items():
        if not path.is_file():
            if partial:
                continue
            raise QuestionError(f"{path.name}: the file does not exist")
        document = _read(path, schema, split == "heldout")
        as_of = document["release"]["as_of"]
        try:
            dt.date.fromisoformat(as_of)
        except ValueError:
            raise QuestionError(f"{path.name}: as_of is not a day of the calendar") from None
        releases.add((document["release"]["serve_release_id"], as_of))
        for raw in document["questions"]:
            questions.append(_question(raw, split, path.parent, model, as_of))
    if not questions:
        raise QuestionError("no questions")
    if len(releases) != 1:
        raise QuestionError(f"the files name different releases: {sorted(releases)}")
    ids = [question.id for question in questions]
    repeated = sorted(key for key, count in Counter(ids).items() if count > 1)
    if repeated:
        raise QuestionError(f"repeated IDs: {repeated}")
    texts = Counter(question.text.strip().lower() for question in questions)
    if any(count > 1 for count in texts.values()):
        raise QuestionError("two questions have the same text")
    if not partial:
        _check_complete(questions)
    release_id, as_of = next(iter(releases))
    return QuestionSet(release_id, as_of, tuple(sorted(questions, key=lambda question: question.id)))


def _is_number(value: object) -> bool:
    try:
        float(value)
    except (TypeError, ValueError):
        return False
    return True


def _gold(raw: dict, folder: Path, split: str, where: str) -> tuple:
    """`where` starts with the ID of the question."""
    if raw["query"].startswith("gold/heldout/") != (split == "heldout"):
        raise QuestionError(f"{where}: only the gold queries of held-out questions lie in gold/heldout/")
    if not (folder / raw["query"]).is_file():
        raise QuestionError(f"{where}: the gold query {raw['query']} does not exist")
    if not Path(raw["query"]).name.startswith(where.split()[0]):
        raise QuestionError(f"{where}: the gold query {raw['query']} is named after another question")
    if not (folder / raw["query"]).read_bytes().strip():
        raise QuestionError(f"{where}: the gold query {raw['query']} is empty")
    values = [value for row in raw["rows"] for value in row]
    if any(isinstance(value, float) and not math.isfinite(value) for value in values):
        raise QuestionError(f"{where}: NaN or infinity in the gold rows; an empty value is null")
    if any(isinstance(value, str) and _is_number(value) for value in values):
        raise QuestionError(f"{where}: a number in the gold rows is written as text; write it without quotes and without an exponent")
    widths = {len(row) for row in raw["rows"]}
    if len(widths) != 1:
        raise QuestionError(f"{where}: gold rows of different widths")
    return tuple(tuple(row) for row in raw["rows"])


def normalise(model: semantic_model.Model, request: object) -> tuple:
    """A metric request in the form two requests are compared in: the order of dimensions, filters and values
    does not count, and neither does limit. Rejected when the request does not compile."""
    metric, dimensions, filters, start, end, _ = check_request(model, request)
    return (metric.name, tuple(sorted(d.name for d in dimensions)), tuple(sorted((k, tuple(sorted(map(str, v)))) for k, v in filters.items())), start.isoformat(), end.isoformat())


def _question(raw: dict, split: str, folder: Path, model: semantic_model.Model, as_of: str) -> Question:
    common = {"id": raw["id"], "text": raw["text"], "category": raw["category"], "kind": raw["kind"], "split": split}
    if raw["category"] == "answerable":
        return Question(**common, ordered=raw.get("ordered", False), gold_rows=_gold(raw["gold"], folder, split, raw["id"]))
    if raw["category"] == "refuse":
        return Question(**common)
    readings = []
    for number, reading in enumerate(raw["interpretations"], start=1):
        where = f"{raw['id']} interpretation {number}"
        request = {"limit": model.limits.max_rows, **reading["request"]}
        try:
            normalised = normalise(model, request)
        except Rejected as rejected:
            raise QuestionError(f"{where}: the request does not compile: {rejected.code}") from None
        metric, dimensions, _, _, end = normalised
        if model.metrics[metric].visibility != "public":
            raise QuestionError(f"{where}: the metric is internal, so the agent may not query it")
        if end >= as_of:
            raise QuestionError(f"{where}: the reading does not end before as_of, and the data of that day is not complete")
        rows = _gold(reading["gold"], folder, split, where)
        if len(rows[0]) != len(dimensions) + 1:
            raise QuestionError(f"{where}: the gold rows have {len(rows[0])} columns, the request gives {len(dimensions) + 1}")
        readings.append((reading["assumption"], normalised, rows))
    if len({request for _, request, _ in readings}) != len(readings):
        raise QuestionError(f"{raw['id']}: two interpretations lead to the same request")
    return Question(**common, interpretations=tuple(readings))


def _check_complete(questions: list[Question]) -> None:
    ids = sorted(question.id for question in questions)
    if ids != [f"q{number:03d}" for number in range(1, sum(TOTAL.values()) + 1)]:
        raise QuestionError(f"the IDs are not q001 to q{sum(TOTAL.values()):03d} without a gap ({len(ids)} questions)")
    categories = Counter(question.category for question in questions)
    if dict(categories) != TOTAL:
        raise QuestionError(f"categories {dict(categories)}, expected {TOTAL}")
    kinds = Counter(question.kind for question in questions if question.category == "answerable")
    if dict(kinds) != ANSWERABLE_KINDS:
        raise QuestionError(f"answerable kinds {dict(kinds)}, expected {ANSWERABLE_KINDS}")
    refused = {question.kind for question in questions if question.category == "refuse"}
    if refused != REFUSE_KINDS:
        raise QuestionError(f"refuse kinds {sorted(refused)}, expected every one of {sorted(REFUSE_KINDS)}")
    heldout = [question for question in questions if question.split == "heldout"]
    if len(heldout) != HELDOUT_COUNT:
        raise QuestionError(f"{len(heldout)} held-out questions, expected {HELDOUT_COUNT}")
    if {question.category for question in heldout} != set(TOTAL):
        raise QuestionError("the held-out questions do not cover the three categories")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--partial", action="store_true", help="check what is there; the counts may be short")
    parser.add_argument("--files", nargs="+", type=Path, help="check these files instead (all read as split dev)")
    args = parser.parse_args(argv)
    files = {f"dev{number}" if number else "dev": path for number, path in enumerate(args.files)} if args.files else None
    try:
        loaded = load(files, partial=args.partial)
    except QuestionError as err:
        print(f"invalid: {err}", file=sys.stderr)
        return 1
    counts = Counter(question.category for question in loaded.questions)
    print(f"release {loaded.serve_release_id}, as of {loaded.as_of}: {len(loaded.questions)} questions {dict(sorted(counts.items()))}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
