#!/usr/bin/env python3
"""Build the good and bad batches that the DuckDB check tests use (fixtures/checks/<case>/).

Deterministic: the same seed gives the same bytes. The events are ``drill_run`` events with every field of
data-interfaces-v1.md, section 4. The numbers are invented and the same for every drill, so that a median
does not depend on the mix. ``tools/make_batch.py`` builds the batches of the drills; this script only
builds the check cases.

Usage: python tools/build_check_fixtures.py [--seed 12] [--check]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ops.events import canonical_json, ndjson_line, with_content_hash  # noqa: E402

OUT = ROOT / "fixtures" / "checks"
SOURCE = "drill_results"
DT = "2026-12-23"
LANDED = datetime(2026, 12, 23, 9, 30, 0, tzinfo=timezone.utc)
REPO = "example/fixtures"
PUBLISHED = "f000000000000001"  # the batch in published.ndjson
DRILLS = ("disk-full", "oom-kill", "bad-release", "health-check-fail", "disk-full-visible")


def iso(ts: datetime) -> str:
    return ts.strftime("%Y-%m-%dT%H:%M:%S.") + f"{ts.microsecond // 1000:03d}Z"


def drill_run(run: str, drill: str, injected: datetime, detection: float, held: float, recovery: float) -> dict:
    """The payload of a passed run. Every key is there; what this kind of drill does not have is null."""
    firing = injected + timedelta(seconds=detection)
    mitigated = firing + timedelta(seconds=held)
    resolved = mitigated + timedelta(seconds=recovery)
    alert = {"alert_name": "FixtureAlert", "pending_at": iso(firing - timedelta(seconds=60)), "firing_at": iso(firing),
             "resolved_at": iso(resolved), "resolved_from": "history", "detection_seconds": detection,
             "recovery_seconds": recovery, "inject_to_firing_seconds": detection, "firing_to_mitigated_seconds": held,
             "mitigated_to_resolved_seconds": recovery}
    return {
        "run": run, "drill": drill, "passed": True, "detected": True,
        "detection_seconds": detection, "detection_from": "injected", "detection_limit_seconds": 180, "detection_within_limit": True,
        "recovery_seconds": recovery, "recovery_from": "mitigated", "recovery_limit_seconds": 90, "recovery_within_limit": True,
        "firing_at": iso(firing), "mitigated_at": iso(mitigated), "mitigated_by": "mitigated", "resolved_at": iso(resolved),
        "held_seconds": held, "approval_wait_seconds": None, "health_after_cleanup": True, "rpo_seconds": None,
        "rpo_limit_seconds": None, "rows_lost": None, "rows_late": None, "checksum_match": None, "fresh_node": None,
        "instance_changed": None, "rule_present": None, "observation_window_seconds": None, "alerts": [alert],
    }


def base_events(rng: random.Random, n: int, start_index: int = 0) -> list[dict]:
    events = []
    for i in range(n):
        idx = start_index + i
        occurred = LANDED - timedelta(minutes=rng.randint(5, 600))
        detection = round(rng.gauss(90, 8), 1)
        recovery = round(rng.gauss(12, 3), 1)
        held = float(60 + rng.randrange(16**8) % 60)
        drill = rng.choice(DRILLS)
        run = f"{DT}-{drill}-{idx}"
        ev = {
            "event_id": hashlib.sha256(canonical_json(["drill_run", REPO, run]).encode()).hexdigest(),
            "event_type": "drill_run",
            "schema_version": 1,
            "source": SOURCE,
            "source_repo": REPO,
            "source_commit": "0" * 40,
            "source_path": "fixtures/checks",
            "synthetic": True,
            "occurred_at": iso(occurred),
            "payload": drill_run(run, drill, occurred, detection, held, recovery),
        }
        events.append(with_content_hash(ev))
    return events


def moved(event: dict, days: int) -> dict:
    """The same event, so many days earlier."""
    occurred = datetime.fromisoformat(event["occurred_at"]) - timedelta(days=days)
    return with_content_hash({**event, "occurred_at": iso(occurred)})


def lines(events: list[dict], batch_id: str) -> str:
    return "".join(ndjson_line({**e, "batch_id": batch_id}) for e in events)


def files_of(case: dict) -> dict[str, str]:
    """File name -> text of one case."""
    return {"events.ndjson": lines(case["events"], case["meta"]["batch_id"]),
            "meta.json": json.dumps(case["meta"], indent=2, sort_keys=True) + "\n", **case.get("extra", {})}


def meta(batch_id: str, events: list[dict], **more) -> dict:
    occurred = sorted(e["occurred_at"] for e in events)
    return {"source": SOURCE, "dt": DT, "batch_id": batch_id, "landed_at": iso(LANDED),
            "occurred_min": occurred[0], "occurred_max": occurred[-1], "row_count": len(events), **more}


def history(rng: random.Random, n: int = 36, too_old: int = 6) -> tuple[list[dict], list[dict]]:
    """n published batches with recorded medians near the base distribution, one every 20 minutes.

    The first ``too_old`` ones lie outside the window of history_batches (30) and have medians ten times as
    large: a check that read them too would judge every batch wrongly."""
    batches, dq = [], []
    for i in range(n):
        bid = f"h{i:015x}"
        published = LANDED - timedelta(minutes=20 * (n - i))
        batches.append({"batch_id": bid, "source": SOURCE, "dt": DT, "status": "published", "row_count": 100,
                        "landed_at": iso(published - timedelta(seconds=70)), "published_at": iso(published),
                        "recorded_at": iso(published)})
        for col, mu, sd in (("detection_seconds", 90, 2.0), ("recovery_seconds", 12, 0.6)):
            dq.append({"batch_id": bid, "source": SOURCE, "dt": DT, "check_name": "distribution",
                       "event_type": "drill_run", "column_name": col, "severity": "info",
                       "failing_rows": 0, "row_count": 100, "metric_name": "median",
                       "metric_value": round(rng.gauss(mu, sd) * (10 if i < too_old else 1), 2), "limit_value": None, "recorded_at": iso(published)})
    return batches, dq


def build(seed: int) -> dict[str, dict]:
    rng = random.Random(seed)
    cases: dict[str, dict] = {}

    good = base_events(rng, 120)
    batches, dq = history(rng)
    hist = {"history.json": json.dumps({"batches": batches, "dq_results": dq}, indent=2) + "\n"}
    cases["good"] = dict(events=good, meta=meta("a1b2c3d4e5f60718", good, expect="pass"), extra=hist)

    # schema_drift, variant 1: one field renamed in every row
    renamed = []
    for e in good:
        p = dict(e["payload"])
        p["detection_secs"] = p.pop("detection_seconds")
        renamed.append(with_content_hash({**e, "payload": p}))
    cases["schema_rename"] = dict(events=renamed, meta=meta("b000000000000001", renamed, expect="block", check="schema",
                                                            column="detection_seconds"), extra=hist)

    # schema_drift, variant 2: one numeric field retyped to a string
    retyped = [with_content_hash({**e, "payload": {**e["payload"], "recovery_seconds": f'{e["payload"]["recovery_seconds"]} s'}})
               for e in good]
    cases["schema_retype"] = dict(events=retyped, meta=meta("b000000000000002", retyped, expect="block", check="schema",
                                                            column="recovery_seconds"), extra=hist)

    # null_explosion: one required field blank (null) in 90 percent of rows; the key stays
    nulled = []
    for i, e in enumerate(good):
        p = dict(e["payload"])
        if i % 10 != 0:
            p["run"] = None
        nulled.append(with_content_hash({**e, "payload": p}))
    cases["null_explosion"] = dict(events=nulled, meta=meta("b000000000000003", nulled, expect="block",
                                                            check="completeness", column="run"), extra=hist)

    # unit_change: one numeric field multiplied by 1000
    unit = [with_content_hash({**e, "payload": {**e["payload"], "detection_seconds": round(e["payload"]["detection_seconds"] * 1000, 1)}})
            for e in good]
    cases["unit_change"] = dict(events=unit, meta=meta("b000000000000004", unit, expect="block", check="distribution",
                                                       column="detection_seconds"), extra=hist)

    # unit_change without history: the same bytes, no history -> warn only
    cases["unit_change_no_history"] = dict(events=unit, meta=meta("b000000000000005", unit, expect="warn",
                                                                  check="distribution", column="detection_seconds"))

    # late_data: every event three days old at landing -> warn
    late = [moved(e, days=3) for e in good]
    cases["late_data"] = dict(events=late, meta=meta("b000000000000006", late, expect="warn", check="timeliness",
                                                     column="occurred_at"), extra=hist)

    # too old / future: blocks of the timeliness check
    old = [moved(e, days=40) for e in good[:10]]
    fut = [with_content_hash({**e, "occurred_at": iso(LANDED + timedelta(hours=2))}) for e in good[10:15]]
    cases["timeliness_block"] = dict(events=old + fut, meta=meta("b000000000000007", old + fut, expect="block",
                                                                 check="timeliness", column="occurred_at"), extra=hist)

    # uniqueness: 3 events of a published batch re-sent with a changed value (same event_id)
    published = base_events(rng, 50, start_index=5000)
    conflict = [with_content_hash({**e, "payload": {**e["payload"], "recovery_within_limit": False}}) for e in published[:3]]
    rest = base_events(rng, 20, start_index=9000)
    cases["uniqueness_conflict"] = dict(events=conflict + rest, meta=meta("b000000000000008", conflict + rest, expect="block",
                                                                          check="uniqueness", column="event_id",
                                                                          published_batch_id=PUBLISHED),
                                        extra={**hist, "published.ndjson": lines(published, PUBLISHED)})

    # duplicate_batch: the same events as the published batch, byte-identical content -> pass, 0 new rows
    cases["duplicate_events"] = dict(events=published, meta=meta("b000000000000009", published, expect="pass",
                                                                 published_batch_id=PUBLISHED),
                                     extra={**hist, "published.ndjson": lines(published, PUBLISHED)})

    # control: valid but unusual shape: 7 rows, a little faster than usual, still inside the spread
    control = [with_content_hash({**e, "payload": {**e["payload"], "detection_seconds": round(e["payload"]["detection_seconds"] - 4, 1)}})
               for e in base_events(rng, 7, start_index=7000)]
    cases["control_unusual_shape"] = dict(events=control, meta=meta("b00000000000000a", control, expect="pass"), extra=hist)

    return cases


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seed", type=int, default=12)
    ap.add_argument("--check", action="store_true", help="exit 1 if the fixtures on disk differ from this seed")
    args = ap.parse_args()
    cases = build(args.seed)
    if args.check:
        bad = [f"{name}/{file}" for name, case in cases.items() for file, text in files_of(case).items()
               if not (OUT / name / file).exists() or (OUT / name / file).read_text(encoding="utf-8") != text]
        if bad:
            print("fixtures differ:", ", ".join(bad))
            return 1
        print(f"{len(cases)} check fixtures up to date")
        return 0
    for name, case in cases.items():
        (OUT / name).mkdir(parents=True, exist_ok=True)
        for file, text in files_of(case).items():
            (OUT / name / file).write_text(text, encoding="utf-8", newline="\n")
    print(f"{len(cases)} check fixtures written to {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
