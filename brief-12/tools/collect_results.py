#!/usr/bin/env python3
"""Committed drill results as batches of the source data_drill_results, offline (PLAN.md D21, Q10).

    python tools/collect_results.py --commit <full hash> --out build/results-batches
    python tools/collect_results.py --commit <full hash> --after <full hash> --out ...   # only the results since then

One result file under results/data-drills/ or its recovery/ is one event `data_drill_run`. The files come from the
Git objects of that commit, never from the working tree, and the commit is stored in every event. So collect from
a commit that is on GitHub: a hash that a rewrite of the history removes later leads nowhere.

One UTC day of runs is one batch, in a folder that tools/send_batch.py takes (events.ndjson and batch.json). Envelope,
hashes and contracts are those of Brief 11's collectors (brief-11/collectors/common.py); the payload is built in
ops/drill_event.py. The same commits give the same bytes. This tool calls no AWS service and sends nothing.

--after is the commit of the last collection. Without it every result is collected again. That does no harm, because
an event that is published already is not inserted twice, but the batch then looks like a duplicate one. A result
that changed since --after stops the tool: results are never edited.

Exit code: 0 written or nothing new, 1 refused, 2 wrong command line.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path, PurePosixPath

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = ROOT.parent
sys.path[:0] = [str(ROOT), str(REPOSITORY / "brief-11")]

from collectors.common import CollectError, GitRepo, batches, load_sources, make_event  # noqa: E402

from ops.drill_event import EVENT_TYPE, SOURCE, natural_key, occurred_at, payload  # noqa: E402
from ops.events import object_sha256  # noqa: E402

FOLDER = "brief-12/results/data-drills/"
RESULT = re.compile(re.escape(FOLDER) + r"(recovery/)?[^/]+\.json")  # not evidence/
SCHEMA = ROOT / "drills" / "data" / "result.schema.json"
EVENTS, MANIFEST = "events.ndjson", "batch.json"


def read_results(repo: GitRepo) -> dict[str, dict]:
    return repo.read_json(p for p in repo.paths(FOLDER) if RESULT.fullmatch(p))


def new_results(now: dict[str, dict], before: dict[str, dict]) -> dict[str, dict]:
    changed = sorted(p for p, result in before.items() if now.get(p) != result)
    if changed:
        raise CollectError(f"{changed[0]} was changed or removed since --after; results are never edited")
    return {p: result for p, result in now.items() if p not in before}


def collect(source: dict, results: dict[str, dict]) -> list[dict]:
    validator = Draft202012Validator(json.loads(SCHEMA.read_text(encoding="utf-8")))
    events = []
    for path, result in results.items():
        wrong = sorted({f"{'/'.join(map(str, e.absolute_path)) or '.'} breaks {e.validator}" for e in validator.iter_errors(result)})
        if wrong:  # fields and rules only: a value can be a text of the owner
            raise CollectError(f"{path}: {'; '.join(wrong)}")
        if result["run"] != PurePosixPath(path).stem:
            raise CollectError(f"{path}: the field run differs from the file name")
        try:
            started = occurred_at(result)
        except ValueError:
            raise CollectError(f"{path}: no time in the name of the run") from None
        # A drill run is a real run, also when its batch was synthetic.
        events.append(make_event(source, EVENT_TYPE, natural_key(result), started, path, payload(result), synthetic=False))
    return events


def write(objects: dict[str, bytes], out: Path) -> list[Path]:
    """One folder for each object, named by its batch."""
    folders = []
    for path, body in objects.items():
        source, dt, batch = (part.partition("=")[2] for part in PurePosixPath(path).parts[:3])
        manifest = {"schema": 1, "source": source, "dt": dt, "batch_id": batch, "key": f"incoming/{path}",
                    "object_sha256": object_sha256(body), "row_count": body.count(b"\n"), "bytes": len(body)}
        folder = out / f"{dt}-{batch}"
        folder.mkdir(parents=True)
        (folder / EVENTS).write_bytes(body)
        (folder / MANIFEST).write_bytes((json.dumps(manifest, indent=2) + "\n").encode("ascii"))
        folders.append(folder)
    return folders


def main(argv: list[str] | None = None, repository: Path = REPOSITORY, open_commit=GitRepo) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0], allow_abbrev=False)
    parser.add_argument("--commit", required=True, help="full hash of the commit with the results")
    parser.add_argument("--after", help="full hash of the commit of the last collection")
    parser.add_argument("--out", type=Path, required=True, help="folder for the batches; it must be new or empty")
    args = parser.parse_args(argv)
    if args.out.exists() and (not args.out.is_dir() or any(args.out.iterdir())):
        parser.error("--out must be new or empty")
    try:
        entry = {**load_sources()[SOURCE], "commit": args.commit}
        before = read_results(open_commit(repository, args.after)) if args.after is not None else {}
        results = new_results(read_results(open_commit(repository, args.commit)), before)
        objects = batches(collect(entry, results), entry["revision"])
    except CollectError as err:
        print(f"REFUSED: {err}", file=sys.stderr)
        return 1
    if not objects:
        print("no new result at this commit, nothing written")
        return 0
    for folder in write(objects, args.out):
        print(f"{folder.name}: {(folder / EVENTS).read_bytes().count(bytes([10]))} events")
    return 0


if __name__ == "__main__":
    sys.exit(main())
