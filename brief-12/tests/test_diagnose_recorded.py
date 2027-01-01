"""The diagnoser on the check results that the drills of 2026-12-31 recorded on AWS.

Every saved execution history holds what the state machine sent to rl-data-fn-diagnose and what came back. The code
of this commit has to give the same answer to the same evidence. The hand-made cases are in fixtures/dq/.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from lambdas.diagnose.handler import handler

EVIDENCE = Path(__file__).resolve().parents[1] / "results" / "data-drills" / "evidence"
CLASSES = ("schema_drift", "null_explosion", "unit_change", "upstream_outage")  # labelled inside the pipeline


def recorded_calls(path: Path):
    """(payload, answer) of every successful call of the state Diagnose in one history."""
    events = json.loads(path.read_text(encoding="utf-8"))
    events = events["events"] if isinstance(events, dict) else events
    inside, payload = False, None
    for event in sorted(events, key=lambda e: e["id"]):
        if event["type"] == "TaskStateEntered":
            inside = event["stateEnteredEventDetails"]["name"] == "Diagnose"
        elif inside and event["type"] == "TaskScheduled":
            payload = json.loads(event["taskScheduledEventDetails"]["parameters"])["Payload"]
        elif inside and event["type"] == "TaskSucceeded":
            yield payload, json.loads(event["taskSucceededEventDetails"]["output"])["Payload"]


def test_the_recorded_evidence_still_gets_the_recorded_answer():
    seen = Counter()
    for name in CLASSES:
        for path in sorted(EVIDENCE.glob(f"*-{name}-*/history-*.json")):
            for payload, answer in recorded_calls(path):
                assert handler(payload) == answer, path.parent.name
                assert answer["label"] == name, path.parent.name
                seen[name] += 1
    assert seen == {name: 5 for name in CLASSES}
