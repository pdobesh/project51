"""probe.yaml: calls that only read and cost nothing, in the format the shared probe takes (brief-11/PLAN.md 10.4)."""

from __future__ import annotations

import re

import yaml

from bootstrap import render

PATH = render.HERE.parent / "probe.yaml"
PROBE = yaml.safe_load(PATH.read_text(encoding="utf-8"))
KEYS = {"id", "service", "operation", "parameters", "read_only", "costs", "decides"}
WHEN = {"after 11-lake", "after 12-ingest", "after 14-serve"}  # brief-11/docs/drafts/reference-data-stack.md, 5.1


def test_every_call_is_complete_and_has_its_own_id():
    assert (PROBE["version"], PROBE["brief"]) == (1, "brief-15")
    assert all(set(call) - {"when"} == KEYS and call.get("when", "after 11-lake") in WHEN and isinstance(call["parameters"], dict) and call["decides"] for call in PROBE["calls"])
    assert len({call["id"] for call in PROBE["calls"]}) == len(PROBE["calls"])


def test_every_call_only_reads():
    for call in PROBE["calls"]:
        assert call["read_only"] is True and call["costs"] is False
        assert re.match(r"(Get|List|Describe)[A-Z]", call["operation"]), call["id"]


def test_the_file_names_no_account_and_no_arn():
    text = PATH.read_text(encoding="utf-8")
    assert not re.search(r"\d{12}", text) and "arn:" not in text
