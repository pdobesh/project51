"""The manifest of an index version of Brief 13 as raw batches: one file per day of `occurred_at` and batch. No AWS.

    python -m tools.split_manifest ../brief-13/kb/release/v1/manifest.ndjson --out build/kb
    python -m tools.load_raw --check --folder build/kb

A manifest holds one event `kb_chunk_indexed` per chunk, with many commits and days; an object of the raw bucket holds
one day and one batch. The lines are written unchanged. tools/load_raw.py checks and uploads the folder.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from collectors.common import object_path
from tools.load_raw import RELATIVE

SOURCE, EVENT_TYPE = "kb_index", "kb_chunk_indexed"


class Refused(Exception):
    pass


def split(manifests: list[Path]) -> dict[str, list[bytes]]:
    """relative path -> lines, in the order of the manifests."""
    files: dict[str, list[bytes]] = {}
    for manifest in manifests:
        for number, line in enumerate(manifest.read_bytes().splitlines(keepends=True), start=1):
            try:
                event = json.loads(line)
                if (event["source"], event["event_type"]) != (SOURCE, EVENT_TYPE):
                    raise Refused(f"{manifest}, line {number}: not an event {EVENT_TYPE} of the source {SOURCE}")
                relative = object_path(event)
                if not RELATIVE.fullmatch(relative):  # its parts come from the file and become a path here
                    raise Refused(f"{manifest}, line {number}: occurred_at or batch_id has the wrong form")
                files.setdefault(relative, []).append(line)
            except (ValueError, KeyError, TypeError):
                raise Refused(f"{manifest}, line {number}: not an event") from None
    if not files:
        raise Refused("the manifests are empty")
    return files


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(allow_abbrev=False, description="Split manifests of Brief 13 into raw batches.")
    parser.add_argument("manifests", type=Path, nargs="+")
    parser.add_argument("--out", type=Path, required=True, help="a folder that does not exist yet or is empty")
    args = parser.parse_args(argv)
    try:
        if args.out.exists() and any(args.out.iterdir()):
            raise Refused(f"{args.out} is not empty: an old batch in it would be uploaded too")
        files = split(args.manifests)
    except (Refused, OSError) as exc:
        print(f"Refused: {exc}", file=sys.stderr)
        return 1
    for relative, lines in sorted(files.items()):
        path = args.out / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"".join(lines))
    print(f"{len(files)} files with {sum(map(len, files.values()))} events in {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
