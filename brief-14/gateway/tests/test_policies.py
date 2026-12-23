"""The Cedar policy templates and the generated tool schema (PLAN.md A8, D7).

The Python render equals the golden files; after the merge with infra/, Terraform's render is compared
with the same files. Then the shape of every permit: one tool on one gateway, the roles it names, and the
allowed sets taken from the semantic file. test_decision_matrix.py asks cedarpy for the decisions.
"""

from __future__ import annotations

import json
import re

import pytest

from gateway.policies import render
from gateway.tests import matrix
from semantic import tool_schema

NAMES = render.policy_names()
ROLE_IN_ID = re.compile(r'principal\.id (==|like) "arn:aws:sts::111122223333:assumed-role/([a-z-]+)(/\*)?"')
INPUT_READ = re.compile(r"context\.input\.([A-Za-z_]+)")


def test_the_golden_files_are_the_python_render():
    assert NAMES == ["metric_describe_dataset", "metric_query_metric_agent", "metric_query_metric_eval", "sql_run_sql_eval"]
    assert render.differences() == []


def test_the_committed_tool_schema_is_what_the_semantic_file_generates(model):
    assert tool_schema.PATH.read_text(encoding="utf-8").replace("\r\n", "\n") == tool_schema.render(model)
    assert json.loads(tool_schema.PATH.read_text(encoding="utf-8"))["semantic_sha256"] == model.sha256


def test_the_tool_schema_uses_only_keys_the_gateway_takes(model):
    allowed = {"type", "description", "properties", "required", "items"}

    def walk(node: dict):
        assert set(node) <= allowed, sorted(set(node) - allowed)
        for child in node.get("properties", {}).values():
            walk(child)
        if "items" in node:
            walk(node["items"])

    for tool in tool_schema.tools(model):
        assert set(tool) == {"name", "description", "inputSchema"}
        walk(tool["inputSchema"])
    query = matrix.SCHEMA["query_metric"]
    assert query["required"] == ["metric", "dimensions", "start", "end", "limit", "session_id"]
    assert set(query["properties"]["filters"]["properties"]) == set(model.filter_names())
    assert set(model.metric_names("internal")).isdisjoint(re.findall(r"[a-z_]+", query["properties"]["metric"]["description"]))


def test_the_model_never_sees_session_id(model):
    for tool in tool_schema.tools(model):
        facing = tool_schema.model_facing(tool)
        assert "session_id" not in facing["inputSchema"]["properties"] and "session_id" not in facing["inputSchema"]["required"]
    assert "session_id" in matrix.SCHEMA["query_metric"]["properties"], "the gateway's schema keeps it"


@pytest.mark.parametrize("name", NAMES)
def test_a_template_has_no_template_syntax_but_its_placeholders(name):
    text = render.template(name)
    used = set(re.findall(r"\$\{([^}]*)\}", text))
    assert render.REQUIRED <= used <= render.REQUIRED | render.OPTIONAL
    assert "%{" not in text and "$${" not in text and text.count("${gateway_arn}") == 1


def test_a_template_with_another_placeholder_or_a_directive_is_refused(monkeypatch, model):
    monkeypatch.setattr(render, "template", lambda name: 'permit (principal, action, resource == AgentCore::Gateway::"${gateway_arn}") when { "${account_id}${region}" == "" };')
    with pytest.raises(ValueError, match="placeholders"):
        render.render("metric_describe_dataset", model, account_id="111122223333", gateway_arn="arn")
    monkeypatch.setattr(render, "template", lambda name: "%{ for x in y }${account_id}${gateway_arn}%{ endfor }")
    with pytest.raises(ValueError, match="directives"):
        render.render("metric_describe_dataset", model, account_id="111122223333", gateway_arn="arn")


def test_a_name_that_would_need_escaping_is_refused():
    with pytest.raises(ValueError):
        render.cedar_set(['a"] || true || ["'])
    assert render.cedar_set(["b", "a"]) == '"a", "b"'


@pytest.mark.parametrize("name", NAMES)
def test_a_policy_is_one_permit_for_one_tool_on_the_one_gateway(name, model):
    text = render.render_for_tests(name, model)
    (tool,) = [tool for tool, target in matrix.TARGET.items() if name.startswith(f"{target}_{tool}")]
    head = (
        "permit (\n"
        "  principal is AgentCore::IamEntity,\n"
        f'  action == AgentCore::Action::"{matrix.TARGET[tool]}___{tool}",\n'
        f'  resource == AgentCore::Gateway::"{render.TEST_GATEWAY_ARN}"\n'
        ")\nwhen {\n"
    )
    assert text.startswith(head) and text.rstrip().endswith("};")
    assert text.count("permit") == 1 and "forbid" not in text and "unless" not in text
    assert set(INPUT_READ.findall(text)) <= set(matrix.SCHEMA[tool]["properties"]), "a policy reads only arguments the tool has"


def test_each_policy_names_its_roles_in_both_forms_and_no_other(model):
    wanted = {
        "metric_describe_dataset": {"rl-data-agent", "rl-data-eval"},
        "metric_query_metric_agent": {"rl-data-agent"},
        "metric_query_metric_eval": {"rl-data-eval"},
        "sql_run_sql_eval": {"rl-data-eval"},
    }
    for name in NAMES:
        found = ROLE_IN_ID.findall(render.render_for_tests(name, model))
        assert {role for _, role, _ in found} == wanted[name]
        for role in wanted[name]:
            assert {(op, tail) for op, r, tail in found if r == role} == {("==", ""), ("like", "/*")}
        for role in wanted[name]:
            assert matrix.iam_allows(role), f"{role} is named by a policy and could not reach the gateway: a dead permit"


def test_the_allowed_sets_are_the_semantic_files(model):
    agent = render.render_for_tests("metric_query_metric_agent", model)
    evaluation = render.render_for_tests("metric_query_metric_eval", model)
    sets = lambda text: [set(re.findall(r'"([a-z0-9_]+)"', group)) for group in re.findall(r"\[([^\]]*)\]\.contains", text)]  # noqa: E731
    assert sets(agent) == [set(model.metric_names("public")), set(model.dimension_names())]
    assert sets(evaluation) == [set(model.metric_names()), set(model.dimension_names())]
    assert set(model.metric_names("internal")) and set(model.metric_names("internal")).isdisjoint(sets(agent)[0])
    for text in (agent, evaluation):
        assert f"context.input.limit <= {model.limits.max_rows}" in text and "context.input.limit >= 1" in text
