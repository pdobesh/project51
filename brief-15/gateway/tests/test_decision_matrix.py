"""Every row of decision_matrix.yaml through the rendered policies in cedarpy. No AWS, no network."""

from __future__ import annotations

from collections import Counter

import pytest

from gateway.policies import render
from gateway.tests import matrix

ROWS = matrix.load()
AGENT = matrix.role_arn("rl-data-agent", session=matrix.SESSION)
CALL = ("evidence___get_recent_batches", {"source": "lab_events", "days": 7})


def test_the_matrix_is_well_formed_and_covers_every_reason():
    assert len(ROWS) >= 16 and [row["id"] for row in ROWS] == list(range(1, len(ROWS) + 1))
    for row in ROWS:
        assert set(row) - {"because"} == {"id", "principal", "tool", "input", "expected"}, row["id"]
        assert (row["expected"], "because" in row) in {("allow", False), ("deny", True)}, row["id"]
    reasons = Counter(row.get("because") for row in ROWS)
    assert set(reasons) == {None, "principal", "tool", "bound", "error"} and min(reasons.values()) >= 3
    assert {row["tool"] for row in ROWS if row["expected"] == "allow"} == set(matrix.ARGUMENTS)
    assert {row["tool"] for row in ROWS if row.get("because") == "principal"} == set(matrix.ARGUMENTS)


@pytest.mark.parametrize("session", [None, matrix.SESSION], ids=["id-without-session", "id-with-session"])
@pytest.mark.parametrize("row", ROWS, ids=lambda row: f"row{row['id']:02d}-{row['principal']}-{row['tool']}")
def test_each_row_is_decided_as_written(row, session):
    """Brief 6 saw the role ARN without a session name. The policies accept both forms, so both must agree."""
    allowed, errors = matrix.decide(row, session=session)
    assert allowed == (row["expected"] == "allow")
    assert bool(errors) == (row.get("because") == "error"), errors


def test_days_has_exactly_the_fourteen_allowed_values():
    allowed = [days for days in range(-20, 40) if matrix.ask(AGENT, CALL[0], {**CALL[1], "days": days})[0]]
    assert allowed == list(range(1, 15))


@pytest.mark.parametrize("arn", [
    matrix.role_arn("other", session="rl-data-agent"),
    matrix.role_arn("other", session="assumed-role/rl-data-agent"),
    matrix.role_arn("rl-data-agent", session=matrix.SESSION, account="444455556666"),
    matrix.role_arn("rl/data/rl-data-agent"),
    f"arn:aws:iam::{render.TEST_ACCOUNT}:role/rl/data/rl-data-agent",
    f"arn:aws:iam::{render.TEST_ACCOUNT}:user/rl-data-agent",
    "rl-data-agent",
    "",
], ids=str)
def test_another_identity_that_mentions_the_agent_is_denied(arn):
    assert matrix.ask(arn, *CALL) == (False, [])


def test_another_gateway_and_another_target_are_denied():
    assert matrix.ask(AGENT, *CALL) == (True, [])
    assert not matrix.ask(AGENT, *CALL, gateway_arn=render.TEST_GATEWAY_ARN.replace("abcdefghij", "zzzzzzzzzz"))[0]
    for action in ("get_recent_batches", "other_evidence___get_recent_batches", "metric___query_metric", "metric___describe_dataset"):
        assert not matrix.ask(AGENT, action, CALL[1])[0], action
