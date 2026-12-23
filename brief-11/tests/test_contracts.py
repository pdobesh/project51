"""The contracts accept a valid event and refuse one with a missing or an extra field."""

from __future__ import annotations

import copy
import json

import pytest
from jsonschema import Draft202012Validator

from collectors.common import CONTRACTS, ROOT, content_sha256, problems

HEX = "ab" * 32
TIME = "2026-12-20T10:00:00.000Z"
FOREIGN = {
    "data_drill_run": {
        "run": "20261220T100000Z-late_data-1", "drill_class": "late_data", "variant": 1, "seed": 7,
        "drill_source": "synthetic_drills", "drill_batch_id": "ab" * 8, "row_count": 10, "final_status": "published",
        "caught_at_stage": "none", "expected_stage": "accepted", "stage_as_expected": True, "failed_checks": [],
        "rows_inserted": 10, "rows_existing": 0, "bad_rows_published": 0, "label": "late_data",
        "label_source": "pipeline", "expected_label": "late_data", "label_correct": True, "culprit_correct": True,
        "insufficient_history": False, "detection_limit_seconds": 600, "detection_seconds": 12.5, "within_limit": True,
        "landed_at": TIME, "detected_at": TIME, "finished_at": TIME, "decided_at": None, "corrected_at": None,
        "rows_deleted": None, "correction_seconds": None, "marts_corrected_at": TIME, "mart_correction_seconds": 3.0,
    },
    "synthetic_note": {"note_number": 1, "note_text": "A generated note."},
    "kb_chunk_indexed": {
        "index_version": 1, "chunk_id": HEX, "doc_id": "project43/docs/a.md", "position": 0, "doc_content_sha256": HEX,
        "metadata_sha256": HEX, "doc_type": "runbook", "trust": "reviewed", "collection": "lab", "chunker": "h1",
        "gen_ai_request_model": "amazon.titan-embed-text-v2:0", "dimension": 512, "gen_ai_usage_input_tokens": 5,
    },
}
OURS = ("drill_run", "eval_result", "agent_run", "tool_call")


def rehash(event: dict) -> dict:
    return {**event, "content_sha256": content_sha256(event)}


def sample(event_type: str) -> dict:
    """A valid event: a real line of the fixtures, or a hand-made payload for the types of other briefs."""
    if event_type in OURS:
        for path in sorted((ROOT / "fixtures" / "raw").rglob("events.ndjson")):
            for line in path.read_bytes().splitlines():
                event = json.loads(line)
                if event["event_type"] == event_type and event["payload"].get("alerts") != []:
                    return event
        raise AssertionError(f"no {event_type} in fixtures/raw")
    return rehash({
        "event_id": HEX, "event_type": event_type, "schema_version": 1, "source": "synthetic_drills",
        "occurred_at": TIME, "source_repo": "pdobesh/project51", "source_commit": "0" * 40, "source_path": "a/b.json",
        "batch_id": "ab" * 8, "synthetic": True, "payload": FOREIGN[event_type],
    })


@pytest.mark.parametrize("path", sorted(CONTRACTS.glob("*.json")), ids=lambda p: p.stem)
def test_schema_is_valid_and_closed(path):
    schema = json.loads(path.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    assert schema["additionalProperties"] is False
    assert sorted(schema["required"]) == sorted(schema["properties"])


@pytest.mark.parametrize("event_type", [*OURS, *FOREIGN])
def test_valid_passes_missing_and_extra_field_fail(event_type):
    event = sample(event_type)
    assert problems(event) == []
    for field in event:
        assert problems({k: v for k, v in event.items() if k != field}), field
    assert problems({**event, "extra": 1})
    for field in event["payload"]:
        broken = copy.deepcopy(event)
        del broken["payload"][field]
        assert any(p.startswith("payload/") for p in problems(rehash(broken))), field
    broken = copy.deepcopy(event)
    broken["payload"]["extra"] = 1
    assert problems(rehash(broken))


def test_alert_element_is_closed():
    event = sample("drill_run")
    event["payload"]["alerts"][0]["note"] = "x"
    assert problems(rehash(event))


@pytest.mark.parametrize("change", [{"source": "drills_b03"}, {"synthetic": False}])
def test_free_text_only_from_the_synthetic_drills(change):
    assert problems(rehash({**sample("synthetic_note"), **change}))


def test_a_changed_value_breaks_the_hash():
    event = sample("tool_call")
    event["payload"]["step"] += 1
    assert problems(event) == ["content_sha256: is not the hash of the event"]


def test_schemas_of_other_briefs_are_unchanged_copies():
    for brief, name in (("brief-12", "data_drill_run"), ("brief-12", "synthetic_note"), ("brief-13", "kb_chunk_indexed")):
        original = ROOT.parent / brief / "handover" / "brief-11" / "contracts" / f"{name}-v1.schema.json"
        ours = (CONTRACTS / f"{name}-v1.schema.json").read_bytes()
        assert ours.replace(b"\r\n", b"\n") == original.read_bytes().replace(b"\r\n", b"\n"), name
