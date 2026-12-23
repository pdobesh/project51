"""The role policies of Brief 13: the golden files are the render, and each role holds what PLAN.md (D1,
D2, D17, D18) gives it and nothing else. No AWS: this reads the policies as text.
"""

from __future__ import annotations

import json

import pytest

from bootstrap import render
from kb import contract

ACCOUNT = render.TEST_VALUES["account_id"]
VECTORS = f"arn:aws:s3vectors:eu-north-1:{ACCOUNT}:bucket/{render.TEST_VALUES['kb_vector_bucket']}"
DOCS = f"arn:aws:s3:::{render.TEST_VALUES['kb_docs_bucket']}"
PARAMETERS = f"arn:aws:ssm:eu-north-1:{ACCOUNT}:parameter/rl/data/kb"
FUNCTION = f"arn:aws:lambda:eu-north-1:{ACCOUNT}:function:rl-data-fn-kb-search"
MODEL = f"arn:aws:bedrock:eu-north-1::foundation-model/{contract.MODEL_ID}"

INDEX, SEARCH = "rl-data-ci-index", "rl-data-fn-kb-search"
APPLY, PLAN = "rl-data-ci-apply.brief-13", "rl-data-ci-plan.brief-13"
READS = ("Get", "List", "Describe")


def listed(value: object) -> list:
    return value if isinstance(value, list) else [value]


def statements(name: str) -> list[dict]:
    return render.render(name)["Statement"]


def grants(name: str) -> dict[str, set[str]]:
    """{action: resources}"""
    found: dict[str, set[str]] = {}
    for statement in statements(name):
        for action in listed(statement["Action"]):
            found.setdefault(action, set()).update(listed(statement["Resource"]))
    return found


def test_the_golden_files_are_the_render():
    assert render.roles() == [INDEX, SEARCH]
    assert render.fragments() == [APPLY, PLAN]
    assert render.differences() == []


@pytest.mark.parametrize("name", render.names())
def test_every_statement_allows_exact_actions(name):
    sids = [statement["Sid"] for statement in statements(name)]
    assert len(set(sids)) == len(sids)
    if name in render.fragments():
        assert all(sid.startswith("B13") for sid in sids), "no clash with another brief"
    for statement in statements(name):
        assert statement["Effect"] == "Allow", "the Deny guardrails belong to Brief 11"
        assert statement.keys() <= {"Sid", "Effect", "Action", "Resource", "Condition"}
        for action in listed(statement["Action"]):
            assert "*" not in action, statement["Sid"]
            assert not action.startswith(("iam:", "sts:")), "Brief 11 owns the one iam:PassRole"


@pytest.mark.parametrize("name", render.names())
def test_a_star_resource_stands_only_where_aws_takes_nothing_narrower(name):
    for statement in statements(name):
        if "*" in listed(statement["Resource"]):
            assert statement["Action"] == "ssm:DescribeParameters"
            assert statement["Condition"]["StringEquals"] == {"aws:RequestedRegion": "eu-north-1"}


@pytest.mark.parametrize("name", render.names())
def test_every_s3_statement_requires_the_labs_account(name):
    for statement in statements(name):
        actions = listed(statement["Action"])
        if any(action.startswith("s3:") for action in actions) and actions != ["s3:CreateBucket"]:
            assert statement["Condition"]["StringEquals"] == {"s3:ResourceAccount": ACCOUNT}, statement["Sid"]


# --- the build role ----------------------------------------------------------------------------------


def test_the_build_role_embeds_with_one_model():
    for role in (INDEX, SEARCH):
        assert grants(role)["bedrock:InvokeModel"] == {MODEL}


def test_the_build_role_works_only_on_the_labs_indexes():
    vectors = {action: where for action, where in grants(INDEX).items() if action.startswith("s3vectors:")}
    assert vectors.pop("s3vectors:GetVectorBucket") == vectors.pop("s3vectors:ListIndexes") == {VECTORS}
    assert set(vectors) == {
        f"s3vectors:{action}"
        for action in (
            "CreateIndex", "GetIndex", "DeleteIndex", "TagResource",
            "PutVectors", "GetVectors", "ListVectors", "QueryVectors",
        )
    }  # fmt: skip
    assert all(where == {f"{VECTORS}/index/rl-kb-*"} for where in vectors.values())


def test_the_build_role_writes_only_under_three_prefixes_and_deletes_no_object():
    s3 = {action: where for action, where in grants(INDEX).items() if action.startswith("s3:")}
    assert s3 == {
        "s3:ListBucket": {DOCS},
        "s3:GetObject": {f"{DOCS}/*"},
        "s3:PutObject": {f"{DOCS}/docs/*", f"{DOCS}/cache/*", f"{DOCS}/kb/manifests/*"},
    }


def test_the_build_role_moves_the_pointer_and_cannot_touch_the_switch():
    ssm = {action: where for action, where in grants(INDEX).items() if action.startswith("ssm:")}
    assert ssm == {"ssm:GetParameter": {f"{PARAMETERS}/index_live"}, "ssm:PutParameter": {f"{PARAMETERS}/index_live"}}
    assert "enabled" not in json.dumps(render.render(INDEX))


def test_the_build_role_invokes_the_search_function_only():
    assert {a: r for a, r in grants(INDEX).items() if a.startswith("lambda:")} == {"lambda:InvokeFunction": {FUNCTION}}


def test_only_one_file_on_main_in_the_environment_data_assumes_the_build_role():
    (statement,) = render.golden(INDEX)["trust_policy"]["Statement"]
    issuer = "token.actions.githubusercontent.com"
    assert statement["Principal"] == {"Federated": f"arn:aws:iam::{ACCOUNT}:oidc-provider/{issuer}"}
    assert statement["Action"] == "sts:AssumeRoleWithWebIdentity"
    assert statement["Condition"] == {
        "StringEquals": {
            f"{issuer}:aud": "sts.amazonaws.com",
            f"{issuer}:sub": "repo:pdobesh@354404008/project51@1508367298:environment:data",
            f"{issuer}:job_workflow_ref": "pdobesh/project51/.github/workflows/kb-release.yml@refs/heads/main",
            f"{issuer}:ref": "refs/heads/main",
        }
    }


# --- the search function -----------------------------------------------------------------------------


def test_the_search_function_reads_and_writes_nothing_but_its_log():
    log = f"arn:aws:logs:eu-north-1:{ACCOUNT}:log-group:/aws/lambda/rl-data-fn-kb-search:*"
    assert grants(SEARCH) == {
        "bedrock:InvokeModel": {MODEL},
        "s3vectors:QueryVectors": {f"{VECTORS}/index/rl-kb-v*"},  # not the temporary rl-kb-x-* indexes
        "s3vectors:GetVectors": {f"{VECTORS}/index/rl-kb-v*"},  # needed for a filter and for metadata
        "ssm:GetParameters": {f"{PARAMETERS}/enabled", f"{PARAMETERS}/index_live"},
        "logs:CreateLogStream": {log},
        "logs:PutLogEvents": {log},
    }
    assert render.golden(SEARCH)["trust_policy"]["Statement"][0]["Principal"] == {"Service": "lambda.amazonaws.com"}


def test_every_index_version_is_inside_the_pattern_of_the_search_function():
    assert contract.index_name(1).startswith("rl-kb-v")


# --- what this brief adds to the roles of Brief 11 ---------------------------------------------------


def test_the_plan_fragment_only_reads_and_the_apply_fragment_reads_the_same():
    plan, apply = grants(PLAN), grants(APPLY)
    assert all(action.split(":")[1].startswith(READS) for action in plan)
    assert all(plan[action] <= apply.get(action, set()) for action in plan)


def test_the_apply_fragment_reaches_no_data():
    names = {action.split(":")[1] for action in grants(APPLY)}
    assert not names & {
        "GetObject", "PutObject", "DeleteObject", "GetObjectVersion", "DeleteObjectVersion",
        "PutVectors", "GetVectors", "ListVectors", "QueryVectors", "DeleteVectors", "InvokeFunction", "InvokeModel",
    }  # fmt: skip


def test_the_apply_fragment_deletes_nothing_that_holds_data_or_state():
    """The two buckets and the two parameters are removed by the owner's cleanup, never by a pipeline."""
    deletes = {action for action in grants(APPLY) if action.split(":")[1].startswith("Delete")}
    assert deletes == {"lambda:DeleteFunction", "logs:DeleteLogGroup"}


def test_the_fragments_name_only_this_briefs_resources():
    allowed = {
        VECTORS, DOCS, FUNCTION, f"{PARAMETERS}/enabled", f"{PARAMETERS}/index_live",
        f"arn:aws:logs:eu-north-1:{ACCOUNT}:log-group:/aws/lambda/rl-data-fn-kb-search",
        f"arn:aws:logs:eu-north-1:{ACCOUNT}:log-group:/aws/lambda/rl-data-fn-kb-search:*",  # AWS documents both forms
        f"arn:aws:logs:eu-north-1:{ACCOUNT}:log-group:*",  # DescribeLogGroups
        "*",
    }  # fmt: skip
    for name in render.fragments():
        assert set().union(*grants(name).values()) <= allowed
        assert grants(name)["logs:DescribeLogGroups"] == {f"arn:aws:logs:eu-north-1:{ACCOUNT}:log-group:*"}


@pytest.mark.parametrize("name, largest", [(APPLY, 3_600), (PLAN, 2_600), (INDEX, 2_600), (SEARCH, 1_300)])
def test_the_policies_stay_small(name, largest):
    """The inline policies of one role share 10,240 characters, and all briefs add to the two CI roles."""
    assert render.size(name) <= largest


# --- the renderer ------------------------------------------------------------------------------------


@pytest.mark.parametrize("text", ["${unknown}", "$${account_id}", "%{ if true }", "${upper(region)}"])
def test_the_renderer_refuses_anything_but_known_placeholders(text):
    with pytest.raises(ValueError):
        render.substitute(text, "test")


@pytest.mark.parametrize("trust", [{}, {"service": "x", "github": {}}, {"github": {"environment": "data"}}])
def test_the_renderer_refuses_an_incomplete_trust(trust):
    with pytest.raises(ValueError):
        render.trust_policy("role", trust)
