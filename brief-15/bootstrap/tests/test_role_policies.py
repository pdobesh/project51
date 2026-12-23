"""The role policies of Brief 15: the golden files are the render, the evidence role reads what its tools need and
writes nothing, and the agent's role is not touched. No AWS.

This reads the policies as text. What IAM decides is shown live, by denied calls of the role.
"""

from __future__ import annotations

import json
import re

import pytest

from bootstrap import render

ROLE = "rl-data-tool-evidence"
GATEWAY = "rl-data-gateway.brief-15"
ACCOUNT = render.TEST_VALUES["account_id"]
RAW, LAKE = (f"arn:aws:s3:::{render.TEST_VALUES[name]}" for name in ("raw_bucket", "lake_bucket"))
TABLE_PREFIXES = ["tables/rl_ops/ops_batches/*", "tables/rl_ops/ops_dq_results/*", "tables/rl_ops/ops_quarantine/*", "tables/rl_stg/stg_events/*"]

# The one Deny: these events name the class of every drill.
ANSWERS = {"Sid": "NeverReadDrillResults", "Effect": "Deny", "Action": "s3:GetObject", "Resource": f"{RAW}/incoming/source=data_drill_results/*"}

# Every resource of this brief that holds an asterisk. Each ends in one, below a full prefix.
PATTERNS = {f"{RAW}/incoming/*", *(f"{LAKE}/{prefix}" for prefix in TABLE_PREFIXES),
            f"arn:aws:logs:eu-north-1:{ACCOUNT}:log-group:/aws/lambda/{ROLE}:*"}


def listed(value) -> list:
    return value if isinstance(value, list) else [value]


def statements(name: str) -> list[dict]:
    """What a policy allows. The Deny has a test of its own."""
    return [statement for statement in render.render(name)["Statement"] if statement != ANSWERS]


def actions(name: str) -> set[str]:
    return {action for statement in statements(name) for action in listed(statement["Action"])}


def resources(name: str, prefix: str) -> set[str]:
    return {
        resource for statement in statements(name) if any(action.startswith(prefix) for action in listed(statement["Action"]))
        for resource in listed(statement["Resource"])
    }


def test_the_golden_files_are_the_render_of_one_role_and_one_fragment():
    assert render.roles() == [ROLE] and render.fragments() == [GATEWAY]
    assert render.differences() == [] and render.main(["--check"]) == 0


def test_a_changed_a_missing_and_an_extra_golden_file_are_found(tmp_path, monkeypatch):
    monkeypatch.setattr(render, "GOLDEN", tmp_path)
    assert render.main(["--check"]) == 1
    assert render.main(["--write"]) == 0 and render.differences() == []
    (tmp_path / f"{ROLE}.json").write_text("{}\n", encoding="utf-8")
    (tmp_path / "other.json").write_text("{}\n", encoding="utf-8")
    assert render.differences() == [ROLE, "other"]


@pytest.mark.parametrize("text", ['"${account_id}${kb_docs_bucket}"', '%{ if true }"x"%{ endif }', '"$${*}"', '"${upper(region)}"'])
def test_a_template_with_other_syntax_or_another_variable_is_refused(text):
    with pytest.raises(ValueError):
        render.substitute(text, "x")


@pytest.mark.parametrize("name", render.names())
def test_a_policy_allows_exact_actions_on_named_resources(name):
    for statement in statements(name):
        assert statement["Effect"] == "Allow" and set(statement) <= {"Sid", "Effect", "Action", "Resource", "Condition"}
        assert all(re.fullmatch(r"[a-z0-9-]+:[A-Za-z]+", action) for action in listed(statement["Action"])), statement["Sid"]
        for resource in listed(statement["Resource"]):
            assert resource.startswith("arn:aws:") and ("*" not in resource or resource in PATTERNS), resource
    assert len({statement["Sid"] for statement in statements(name)}) == len(statements(name))


def test_the_evidence_role_holds_exactly_these_actions():
    assert actions(ROLE) == {
        "athena:StartQueryExecution", "athena:GetQueryExecution", "athena:GetQueryResults", "athena:StopQueryExecution",
        "glue:GetDatabase", "glue:GetTable",
        "s3:GetObject", "s3:ListBucket", "s3:GetBucketLocation",
        "ssm:GetParameters",
        "logs:CreateLogStream", "logs:PutLogEvents",
    }


@pytest.mark.parametrize("name", render.names())
def test_nothing_here_writes_to_s3_or_starts_an_execution(name):
    s3 = {action for action in actions(name) if action.startswith("s3:")}
    assert s3 <= {"s3:GetObject", "s3:ListBucket", "s3:GetBucketLocation"}
    assert not {action.split(":")[0] for action in actions(name)} & {"states", "iam", "sts", "bedrock", "bedrock-agentcore", "events", "dynamodb"}


def test_the_evidence_role_queries_in_one_workgroup_and_reads_six_tables():
    glue = f"arn:aws:glue:eu-north-1:{ACCOUNT}"
    assert resources(ROLE, "athena:") == {f"arn:aws:athena:eu-north-1:{ACCOUNT}:workgroup/rl-data-agent"}
    assert resources(ROLE, "glue:") == {
        f"{glue}:catalog", f"{glue}:database/rl_ops", f"{glue}:database/rl_raw", f"{glue}:database/rl_stg",
        f"{glue}:table/rl_ops/ops_batches", f"{glue}:table/rl_ops/v_batch_status", f"{glue}:table/rl_ops/ops_dq_results",
        f"{glue}:table/rl_ops/ops_quarantine", f"{glue}:table/rl_raw/events", f"{glue}:table/rl_stg/stg_events",
    }


def test_s3_is_read_and_listed_under_the_same_prefixes_and_only_in_the_labs_account():
    assert resources(ROLE, "s3:GetObject") == {f"{RAW}/incoming/*", *(f"{LAKE}/{prefix}" for prefix in TABLE_PREFIXES)}
    by_sid = {statement["Sid"]: statement for statement in statements(ROLE)}
    prefixes = {statement["Resource"]: listed(statement["Condition"]["StringLike"]["s3:prefix"])
                for statement in by_sid.values() if statement["Action"] == "s3:ListBucket"}
    assert prefixes == {RAW: ["incoming/*"], LAKE: TABLE_PREFIXES}
    for statement in by_sid.values():
        if any(action.startswith("s3:") for action in listed(statement["Action"])):
            assert statement["Condition"]["StringEquals"] == {"s3:ResourceAccount": ACCOUNT}, statement["Sid"]


def test_the_evidence_role_cannot_read_the_answers():
    """Whatever a query asks for: the raw events of this source name the class of every drill."""
    assert render.render(ROLE)["Statement"].count(ANSWERS) == 1 and ANSWERS not in render.render(GATEWAY)["Statement"]
    from triage_tools import vocabulary
    assert vocabulary.ANSWER_SOURCES == ("data_drill_results",)


def test_the_evidence_role_reads_the_switch_and_writes_its_own_log():
    assert resources(ROLE, "ssm:") == {f"arn:aws:ssm:eu-north-1:{ACCOUNT}:parameter/rl/data/agent/enabled"}
    assert resources(ROLE, "logs:") == {f"arn:aws:logs:eu-north-1:{ACCOUNT}:log-group:/aws/lambda/{ROLE}:*"}


def test_only_lambda_assumes_the_evidence_role():
    golden = render.golden(ROLE)
    assert golden["trust_policy"]["Statement"] == [
        {"Sid": "LambdaService", "Effect": "Allow", "Principal": {"Service": "lambda.amazonaws.com"}, "Action": "sts:AssumeRole"}]
    assert (golden["path"], golden["max_session_duration"], golden["managed_policy_arns"]) == ("/rl/data/", 3600, [])


def test_the_gateway_fragment_invokes_the_evidence_function_and_nothing_else():
    golden = render.golden(GATEWAY)
    assert golden["merged_into"] == "rl-data-gateway" and actions(GATEWAY) == {"lambda:InvokeFunction"}
    assert resources(GATEWAY, "lambda:") == {f"arn:aws:lambda:eu-north-1:{ACCOUNT}:function:{ROLE}"}


def test_the_agents_role_gets_no_policy_and_no_fragment():
    """Acceptance check: rl-data-agent has the same policy as after Brief 14."""
    targets = {name.removesuffix(render.FRAGMENT) for name in render.names()} | set(render.role_entries()["roles"])
    assert targets == {ROLE, "rl-data-gateway"}
    files = [path.name for folder in (render.TEMPLATES, render.GOLDEN) for path in folder.iterdir()]
    assert files and not [name for name in files if name.startswith("rl-data-agent")]


def test_the_templates_name_no_account_and_the_readme_names_every_statement():
    readme = (render.TEMPLATES / "README.md").read_text(encoding="utf-8")
    for name in render.names():
        assert not re.search(r"\d{12}", (render.TEMPLATES / f"{name}{render.SUFFIX}").read_text(encoding="utf-8"))
        assert all(f"`{statement['Sid']}`" in readme for statement in render.render(name)["Statement"])
    assert set(re.findall(r"\d{12}", readme + json.dumps(render.role_entries()))) == {ACCOUNT}
