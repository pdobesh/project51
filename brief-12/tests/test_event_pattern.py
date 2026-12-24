"""The filter of the EventBridge rule (PLAN.md D25): which S3 events start the pipeline.

``matches`` implements the parts of the EventBridge pattern language that the filter uses. The same
events were sent once to the real service (``aws events test-event-pattern``, read-only).
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path

import pytest
import yaml

from ops.render_check import load_limits

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = (ROOT / "infra" / "12-ingest" / "event_pattern.json.tftpl").read_text(encoding="utf-8")
LIMITS = load_limits()
BUCKET = "test-raw-bucket"
KEY = "incoming/source=synthetic_drills/dt=2026-12-23/batch=a1b2c3d4e5f60718/events.ndjson"


def pattern(sources: list[str] = LIMITS["allowed_sources"]) -> dict:
    """What the Terraform expression in infra/12-ingest/README.md gives."""
    keys = [{"wildcard": LIMITS["landing_key_pattern"].replace("{source}", s)} for s in sources]
    values = {"raw_bucket": BUCKET, "max_object_bytes": str(LIMITS["max_object_bytes"]), "key_patterns_json": json.dumps(keys)}
    return json.loads(re.sub(r"\$\{(\w+)\}", lambda m: values[m.group(1)], TEMPLATE))


def event(key: str = KEY, size: int = 1000, reason: str = "PutObject", bucket: str = BUCKET, detail_type: str = "Object Created") -> dict:
    return {"source": "aws.s3", "detail-type": detail_type, "time": "2026-12-23T09:30:00Z",
            "detail": {"bucket": {"name": bucket}, "object": {"key": key, "size": size, "version-id": "v1"}, "reason": reason}}


def matches(rule, value) -> bool:
    if isinstance(rule, dict):
        return all(name in value and matches(part, value[name]) for name, part in rule.items())
    return any(_one(item, value) for item in rule)


def _one(item, value) -> bool:
    if not isinstance(item, dict):
        return item == value
    (kind, wanted), = item.items()
    if kind == "wildcard":
        return re.fullmatch(".*".join(map(re.escape, wanted.split("*"))), value) is not None
    assert kind == "numeric" and wanted[0] == "<=", item
    return value <= wanted[1]


@pytest.mark.parametrize("change", [
    {}, {"reason": "CompleteMultipartUpload"}, {"size": 0}, {"size": LIMITS["max_object_bytes"]},
    {"key": KEY.replace("synthetic_drills", "data_drill_results")}, {"key": KEY.replace("synthetic_drills", "evals_b10")},
], ids=["a landed batch", "a multipart upload", "an empty object", "the largest object", "the results source", "a source of Brief 11"])
def test_a_landed_batch_starts_the_pipeline(change):
    assert matches(pattern(), event(**change))


@pytest.mark.parametrize("change", [
    {"key": KEY.replace("incoming/", "quarantine/", 1)},
    {"key": KEY.replace("incoming/", "quarantine/", 1), "reason": "CopyObject"},
    {"reason": "CopyObject"},
    {"key": KEY.replace("synthetic_drills", "synthetic_volume")},
    {"key": KEY.replace("synthetic_drills", "synthetic_drills_2")},
    {"key": KEY.replace("events.ndjson", "events.ndjson.tmp")},
    {"key": KEY.replace("events.ndjson", "_manifest.json")},
    {"key": "incoming/source=synthetic_drills/events.ndjson"},
    {"key": "old/" + KEY},
    {"size": LIMITS["max_object_bytes"] + 1},
    {"bucket": "another-bucket"},
    {"detail_type": "Object Deleted"},
], ids=["quarantine", "the copy to quarantine", "a copy", "the volume of Brief 11", "a longer source name", "another suffix",
        "another file", "no batch in the key", "another prefix", "too large", "another bucket", "a deletion"])
def test_anything_else_starts_nothing(change):
    assert not matches(pattern(), event(**change))


def test_the_key_pattern_is_the_key_layout_of_the_catalogue():
    layout = yaml.safe_load((ROOT / "drills" / "data" / "catalogue.yaml").read_text(encoding="utf-8"))["key_layout"]
    assert LIMITS["landing_key_pattern"] == re.sub("<(dt|batch_id)>", "*", layout).replace("<source>", "{source}")


def test_the_service_accepts_the_size_of_the_pattern():
    """EventBridge allows 2,048 characters. Room for ten more sources."""
    sources = [*LIMITS["allowed_sources"], *(f"another_source_{n:02}" for n in range(10))]
    assert len(json.dumps(pattern(sources), separators=(",", ":"))) < 2048


def test_the_filter_reads_only_fields_an_s3_event_has():
    bare = copy.deepcopy(event())
    del bare["detail"]["reason"]
    assert not matches(pattern(), bare), "a missing field never matches"
