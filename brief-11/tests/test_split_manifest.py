"""tools/split_manifest.py: what it writes is accepted by the checks of tools/load_raw.py."""

from __future__ import annotations

import json

import pytest

from collectors.common import batch_id, canonical_json, content_sha256, load_sources
from tools import load_raw, split_manifest


def line(chunk: str, day: str, commit: str, version: int = 1, source: str = "kb_index") -> bytes:
    event = {
        "event_id": chunk * 64, "event_type": "kb_chunk_indexed", "schema_version": 1, "source": source,
        "occurred_at": f"{day}T10:00:00.000Z", "source_repo": "pdobesh/project44", "source_commit": commit,
        "source_path": "runbooks/a.md", "batch_id": batch_id(source, day, commit, version), "synthetic": False,
        "payload": {"index_version": version, "chunk_id": chunk},
    }
    event["content_sha256"] = content_sha256(event)
    return canonical_json(event).encode("ascii") + b"\n"


def test_the_batches_of_a_manifest_pass_the_loader(tmp_path):
    manifest = tmp_path / "manifest.ndjson"
    manifest.write_bytes(line("a", "2024-10-03", "1" * 40) + line("b", "2026-12-01", "2" * 40) + line("c", "2024-10-03", "1" * 40))
    assert split_manifest.main([str(manifest), "--out", str(tmp_path / "out")]) == 0
    files, problems = load_raw.collect(tmp_path / "out", load_sources())
    assert problems == []
    assert sorted((file.day, file.events) for file in files) == [("2024-10-03", 2), ("2026-12-01", 1)]


@pytest.mark.parametrize("content", [b"", b"not json\n", line("a", "2026-12-01", "1" * 40, source="agent_b05")])
def test_a_wrong_manifest_writes_nothing(tmp_path, content):
    manifest = tmp_path / "manifest.ndjson"
    manifest.write_bytes(content)
    assert split_manifest.main([str(manifest), "--out", str(tmp_path / "out")]) == 1
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("field,value", [("batch_id", "x/../../../escaped"), ("occurred_at", "../../../x")])
def test_a_line_cannot_write_outside_the_folder(tmp_path, field, value):
    manifest = tmp_path / "manifest.ndjson"
    manifest.write_bytes(line("a", "2026-12-01", "1" * 40))
    event = json.loads(manifest.read_bytes())
    event[field] = value
    manifest.write_bytes(canonical_json(event).encode("ascii") + b"\n")
    assert split_manifest.main([str(manifest), "--out", str(tmp_path / "out")]) == 1
    assert [path.name for path in tmp_path.iterdir()] == ["manifest.ndjson"]


def test_a_folder_with_old_batches_is_refused(tmp_path):
    manifest = tmp_path / "manifest.ndjson"
    manifest.write_bytes(line("a", "2026-12-01", "1" * 40))
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "old").write_text("x")
    assert split_manifest.main([str(manifest), "--out", str(tmp_path / "out")]) == 1
