"""The role policies of Brief 14 (PLAN.md A1): the golden files are the render, and each role holds what
the brief gives it and nothing else. No AWS.

This reads the policies as text. What IAM really decides is shown live: the denied calls of the role
rl-data-tool-metric are saved by the boundary function (PLAN.md O7) and by the layer table.
"""

from __future__ import annotations

import json

import pytest

from bootstrap import render

ACCOUNT = render.TEST_VALUES["account_id"]
LAKE = render.TEST_VALUES["lake_bucket"]


def statements(role: str) -> list[dict]:
    return render.render(role)["Statement"]


def listed(value) -> list:
    return value if isinstance(value, list) else [value]


def actions(role: str) -> set[str]:
    return {action for statement in statements(role) for action in listed(statement["Action"])}


def resources(role: str, prefix: str) -> set[str]:
    return {
        resource for statement in statements(role) if any(a.startswith(prefix) for a in listed(statement["Action"]))
        for resource in listed(statement["Resource"])
    }


APPLY, DBT, PLAN = "rl-data-ci-apply.brief-14", "rl-data-ci-dbt.brief-14", "rl-data-ci-plan.brief-14"


def test_the_golden_files_are_the_render_of_four_roles_and_three_fragments():
    assert render.roles() == ["rl-data-agent", "rl-data-eval", "rl-data-gateway", "rl-data-tool-metric"]
    assert render.fragments() == [APPLY, DBT, PLAN]
    assert render.differences() == []


def trust(role: str) -> dict:
    policy = render.golden(role)["trust_policy"]
    assert len(policy["Statement"]) == 1, role
    return policy["Statement"][0]


def test_only_the_owners_readers_assume_an_agent_role():
    for role in ("rl-data-agent", "rl-data-eval"):
        assert set(trust(role)["Principal"]) == {"AWS"}, role
        assert render.role_entries()["roles"][role]["trust"] == {"identities": "owner_read_only"}, "a name, never an ARN"


def test_only_its_own_service_assumes_a_service_role():
    assert trust("rl-data-tool-metric")["Principal"] == {"Service": "lambda.amazonaws.com"}
    gateway = trust("rl-data-gateway")
    assert gateway["Principal"] == {"Service": "bedrock-agentcore.amazonaws.com"}
    assert gateway["Condition"] == {
        "StringEquals": {"aws:SourceAccount": ACCOUNT},
        "ArnLike": {"aws:SourceArn": f"arn:aws:bedrock-agentcore:eu-north-1:{ACCOUNT}:gateway/rl-data-tools-*"},
    }


def test_every_role_has_the_path_and_the_session_length_of_the_lab_settings():
    for role in render.roles():
        golden = render.golden(role)
        assert (golden["path"], golden["max_session_duration"]) == ("/rl/data/", 3600), role
        assert golden["exclusive_inline"] == [role] and golden["managed_policy_arns"] == [], role


# --- what this brief adds to the roles of Brief 11 -------------------------------------------------------

READS = ("Get", "List", "Describe")
LARGEST = {APPLY: 6_100, PLAN: 3_700, DBT: 1_400}
assert max(LARGEST.values()) < render.MANAGED_POLICY_LIMIT


@pytest.mark.parametrize("fragment", render.fragments())
def test_a_fragment_only_allows_names_exact_actions_and_can_be_merged(fragment):
    sids = [statement["Sid"] for statement in statements(fragment)]
    assert len(set(sids)) == len(sids) and all(sid.startswith("B14") for sid in sids), "no clash with another brief"
    for statement in statements(fragment):
        assert statement["Effect"] == "Allow" and set(statement) <= {"Sid", "Effect", "Action", "Resource", "Condition"}
        assert all("*" not in action for action in listed(statement["Action"])), statement["Sid"]
        for resource in listed(statement["Resource"]):
            assert resource == "*" or resource.startswith("arn:aws:"), statement["Sid"]
            if resource == "*":
                assert statement["Condition"]["StringEquals"]["aws:RequestedRegion"] == "eu-north-1", statement["Sid"]


@pytest.mark.parametrize("fragment", render.fragments())
def test_a_fragment_stays_small_enough_for_a_managed_policy(fragment):
    assert render.size(fragment) <= LARGEST[fragment]


def test_no_fragment_touches_iam_and_a_star_stands_only_where_nothing_narrower_exists():
    for fragment in render.fragments():
        assert not [action for action in actions(fragment) if action.startswith(("iam:", "sts:"))], fragment
        starred = {a for s in statements(fragment) if "*" in listed(s["Resource"]) for a in listed(s["Action"])}
        assert starred <= {"bedrock-agentcore:CreateGateway", "bedrock-agentcore:CreatePolicyEngine", "ssm:DescribeParameters"}


def test_a_new_gateway_or_engine_must_carry_the_labs_tag():
    by_sid = {statement["Sid"]: statement for statement in statements(APPLY)}
    for sid in ("B14CreateTaggedGatewayAndEngine", "B14TagNewGatewayAndEngine"):
        assert by_sid[sid]["Condition"]["StringEquals"]["aws:RequestTag/Project"] == "aws-reliability-lab", sid
    placeholders = by_sid["B14TagNewGatewayAndEngine"]["Resource"]
    assert [resource.rsplit("/", 1)[1] for resource in placeholders] == ["${*}", "${*}"], "IAM's literal asterisk, not a wildcard"


def test_the_apply_fragment_cannot_reach_any_data():
    assert not [action for action in actions(APPLY) if action.startswith("s3:")]
    assert LAKE not in json.dumps(render.render(APPLY))
    assert not actions(APPLY) & {"glue:GetTable", "glue:GetTables", "athena:StartQueryExecution", "dynamodb:GetItem", "dynamodb:UpdateItem"}


def test_the_plan_fragment_only_reads_and_the_apply_fragment_reads_the_same():
    assert all(action.split(":")[1].startswith(READS) for action in actions(PLAN))
    assert actions(PLAN) <= actions(APPLY)


def test_the_dbt_fragment_writes_under_serve_and_in_rl_serve_only():
    assert {action for action in actions(DBT) if action.startswith("s3:") and not action.split(":")[1].startswith(READS)} == {
        "s3:PutObject", "s3:DeleteObject", "s3:AbortMultipartUpload",
    }
    for statement in statements(DBT):
        if any(action.startswith("s3:") for action in listed(statement["Action"])):
            assert statement["Condition"]["StringEquals"] == {"s3:ResourceAccount": ACCOUNT}, statement["Sid"]
            on_objects = any("Object" in a or "Multipart" in a for a in listed(statement["Action"]))
            assert statement["Resource"] == f"arn:aws:s3:::{LAKE}" + ("/serve/*" if on_objects else ""), statement["Sid"]
    assert resources(DBT, "glue:") == {
        f"arn:aws:glue:eu-north-1:{ACCOUNT}:catalog",
        f"arn:aws:glue:eu-north-1:{ACCOUNT}:database/rl_serve",
        f"arn:aws:glue:eu-north-1:{ACCOUNT}:table/rl_serve/*",
    }
    assert not actions(DBT) & {"glue:CreateDatabase", "glue:DeleteDatabase"}, "the stack 14-serve owns the database"


def test_the_dbt_fragment_writes_the_release_record_and_not_the_switch():
    assert {action for action in actions(DBT) if action.startswith("ssm:")} == {"ssm:PutParameter"}
    assert resources(DBT, "ssm:") == {f"arn:aws:ssm:eu-north-1:{ACCOUNT}:parameter/rl/data/serve/release"}


# --- the renderer ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("text", ["${model_id}", "$${account_id}", "%{ if x }", "${var.region}"])
def test_the_renderer_refuses_what_terraform_would_render_differently(text):
    with pytest.raises(ValueError):
        render.substitute(text, "x")


def test_the_one_escape_becomes_iams_literal_asterisk():
    assert render.substitute("gateway/$${*} in ${region}", "x") == "gateway/${*} in eu-north-1"


# --- the roles of this brief -----------------------------------------------------------------------------


@pytest.mark.parametrize("role", render.roles())
def test_a_policy_only_allows_names_exact_actions_and_never_a_bare_star(role):
    for statement in statements(role):
        assert statement["Effect"] == "Allow" and set(statement) <= {"Sid", "Effect", "Action", "Resource", "Condition"}
        assert all("*" not in action for action in listed(statement["Action"])), statement["Sid"]
        assert all(resource != "*" and resource.startswith("arn:aws:") for resource in listed(statement["Resource"])), statement["Sid"]
    assert len({statement["Sid"] for statement in statements(role)}) == len(statements(role))


@pytest.mark.parametrize("role", ["rl-data-agent", "rl-data-eval"])
def test_an_agent_role_calls_one_model_and_one_gateway_and_nothing_else(role):
    assert actions(role) == {"bedrock:InvokeModel", "bedrock-agentcore:InvokeGateway"}
    assert resources(role, "bedrock:") == {"arn:aws:bedrock:eu-north-1::foundation-model/amazon.nova-lite-v1:0"}
    assert resources(role, "bedrock-agentcore:") == {f"arn:aws:bedrock-agentcore:eu-north-1:{ACCOUNT}:gateway/rl-data-tools-*"}


def test_the_two_agent_roles_differ_in_nothing_iam_decides():
    assert render.render("rl-data-agent") == render.render("rl-data-eval")


def test_the_tool_role_holds_exactly_the_actions_of_the_brief():
    assert actions("rl-data-tool-metric") == {
        "athena:StartQueryExecution", "athena:GetQueryExecution", "athena:GetQueryResults", "athena:StopQueryExecution",
        "glue:GetDatabase", "glue:GetTable",
        "s3:GetObject", "s3:ListBucket", "s3:GetBucketLocation",
        "dynamodb:UpdateItem",
        "ssm:GetParameters",
        "logs:CreateLogStream", "logs:PutLogEvents",
    }


def test_the_tool_role_cannot_write_to_s3_at_all():
    s3 = {action for action in actions("rl-data-tool-metric") if action.startswith("s3:")}
    assert s3 == {"s3:GetObject", "s3:ListBucket", "s3:GetBucketLocation"}, "read and list only: no Put, Delete, Abort or Create"


def test_the_tool_role_reads_s3_under_serve_only_and_only_in_the_labs_account():
    by_sid = {statement["Sid"]: statement for statement in statements("rl-data-tool-metric")}
    assert by_sid["ReadServeObjects"]["Resource"] == f"arn:aws:s3:::{LAKE}/serve/*"
    assert by_sid["ListServePrefix"]["Resource"] == f"arn:aws:s3:::{LAKE}"
    assert by_sid["ListServePrefix"]["Condition"]["StringLike"] == {"s3:prefix": "serve/*"}
    for statement in statements("rl-data-tool-metric"):
        if any(action.startswith("s3:") for action in listed(statement["Action"])):
            assert statement["Condition"]["StringEquals"] == {"s3:ResourceAccount": ACCOUNT}, statement["Sid"]
    objects = [r for r in resources("rl-data-tool-metric", "s3:GetObject")]
    assert objects == [f"arn:aws:s3:::{LAKE}/serve/*"]


def test_the_tool_role_reaches_one_workgroup_one_database_one_table_and_two_parameters():
    role = "rl-data-tool-metric"
    assert resources(role, "athena:") == {f"arn:aws:athena:eu-north-1:{ACCOUNT}:workgroup/rl-data-agent"}
    assert resources(role, "glue:") == {
        f"arn:aws:glue:eu-north-1:{ACCOUNT}:catalog",
        f"arn:aws:glue:eu-north-1:{ACCOUNT}:database/rl_serve",
        f"arn:aws:glue:eu-north-1:{ACCOUNT}:table/rl_serve/*",
    }
    assert resources(role, "dynamodb:") == {f"arn:aws:dynamodb:eu-north-1:{ACCOUNT}:table/rl-data-agent-budget"}
    assert resources(role, "ssm:") == {
        f"arn:aws:ssm:eu-north-1:{ACCOUNT}:parameter/rl/data/agent/enabled",
        f"arn:aws:ssm:eu-north-1:{ACCOUNT}:parameter/rl/data/serve/release",
    }
    text = json.dumps(render.render(role))
    assert "rl_core" not in text and "rl_mart" not in text and "rl_stg" not in text and "rl_raw" not in text


def test_only_the_pipeline_reaches_the_ids_that_brief_15_reads():
    ids = {f"arn:aws:ssm:eu-north-1:{ACCOUNT}:parameter/rl/data/gateway/{name}" for name in ("id", "policy-engine-id")}
    assert ids <= resources(APPLY, "ssm:") and ids <= resources(PLAN, "ssm:")
    for role in ("rl-data-agent", "rl-data-eval", "rl-data-gateway", "rl-data-tool-metric", DBT):
        assert "/rl/data/gateway/" not in json.dumps(render.render(role)), role


def test_the_parameters_and_the_table_are_the_ones_the_function_uses():
    from gateway.functions.metric import switch

    wanted = {f"arn:aws:ssm:eu-north-1:{ACCOUNT}:parameter{name}" for name in (switch.ENABLED_PARAMETER, switch.RELEASE_PARAMETER)}
    assert resources("rl-data-tool-metric", "ssm:") == wanted


def test_the_gateway_role_invokes_the_two_tool_functions_and_asks_its_own_engine():
    role = "rl-data-gateway"
    assert actions(role) == {
        "lambda:InvokeFunction", "bedrock-agentcore:GetPolicyEngine",
        "bedrock-agentcore:AuthorizeAction", "bedrock-agentcore:PartiallyAuthorizeActions",
    }
    assert resources(role, "lambda:") == {f"arn:aws:lambda:eu-north-1:{ACCOUNT}:function:rl-data-tool-{tool}" for tool in ("metric", "sql")}
    assert "bedrock-agentcore:InvokeGateway" not in actions(role)


def test_only_the_two_agent_roles_may_call_the_gateway():
    callers = {role for role in render.roles() if "bedrock-agentcore:InvokeGateway" in actions(role)}
    assert callers == {"rl-data-agent", "rl-data-eval"}
