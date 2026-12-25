"""The handovers to Briefs 11 and 14 say the same as the code they describe. They are not in use here."""

from __future__ import annotations

import json
import re

from kb import contract
from search import handler

HANDOVER = contract.ROOT / "handover"
GATEWAY = HANDOVER / "brief-14"
TOOL = json.loads((GATEWAY / "gateway/kb/tools.schema.json").read_text(encoding="utf-8"))["tools"][0]
POLICY = (GATEWAY / "gateway/policies/kb_search.cedar.tftpl").read_text(encoding="utf-8")
TARGET = (GATEWAY / "infra/14-serve/kb_target.tf").read_text(encoding="utf-8")


def test_the_tool_takes_what_the_function_takes():
    assert list(TOOL["inputSchema"]["properties"]) == ["query", "k", "doc_type"]
    assert TOOL["inputSchema"]["required"] == ["query"]
    assert handler.parse_input({"query": "x", "k": handler.MAX_K, "doc_type": "runbook"})
    assert re.findall(r'name        = "(\w+)"\n', TARGET) == list(TOOL["inputSchema"]["properties"])


def test_the_limits_in_the_texts_are_those_of_the_function():
    text = json.dumps(TOOL)
    assert f"at most {handler.MAX_QUERY_CHARS} characters" in text
    assert f"1 to {handler.MAX_K}. Without it {handler.DEFAULT_K}." in text
    assert f"at most {handler.MAX_TEXT_CHARS:,} characters of text" in text


def test_the_policy_limits_k_and_the_kind_of_document():
    assert f"context.input.k <= {handler.MAX_K}" in POLICY
    kinds = re.search(r"\[(.*)\]\.contains\(context\.input\.doc_type\)", POLICY).group(1)
    assert sorted(json.loads(f"[{kinds}]")) == sorted(contract.DOC_TYPES)
    assert set(re.findall(r"\$\{(\w+)\}", POLICY)) == {"account_id", "gateway_arn"}


def test_the_staging_model_reads_only_fields_of_the_event():
    model = (HANDOVER / "brief-11/dbt/models/staging/stg_kb_chunks.sql").read_text(encoding="utf-8")
    schema = json.loads((HANDOVER / "brief-11/contracts/kb_chunk_indexed-v1.schema.json").read_text(encoding="utf-8"))
    fields = re.findall(r"'(\w+)': '(?:int|text)'", model)
    assert fields and set(fields) <= set(schema["properties"])
    assert f"event_type = '{schema['title'].split(',')[0]}'" in model
