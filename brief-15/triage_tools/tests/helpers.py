"""The hand-made tasks as fresh objects, and a walk over JSON values."""

from __future__ import annotations

import json

from triage_tools import snapshot
from triage_tools.service import EvidenceService

IDS = [f"t{n}" for n in range(901, 911)]
_TEXTS = {name: (snapshot.FIXTURE_TASKS / name / snapshot.EVIDENCE_FILE).read_text(encoding="utf-8") for name in IDS}


def evidence(name: str) -> dict:
    return json.loads(_TEXTS[name])


def call(value: dict, tool: str, **arguments) -> dict:
    """A call with the right batch or source filled in."""
    if tool == "get_recent_batches":
        arguments = {"source": value["batch"]["source"], "days": 14, **arguments}
    else:
        arguments = {"batch_id": value["batch"]["batch_id"], **arguments}
    return EvidenceService(value).call(tool, arguments)


def nodes(value: object, path: tuple = ()):
    """(path, value) of every node of a JSON value, the root first."""
    yield path, value
    children = value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, list) else ()
    for key, child in children:
        yield from nodes(child, (*path, key))
