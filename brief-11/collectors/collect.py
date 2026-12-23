"""Collect raw events from the pinned commits of the source repositories.

    python -m collectors.collect --clones /mnt/c/pokusy                    # every source, to build/raw
    python -m collectors.collect --clones /mnt/c/pokusy --source drills_b03 --out build/raw

Run it from brief-11/. `--clones` is the folder with the local clones named in sources.yaml. The
collectors read Git objects of the pinned commits, never a working tree, never AWS. The folder of a
collected source is replaced. The same pins give the same bytes.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import sys
from collections import Counter
from pathlib import Path

from collectors.common import ROOT, CollectError, GitRepo, batches, digest, load_sources, write_source


def collect_source(source: dict, clones: Path) -> dict[str, bytes]:
    module = importlib.import_module(f"collectors.{source['collector']}")
    events = module.collect(source, GitRepo(Path(clones) / source["clone"], source["commit"]))
    return batches(events, source["revision"])


def main(argv: list[str] | None = None) -> int:
    sources = {name: s for name, s in load_sources().items() if s["collector"]}
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0], allow_abbrev=False)
    parser.add_argument("--clones", type=Path, required=True, help="folder with the local clones of the source repositories")
    parser.add_argument("--source", action="append", choices=sorted(sources), help="may be given more than once; default: all")
    parser.add_argument("--out", type=Path, default=ROOT / "build" / "raw")
    args = parser.parse_args(argv)
    try:
        # Collect everything first: an error in one source leaves the old output untouched.
        collected = {name: collect_source(sources[name], args.clones) for name in args.source or sources}
    except CollectError as exc:
        print(f"STOPPED: {exc}", file=sys.stderr)
        return 1
    for name, objects in collected.items():
        write_source(args.out, name, objects)
        types: Counter = Counter()
        for data in objects.values():
            for line in data.splitlines():
                event = json.loads(line)
                types[event["event_type"] + (" (synthetic)" if event["synthetic"] else "")] += 1
        counts = ", ".join(f"{n} {t}" for t, n in sorted(types.items())) or "no event"
        size = sum(map(len, objects.values()))
        print(f"{name}: {counts}; {len(objects)} objects, {size} bytes, "
              f"sha256 {digest({path: hashlib.sha256(data).hexdigest() for path, data in objects.items()})}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
