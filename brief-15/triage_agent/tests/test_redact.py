"""What the redaction takes out of model text, and what it has to leave alone. Every secret here is made up."""

from __future__ import annotations

import json

import pytest

from triage_agent.bedrock import clean_response
from triage_agent.redact import redact, redact_text

ACCOUNT = "111122223333"
MARK = "[REDACTED:account-id]"
UUID = f"0a1b2c3d-4e5f-4a6b-8c7d-{ACCOUNT}"  # the last group of a UUID can be all digits


@pytest.mark.parametrize("text", [
    "{}", "account {}", "The account is {}.", "account.{}", "{}, then", "({})", "id={}", "_{}_", "arn:aws:iam::{}:role/x", "{}.dkr.ecr.eu-north-1.amazonaws.com",
    "rl-data-lake-{}-eu-north-1", "arn%3Aaws%3Aiam%3A%3A{}%3Arole%2Fx", "role%2f{}", "2026-{}", "It is {}...", "{}\n",
])
def test_an_account_id_goes_wherever_it_stands(text):
    assert redact(text.format(ACCOUNT)) == (text.format(MARK), {"account-id": 1})


@pytest.mark.parametrize("text", [
    f"0.{ACCOUNT}", f"{ACCOUNT}.5", f"{ACCOUNT}4", f"9{ACCOUNT}", f"a{ACCOUNT}", UUID, UUID.upper(), f"ev:athena:{UUID}", "2026-12-22T10:00:00Z",
    "ev:dq:distribution@0123456789012345", "detection_seconds rose from 91.5 to 91500",
])
def test_numbers_and_evidence_ids_stay(text):
    assert redact(text) == (text, {})


@pytest.mark.parametrize("text", [f"4e5f-4a6b-8c7d-{ACCOUNT}", f"0a1b2c3d-4e5f-{ACCOUNT}", f"{UUID} {ACCOUNT}"])
def test_only_a_whole_uuid_protects_its_digits(text):
    assert MARK in redact_text(text)


@pytest.mark.parametrize("text, kind", [
    ("write to someone@example.com now", "email"), ("password: hunter2", "credential"), ("Authorization: Bearer abcdefgh12345", "bearer"),
    ("https://user:pass123@example.com/x", "url-password"), ("key " + "AKIA" + "ABCDEFGHIJKLMNOP", "aws-key-id"),
])
def test_the_other_kinds(text, kind):
    assert redact(text)[1].get(kind) == 1


def test_keys_and_numbers_of_a_tool_call_are_model_text_too():
    raw = {"output": {"message": {"content": [{"toolUse": {"name": "submit_proposal", "input": {
        f"note {ACCOUNT}": 1, "account": int(ACCOUNT), "as_float": float(ACCOUNT), "nested": [{"someone@example.com": True}], "median": 91.5, "rows": 120, "whole": 120.0}}}]}},
        "usage": {"inputTokens": 1200, "outputTokens": 88}, "stopReason": "tool_use", "ResponseMetadata": {"RequestId": "x"}}
    cleaned, counts = clean_response(raw)
    assert ACCOUNT not in json.dumps(cleaned) and "someone@" not in json.dumps(cleaned)
    assert cleaned["output"]["message"]["content"][0]["toolUse"]["input"] == {
        f"note {MARK}": 1, "account": MARK, "as_float": MARK, "nested": [{"[REDACTED:email]": True}], "median": 91.5, "rows": 120, "whole": 120.0}
    assert counts == {"account-id": 3, "email": 1} and cleaned["usage"] == raw["usage"] and "ResponseMetadata" not in cleaned
