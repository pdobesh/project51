"""Collector for the platform failure drills of Briefs 3 and 4: one result file is one `drill_run`.

Field rules: data-interfaces-v1.md, section 4. Dropped on purpose: notes, leftovers, evidence paths,
backup key, checksums, forecasts.
"""

from __future__ import annotations

import re
from pathlib import PurePosixPath

from collectors.common import CollectError, GitRepo, make_event, seconds, seconds_between, utc_ms

RESULT = re.compile(r"results/[^/]+\.json")  # not results/evidence/
SILENT_STOP_ALERT = "BackupTooOld"  # a constant in project44: tools/drill.py:425

PAYLOAD = (
    "run", "drill", "passed", "detected", "detection_seconds", "detection_from", "detection_limit_seconds",
    "detection_within_limit", "recovery_seconds", "recovery_from", "recovery_limit_seconds", "recovery_within_limit",
    "firing_at", "mitigated_at", "mitigated_by", "resolved_at", "held_seconds", "approval_wait_seconds",
    "health_after_cleanup", "rpo_seconds", "rpo_limit_seconds", "rows_lost", "rows_late", "checksum_match",
    "fresh_node", "instance_changed", "rule_present", "observation_window_seconds", "alerts",
)


def _payload(**values) -> dict:
    """Every key is always present; a value the source does not have is null."""
    unknown = set(values) - set(PAYLOAD)
    if unknown:
        raise TypeError(f"not a field of drill_run: {sorted(unknown)}")
    return {name: values.get(name) for name in PAYLOAD}


def _slowest(values: list):
    """The slowest alert; null when any expected alert has no value."""
    return max(values) if values and None not in values else None


def _within(value: float | None, limit: int) -> bool:
    return value is not None and value <= limit


def brief_03(name: str, d: dict) -> tuple[str, dict]:
    if d["run"] != name:
        raise CollectError(f"{name}: the field run differs from the file name")
    alerts = [
        {
            "alert_name": alert,
            "pending_at": utc_ms(a["pending"]),
            "firing_at": utc_ms(a["firing"]),
            "resolved_at": utc_ms(a["resolved"]),
            "resolved_from": a["resolved_from"],
            "detection_seconds": seconds(a["checked"]["to_firing"]),
            "recovery_seconds": seconds(a["checked"]["to_resolved"]),
            "inject_to_firing_seconds": seconds(a["seconds"]["inject_to_firing"]),
            "firing_to_mitigated_seconds": seconds(a["seconds"]["firing_to_mitigated"]),
            "mitigated_to_resolved_seconds": seconds(a["seconds"]["mitigated_to_resolved"]),
        }
        for alert, a in sorted(d["alerts"].items())
    ]
    expected, within = d["expected"], d["within_max"]
    return d["t_inject"], _payload(
        run=d["run"],
        drill=d["drill"],
        passed=bool(within["detection"] and within["resolve"] and d["health_after_cleanup"]),
        detected=d["detected"],
        detection_seconds=_slowest([a["detection_seconds"] for a in alerts]),
        detection_from=expected["detect_from"],
        detection_limit_seconds=expected["detection_seconds"]["max"],
        detection_within_limit=within["detection"],
        recovery_seconds=_slowest([a["recovery_seconds"] for a in alerts]),
        recovery_from=expected["resolve_from"],
        recovery_limit_seconds=expected["resolve_seconds"]["max"],
        recovery_within_limit=within["resolve"],
        firing_at=_slowest([a["firing_at"] for a in alerts]),
        mitigated_at=utc_ms(d["t_mitigated"]),
        mitigated_by=d["mitigated_by"],
        resolved_at=_slowest([a["resolved_at"] for a in alerts]),
        held_seconds=seconds(d.get("held_seconds")),  # absent in the files of 2026-12-16
        health_after_cleanup=d["health_after_cleanup"],
        alerts=alerts,
    )


def silent_stop(name: str, d: dict, expected: dict) -> tuple[str, dict]:
    # recovered_at is the moment the fault was removed, so it is mitigated_at here.
    detection = seconds(d["detection_seconds_from_last_success"])
    recovery = seconds_between(d["recovered_at"], d["resolved_at"])
    firing_at, resolved_at = utc_ms(d["firing_at"]), utc_ms(d["resolved_at"])
    detection_limit, recovery_limit = expected["detection_seconds"]["max"], expected["resolve_seconds"]["max"]
    return d["inject_at"], _payload(
        run=name,
        drill=d["drill"],
        passed=d["verdict"] == "pass",
        detected=d["detected"],
        detection_seconds=detection,
        detection_from=expected["detect_from"],
        detection_limit_seconds=detection_limit,
        detection_within_limit=_within(detection, detection_limit),
        recovery_seconds=recovery,
        recovery_from="mitigated",
        recovery_limit_seconds=recovery_limit,
        recovery_within_limit=_within(recovery, recovery_limit),
        firing_at=firing_at,
        mitigated_at=utc_ms(d["recovered_at"]),
        resolved_at=resolved_at,
        rule_present=d["rule_present"],
        observation_window_seconds=d["observation_window_seconds"],
        alerts=[{
            "alert_name": SILENT_STOP_ALERT,
            "pending_at": utc_ms(d["pending_at"]),
            "firing_at": firing_at,
            "resolved_at": resolved_at,
            "resolved_from": None,
            "detection_seconds": detection,
            "recovery_seconds": recovery,
            "inject_to_firing_seconds": seconds(d["detection_seconds_from_inject"]),
            "firing_to_mitigated_seconds": seconds_between(d["firing_at"], d["recovered_at"]),
            "mitigated_to_resolved_seconds": recovery,
        }],
    )


def restore_db(name: str, d: dict, expected: dict) -> tuple[str, dict]:
    targets = expected["targets"]
    limit = targets["rto_seconds_fresh_node" if d["fresh_node"] else "rto_seconds_warm"]
    recovery = seconds(d["rto_seconds"])
    after = d["checksum_after"]
    return d["disaster_at"], _payload(
        run=name,
        drill=d["drill"],
        passed=d["verdict"] == "pass",
        recovery_seconds=recovery,
        recovery_from="disaster",
        recovery_limit_seconds=limit,
        recovery_within_limit=_within(recovery, limit),
        resolved_at=utc_ms(d["verified_at"]),
        approval_wait_seconds=seconds(d["approval_wait_seconds"]),
        rpo_seconds=seconds(d["rpo_seconds"]),
        rpo_limit_seconds=targets["rpo_seconds"],
        rows_lost=d["rows_lost"],
        rows_late=d["late_rows"],
        checksum_match=None if after is None else after == d["checksum_at_backup"],
        fresh_node=d["fresh_node"],
        instance_changed=d["instance_changed"],
        alerts=[],
    )


BRIEF_04 = {"silent-stop": silent_stop, "restore-db": restore_db}


def collect(source: dict, repo: GitRepo) -> list[dict]:
    results = repo.read_json(p for p in repo.paths("results/") if RESULT.fullmatch(p))
    if not results:
        raise CollectError(f"{source['name']}: no drill result at the pinned commit")
    brief_04 = source["name"] == "drills_b04"
    expected = {}
    if brief_04:  # the result files of Brief 4 do not hold their limits
        unknown = {d["drill"] for d in results.values()} - set(BRIEF_04)
        if unknown:
            raise CollectError(f"{source['name']}: no rule for the drill {sorted(unknown)[0]}")
        expected = repo.read_json(sorted({f"drills/{d['drill']}/expected.json" for d in results.values()}))
    events = []
    for path, d in results.items():
        name = PurePosixPath(path).stem
        try:
            if brief_04:
                occurred_at, payload = BRIEF_04[d["drill"]](name, d, expected[f"drills/{d['drill']}/expected.json"])
            else:
                occurred_at, payload = brief_03(name, d)
        except KeyError as exc:
            raise CollectError(f"{path}: the key {exc} is missing") from exc
        events.append(make_event(source, "drill_run", [name], occurred_at, path, payload))
    return events
