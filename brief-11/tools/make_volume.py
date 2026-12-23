"""Generate a large set of `tool_call` events from real runs, for the volume test (phase B11).

    python -m tools.make_volume                              # 1,000,000 events to build/volume/
    python -m tools.make_volume --events 2000 --days 3       # a small set
    python -m tools.make_volume --record                     # also store the checksum in make_volume.json

Run it from brief-11/. No AWS. Every event has synthetic = true and the source `synthetic_volume`; there
is one object per day, in the layout of the raw bucket. Only this file and make_volume.json (seed and
checksum) are committed, never the output.

What is real and what is made up:
- Template: a recorded run of the source agent_b05 in fixtures/raw/, drawn with equal chance. Tools, their
  order, status, argument hashes and the seconds between steps are copied from it.
- Made up: the time of the run (uniform within a day), agent_run_id `synthetic/<seed>/<number>`, the tool
  call ID, and duration_ms. No source records a duration. It is TYPICAL_MS of the tool times a factor drawn
  from SPREAD_PERCENT, and null for a tool that nothing executes. It says nothing about the real tools.

The numbers are drawn as integers only, so every platform gives the same bytes.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import shutil
import sys
import time
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from collectors.common import (ROOT, canonical_json, digest, event_id, format_time, load_sources, object_path,
                               problems, seal, sort_key)

SOURCE = "synthetic_volume"
TEMPLATES = ROOT / "fixtures" / "raw" / "source=agent_b05"
RECORD = Path(__file__).with_suffix(".json")
SEED = 20261223
EVENTS = 1_000_000
START = date(2026, 10, 1)
MAX_DAYS = 60  # an Athena write takes at most 100 partitions
VALIDATED = 500  # events checked against the contract; checking all of them would take most of the time
TYPICAL_MS = {"node_disk": 220, "node_kernel": 260, "k8s_workload": 340, "k8s_release": 310, "backup_status": 180}
SPREAD_PERCENT = (55, 65, 72, 78, 83, 88, 92, 96, 100, 104, 109, 115, 122, 131, 142, 158, 182, 225, 340, 900)


def load_templates(folder: Path = TEMPLATES) -> list[list[tuple[int, dict]]]:
    """Runs with at least one tool call; each event with its seconds after the first one of the run."""
    runs = defaultdict(list)
    for path in sorted(folder.rglob("events.ndjson")):
        for line in path.read_bytes().splitlines():
            event = json.loads(line)
            if event["event_type"] == "tool_call":
                runs[event["payload"]["agent_run_id"]].append(event)
    if not runs:
        raise SystemExit(f"no tool_call events below {folder.name}: collect the fixtures first")
    templates = []
    for _, events in sorted(runs.items()):
        events.sort(key=lambda e: (e["payload"]["step"], e["payload"]["call_index"]))
        times = [datetime.fromisoformat(e["occurred_at"]) for e in events]
        templates.append([(round((t - times[0]).total_seconds()), e) for t, e in zip(times, events)])
    return templates


def day_events(rng: random.Random, templates: list, source: dict, seed: int, day: date, quota: int, number: int):
    """Whole runs until the day has `quota` events. Returns the sealed events and the next run number."""
    midnight = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
    events = []
    while len(events) < quota:
        run = templates[rng.randrange(len(templates))]
        start = midnight + timedelta(seconds=rng.randrange(86_400 - run[-1][0]))  # a run never crosses midnight
        run_id = f"synthetic/{seed}/{number}"
        number += 1
        for offset, template in run:
            old = template["payload"]
            step, index, tool = old["step"], old["call_index"], old["gen_ai_tool_name"]
            duration = None
            if old["status"] != "not_executed":
                duration = TYPICAL_MS[tool] * SPREAD_PERCENT[rng.randrange(len(SPREAD_PERCENT))] // 100
            events.append(seal({
                **template,
                "event_id": event_id("tool_call", template["source_repo"], [run_id, step, index]),
                "source": SOURCE,
                "occurred_at": format_time(start + timedelta(seconds=offset)),
                "synthetic": True,
                "payload": {**old, "agent_run_id": run_id, "duration_ms": duration,
                            "gen_ai_tool_call_id": f"synthetic_{number - 1}_{step}_{index}"},
            }, source["revision"]))
    return sorted(events, key=sort_key), number


def generate(out: Path, seed: int, events: int, start: date, days: int, templates_folder: Path = TEMPLATES) -> dict:
    """Write the set day by day, so that only one day is in memory. Returns what make_volume.json holds."""
    if not 1 <= days <= MAX_DAYS or events < days:
        raise SystemExit(f"--days must be 1 to {MAX_DAYS} and not more than --events")
    source = load_sources()[SOURCE]
    templates = load_templates(templates_folder)
    if {e["source_commit"] for run in templates for _, e in run} != {source["commit"]}:
        raise SystemExit("the templates come from another commit than sources.yaml names")
    folder = Path(out) / f"source={SOURCE}"
    if folder.exists():
        shutil.rmtree(folder)
    rng = random.Random(seed)
    hashes, total, size, number = {}, 0, 0, 1
    for i in range(days):
        quota = events * (i + 1) // days - events * i // days
        rows, number = day_events(rng, templates, source, seed, start + timedelta(days=i), quota, number)
        if i == 0:
            for event in rows[:VALIDATED]:
                if problems(event):
                    raise SystemExit(f"a generated event breaks its contract: {'; '.join(problems(event))}")
        name = object_path(rows[0])
        data = "".join(canonical_json(e) + "\n" for e in rows).encode("ascii")
        (Path(out) / name).parent.mkdir(parents=True)
        (Path(out) / name).write_bytes(data)
        hashes[name] = hashlib.sha256(data).hexdigest()
        total += len(rows)
        size += len(data)
    return {
        "seed": seed, "events_requested": events, "start": start.isoformat(), "days": days,
        "events": total, "runs": number - 1, "objects": len(hashes), "bytes": size, "sha256": digest(hashes),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0], allow_abbrev=False)
    parser.add_argument("--seed", type=int, default=SEED)
    parser.add_argument("--events", type=int, default=EVENTS, help="at least this many (default: %(default)s)")
    parser.add_argument("--start", type=date.fromisoformat, default=START, help="first day (default: %(default)s)")
    parser.add_argument("--days", type=int, default=MAX_DAYS)
    parser.add_argument("--out", type=Path, default=ROOT / "build" / "volume")
    parser.add_argument("--record", action="store_true", help="store the result in tools/make_volume.json")
    args = parser.parse_args(argv)
    began = time.monotonic()
    result = generate(args.out, args.seed, args.events, args.start, args.days)
    print(json.dumps(result, indent=2))
    print(f"{time.monotonic() - began:.0f} s", file=sys.stderr)
    if args.record:
        RECORD.write_bytes((json.dumps(result, indent=2) + "\n").encode("ascii"))
    elif RECORD.exists():
        recorded = json.loads(RECORD.read_text(encoding="ascii"))
        inputs = ("seed", "events_requested", "start", "days")
        if all(recorded[k] == result[k] for k in inputs):
            if recorded != result:
                print("FAILED: the output differs from tools/make_volume.json", file=sys.stderr)
                return 1
            print("same as tools/make_volume.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
