"""The offline decision matrix (PLAN.md A8; brief: at least 24 rows, two principals with different rights):
every row of decision_matrix.yaml through the golden role policies, the tool schema, the rendered Cedar
policies in cedarpy and the real tool function. No AWS, no network.

The matrix shows that the layers do what these rows say. It does not show that the rows are complete.
"""

from __future__ import annotations

from collections import Counter

import pytest

from gateway.policies import render
from gateway.tests import matrix

BASE, ROWS = matrix.load()
LAYERS = {"iam", "schema", "cedar", "function"}
PRINCIPALS = {"rl-data-agent", "rl-data-eval", "rl-data-tool-metric", "rl-data-gateway", "claude-ro"}


def ids(row: dict) -> str:
    return f"row{row['id']:02d}-{row['principal']}-{row['tool']}"


def test_the_matrix_has_at_least_24_well_formed_rows():
    assert len(ROWS) >= 24 and [row["id"] for row in ROWS] == list(range(1, len(ROWS) + 1))
    for row in ROWS:
        assert set(row) - {"unset"} == {"id", "principal", "tool", "input", "expected", "layer"}, row["id"]
        assert row["principal"] in PRINCIPALS and row["tool"] in matrix.SCHEMA and row["layer"] in LAYERS
        assert row["expected"] in {"allow", "deny"} or row["expected"].startswith("error:")
        assert (row["layer"] == "function") == row["expected"].startswith("error:"), row["id"]
        assert (row["layer"] in {"iam", "schema"}) <= (row["expected"] == "deny"), row["id"]
        assert (row["expected"] == "allow") <= (row["layer"] == "cedar"), row["id"]


def test_the_base_call_is_a_valid_call(model, duck):
    assert "rows" in matrix.function_answer(model, duck, "query_metric", dict(BASE))


@pytest.mark.parametrize("with_session", [False, True], ids=["id-without-session", "id-with-session"])
@pytest.mark.parametrize("row", ROWS, ids=ids)
def test_each_row_is_decided_by_its_layer_in_both_forms_of_the_principal_id(model, duck, row, with_session):
    """Brief 6 saw the role ARN without a session name; the policies accept both forms, so both must agree."""
    assert matrix.decide(model, duck, row, BASE, with_session=with_session) == (row["layer"], row["expected"])


def test_the_matrix_uses_every_layer_every_caller_every_tool_and_every_policy(model):
    assert {row["layer"] for row in ROWS} == LAYERS
    assert {row["principal"] for row in ROWS} == PRINCIPALS
    assert {row["tool"] for row in ROWS} == set(matrix.SCHEMA)
    allowed = {(row["principal"], row["tool"]) for row in ROWS if row["expected"] == "allow"}
    assert allowed == {(role, tool) for role in ("rl-data-agent", "rl-data-eval") for tool in matrix.SCHEMA} - {("rl-data-agent", "run_sql")}


def test_the_matrix_denies_more_than_it_allows():
    """A guard against a matrix that only ever says yes."""
    counts = Counter((row["layer"], row["expected"] == "allow") for row in ROWS)
    assert counts[("cedar", False)] >= 8 and counts[("cedar", True)] >= 8
    assert counts[("iam", False)] >= 3 and counts[("function", False)] >= 5 and counts[("schema", False)] >= 2


def test_the_two_principals_have_different_rights(model, duck):
    """The same call, an internal metric: allowed for rl-data-eval, denied for rl-data-agent, by Cedar alone."""
    for metric in model.metric_names("internal"):
        call = {"id": 0, "tool": "query_metric", "input": {"metric": metric}}
        assert matrix.decide(model, duck, {**call, "principal": "rl-data-eval"}, BASE) == ("cedar", "allow")
        assert matrix.decide(model, duck, {**call, "principal": "rl-data-agent"}, BASE) == ("cedar", "deny")
    assert matrix.iam_allows("rl-data-agent") and matrix.iam_allows("rl-data-eval"), "IAM treats them alike"


@pytest.mark.parametrize("principal", ["rl-data-agent", "rl-data-eval"])
def test_every_metric_a_principal_may_read_is_allowed_and_no_other(model, duck, principal):
    visible = model.metric_names("public") if principal == "rl-data-agent" else model.metric_names()
    for metric in model.metric_names():
        row = {"id": 0, "principal": principal, "tool": "query_metric", "input": {"metric": metric, "dimensions": list(model.metrics[metric].requires)}}
        assert matrix.decide(model, duck, row, BASE) == ("cedar", "allow" if metric in visible else "deny"), metric


def test_a_missing_argument_would_be_a_cedar_error_not_a_quiet_deny(model):
    """Why limit and dimensions are required in the tool schema (PLAN.md D3): without them the policy does
    not evaluate to false, it fails. The schema layer answers first; this shows what stands behind it."""
    for name in ("limit", "dimensions"):
        call = {key: value for key, value in BASE.items() if key != name}
        assert not matrix.cedar_allows(model, "rl-data-agent", False, "query_metric", call)
        assert matrix.cedar_errors(model, "rl-data-agent", "query_metric", call), name
    assert not matrix.cedar_errors(model, "rl-data-agent", "query_metric", dict(BASE))


@pytest.mark.parametrize("limit", ["50", 50.0, True, None, [50]])
def test_a_limit_of_another_type_is_never_allowed(model, limit):
    call = {**BASE, "limit": limit}
    assert not matrix.cedar_allows(model, "rl-data-agent", False, "query_metric", call)


def test_a_principal_whose_name_only_starts_like_a_role_is_denied(model):
    for role in ("rl-data-agent-2", "rl-data-agentx", "xrl-data-agent", "rl-data-eval-admin"):
        for with_session in (False, True):
            assert not matrix.cedar_allows(model, role, with_session, "query_metric", dict(BASE)), role
            assert not matrix.cedar_allows(model, role, with_session, "describe_dataset", {}), role
            assert not matrix.cedar_allows(model, role, with_session, "run_sql", {"sql": "SELECT 1", "session_id": "s"}), role


def test_another_gateway_or_another_tool_is_denied(model, monkeypatch):
    monkeypatch.setitem(matrix.TARGET, "export_rows", "metric")
    assert not matrix.cedar_allows(model, "rl-data-agent", False, "export_rows", dict(BASE))
    monkeypatch.setattr(render, "TEST_GATEWAY_ARN", render.TEST_GATEWAY_ARN.replace("abcdefghij", "zzzzzzzzzz"))
    golden = "\n".join(render.golden_path(name).read_text(encoding="utf-8") for name in render.policy_names())
    monkeypatch.setattr(matrix, "policies", lambda model: golden)
    assert not matrix.cedar_allows(model, "rl-data-agent", False, "query_metric", dict(BASE))


def test_the_iam_reading_of_the_golden_roles():
    assert matrix.iam_allows("rl-data-agent") and matrix.iam_allows("rl-data-eval")
    assert not matrix.iam_allows("rl-data-tool-metric") and not matrix.iam_allows("rl-data-gateway")
    assert not matrix.iam_allows("claude-ro") and not matrix.iam_allows("rl-data-agent", render.TEST_GATEWAY_ARN.replace("rl-data-tools", "rl-tools-cases"))
