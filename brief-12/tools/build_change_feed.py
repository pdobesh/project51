#!/usr/bin/env python3
"""Build the synthetic change feed of dim_drill (handover/brief-11/change-feed/fixtures/).

The story is fixed, so that the feed always holds the interesting cases; the seed gives the batch IDs,
the times, the limits and the order of the lines in a batch. The same seed gives the same bytes.
The values are made up: they are not the limits of the lab's drills.

Usage: python tools/build_change_feed.py [--seed 12] [--check]
"""

from __future__ import annotations

import argparse
import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ops.events import ndjson_line  # noqa: E402

OUT = ROOT / "handover" / "brief-11" / "change-feed" / "fixtures" / "change_feed" / "dim_drill_changes"
START = datetime(2026, 12, 1, 8, 0, 0, tzinfo=timezone.utc)

# The operations at the source; the position is the sequence number, from 1.
STORY = [
    ("insert", "bad-release"),
    ("insert", "disk-full"),
    ("insert", "oom-kill"),
    ("update", "disk-full"),      # 4: second change of one drill in the first batch
    ("insert", "restore-db"),
    ("update", "oom-kill"),       # 6: arrives one batch late
    ("delete", "bad-release"),    # 7: deleted and
    ("update", "oom-kill"),
    ("insert", "bad-release"),    # 9: created again before a run could see the delete
    ("delete", "restore-db"),     # 10: this delete is seen
    ("insert", "silent-stop"),
    ("insert", "restore-db"),     # 12: created again after a run saw the delete
    ("delete", "silent-stop"),    # 13: stays deleted
]
# Sequence numbers in each delivered batch.
BATCHES = [
    [1, 2, 3, 4],
    [4, 5, 7, 8],    # 4 again, 6 missing: the feed is held after 5
    [6, 9],          # the missing one
    [10, 11],
    [10, 11],        # the same batch again under a new ID
    [12, 13],
]
MEASURES_DETECTION = {"bad-release": "injected", "disk-full": "injected", "oom-kill": "killed", "silent-stop": "last_success"}
RECOVERY_FROM = {"oom-kill": "killed", "restore-db": "disaster"}


def build_changes(rng: random.Random) -> list[dict]:
    changes, at = [], START
    for seq, (op, drill) in enumerate(STORY, start=1):
        at += timedelta(milliseconds=rng.randrange(3_600_000, 80_000_000))
        change = {
            "change_seq": seq,
            "op": op,
            "changed_at": at.strftime("%Y-%m-%dT%H:%M:%S.") + f"{at.microsecond // 1000:03d}Z",
            "drill": drill,
            "source_repo": None,
            "detection_from": None,
            "detection_limit_seconds": None,
            "recovery_from": None,
            "recovery_limit_seconds": None,
            "synthetic": True,
        }
        if op != "delete":      # an insert and an update carry the whole row
            change["source_repo"] = "example/drills"
            change["recovery_from"] = RECOVERY_FROM.get(drill, "mitigated")
            change["recovery_limit_seconds"] = 30 * rng.randrange(2, 40)
            if drill in MEASURES_DETECTION:
                change["detection_from"] = MEASURES_DETECTION[drill]
                change["detection_limit_seconds"] = 30 * rng.randrange(2, 40)
        changes.append(change)
    return changes


def build(seed: int) -> dict[str, str]:
    """batch ID -> content of changes.ndjson, in the order of delivery."""
    rng = random.Random(seed)
    changes = build_changes(rng)
    files = {}
    for numbers in BATCHES:
        batch_id = f"{rng.getrandbits(64):016x}"
        lines = [ndjson_line({**changes[n - 1], "batch_id": batch_id}) for n in numbers]
        rng.shuffle(lines)
        files[batch_id] = "".join(lines)
    return files


def differences(files: dict[str, str], out: Path = OUT) -> list[str]:
    want = {f"batch={batch_id}/changes.ndjson": text.encode("utf-8") for batch_id, text in files.items()}
    have = {p.relative_to(out).as_posix(): p.read_bytes() for p in out.rglob("*") if p.is_file()}
    return sorted(name for name in want.keys() | have.keys() if want.get(name) != have.get(name))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seed", type=int, default=12)
    ap.add_argument("--check", action="store_true", help="exit 1 if the files on disk differ from this seed")
    args = ap.parse_args()
    files = build(args.seed)
    if not args.check:
        for batch_id, text in files.items():
            path = OUT / f"batch={batch_id}" / "changes.ndjson"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(text.encode("utf-8"))
    bad = differences(files)
    if bad:     # after a write: files of another seed, which are for a person to delete
        print("change feed differs:", ", ".join(bad))
        return 1
    print(f"{len(files)} change feed batches {'up to date' if args.check else 'written'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
