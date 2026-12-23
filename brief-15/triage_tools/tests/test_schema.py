from __future__ import annotations

import json
import re

import pytest
import yaml

from triage_tools import schema, snapshot, vocabulary
from triage_tools.service import EvidenceService

# A description that uses one of these words would point from a result to a fault.
HINTS = re.compile(r"drift|duplicat|\blate\b|delay|explosion|\bunits?\b|outage|poison|inject|fault|cause|prove|wrong|suspicious|anomal", re.IGNORECASE)


def objects(value: object):
    if isinstance(value, dict):
        yield value
        for item in value.values():
            yield from objects(item)
    elif isinstance(value, list):
        for item in value:
            yield from objects(item)


def test_the_committed_file_is_what_the_source_writes():
    assert schema.PATH.read_bytes() == schema.render().encode("utf-8")
    assert schema.main(["--check"]) == 0


def test_check_finds_a_changed_file(tmp_path, capsys):
    path = tmp_path / "gateway" / "tools.schema.json"
    assert schema.main(["--check"], path) == 1
    assert schema.main(["--write"], path) == 0 and schema.main(["--check"], path) == 0
    path.write_text(path.read_text(encoding="utf-8").replace("Read-only", "Read"), encoding="utf-8", newline="\n")
    assert schema.main(["--check"], path) == 1
    assert "differs" in capsys.readouterr().out


def test_the_tools_are_those_of_the_service():
    assert [tool["name"] for tool in schema.TOOLS] == list(EvidenceService({})._tools)
    assert schema.document()["target"] == "evidence"


@pytest.mark.parametrize("tool", schema.TOOLS, ids=lambda tool: tool["name"])
def test_only_keys_that_the_gateway_supports(tool):
    assert set(tool) == {"name", "description", "inputSchema"}
    top = tool["inputSchema"]
    assert set(top) == {"type", "properties", "required"} and top["type"] == "object"
    assert top["required"] == list(top["properties"])
    for argument in top["properties"].values():
        assert set(argument) == {"type", "description"} and argument["type"] in ("string", "integer")


def test_the_descriptions_are_neutral():
    texts = [text for text in snapshot.strings(schema.TOOLS) if " " in text]
    assert len(texts) >= 10
    for text in texts:
        assert not HINTS.search(text), text


def test_the_event_types_of_brief_12_are_known():
    """An event type that is missing from the vocabulary would reach the model as untrusted text in every task."""
    limits = yaml.safe_load((snapshot.ROOT.parent / "brief-12" / "checks" / "limits.yaml").read_text(encoding="utf-8"))
    assert set(limits["event_types"]) <= vocabulary.EVENT_TYPES


def test_the_file_is_plain_json():
    assert json.loads(schema.PATH.read_text(encoding="ascii"))["tools"] == schema.TOOLS
