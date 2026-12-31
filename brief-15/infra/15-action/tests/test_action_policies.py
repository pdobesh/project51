"""The policies of rl-data-action and rl-data-ci-action hold what the machine and the job call, and nothing else.

Read as text; what IAM decides is shown live. The trust and the golden files are tested in bootstrap/tests.
"""

from __future__ import annotations

import json
import re

import pytest
from action_machine import ACCOUNT, definition, every_state

from bootstrap import render
from triage_ops import proposal_store

LAKE, RESULTS = (f"arn:aws:s3:::{render.TEST_VALUES[name]}" for name in ("lake_bucket", "results_bucket"))
GLUE, STATES = f"arn:aws:glue:eu-north-1:{ACCOUNT}", f"arn:aws:states:eu-north-1:{ACCOUNT}"
OPS = f"{LAKE}/tables/rl_ops"
FILES = ("s3:GetObject", "s3:PutObject", "s3:AbortMultipartUpload", "s3:ListMultipartUploadParts")
CATALOG = (f"{GLUE}:catalog", f"{GLUE}:database/rl_ops")


def listed(value) -> list:
    return value if isinstance(value, list) else [value]


def statements(role: str) -> list[dict]:
    return render.render(role)["Statement"]


def pairs(role: str) -> set[tuple[str, str]]:
    found = [(action, resource) for statement in statements(role) for action in listed(statement["Action"]) for resource in listed(statement["Resource"])]
    assert len(found) == len(set(found)), "nothing is allowed twice"
    return set(found)


def test_the_machine_may_do_exactly_this():
    workgroup = f"arn:aws:athena:eu-north-1:{ACCOUNT}:workgroup/rl-data-ingest"
    assert pairs("rl-data-action") == {
        *((f"athena:{name}", workgroup) for name in ("StartQueryExecution", "GetQueryExecution", "GetQueryResults", "StopQueryExecution", "GetWorkGroup")),
        ("athena:GetDataCatalog", f"arn:aws:athena:eu-north-1:{ACCOUNT}:datacatalog/AwsDataCatalog"),
        *((action, resource) for action in ("glue:GetDatabase", "glue:GetTable")
          for resource in (*CATALOG, *(f"{GLUE}:table/rl_ops/{name}" for name in ("ops_actions", "ops_batches", "v_batch_status")))),
        *(("glue:UpdateTable", resource) for resource in (*CATALOG, f"{GLUE}:table/rl_ops/ops_actions")),
        ("s3:GetObject", f"{OPS}/ops_batches/*"),
        *((action, f"{OPS}/ops_actions/*") for action in FILES),
        *((action, f"{RESULTS}/ingest/*") for action in FILES),
        *((action, bucket) for action in ("s3:ListBucket", "s3:GetBucketLocation") for bucket in (LAKE, RESULTS)),
        ("states:StartExecution", f"{STATES}:stateMachine:rl-data-unpublish"),
        ("states:DescribeExecution", f"{STATES}:execution:rl-data-unpublish:*"),
    }


def test_the_job_may_read_proposals_read_the_switch_and_start_this_machine():
    assert pairs("rl-data-ci-action") == {
        ("s3:GetObject", f"{LAKE}/{proposal_store.PREFIX}*"),
        ("ssm:GetParameters", f"arn:aws:ssm:eu-north-1:{ACCOUNT}:parameter/rl/data/agent/enabled"),
        ("states:StartExecution", f"{STATES}:stateMachine:rl-data-action"),
    }


@pytest.mark.parametrize("role", ["rl-data-action", "rl-data-ci-action"])
def test_every_statement_allows_and_names_the_account(role):
    for statement in statements(role):
        assert statement["Effect"] == "Allow" and not any("*" in action for action in listed(statement["Action"])), statement["Sid"]
        condition = statement.get("Condition", {}).get("StringEquals", {})
        if listed(statement["Action"])[0].startswith("s3:"):
            assert condition == {"s3:ResourceAccount": ACCOUNT}, statement["Sid"]
        assert "*" not in listed(statement["Resource"]), statement["Sid"]
    template = (render.TEMPLATES / f"{role}{render.SUFFIX}").read_text(encoding="utf-8")
    assert not re.search(r"\d{12}", template)


def test_the_policy_covers_the_calls_of_the_definition():
    """A new state has to bring its right with it."""
    needs = {
        "arn:aws:states:::athena:startQueryExecution": "athena:StartQueryExecution",
        "arn:aws:states:::athena:getQueryExecution": "athena:GetQueryExecution",
        "arn:aws:states:::athena:stopQueryExecution": "athena:StopQueryExecution",
        "arn:aws:states:::athena:getQueryResults": "athena:GetQueryResults",
        "arn:aws:states:::states:startExecution": "states:StartExecution",
        "arn:aws:states:::aws-sdk:sfn:describeExecution": "states:DescribeExecution",
    }
    states = every_state(definition()).values()
    allowed = pairs("rl-data-action")
    assert {needs[state["Resource"]] for state in states if state["Type"] == "Task"} <= {action for action, _ in allowed}
    parameters = [state["Parameters"] for state in states if state["Type"] == "Task"]
    queries = [item for item in parameters if "WorkGroup" in item]
    assert len(queries) == 3
    for query in queries:
        assert ("athena:StartQueryExecution", f"arn:aws:athena:eu-north-1:{ACCOUNT}:workgroup/{query['WorkGroup']}") in allowed
        assert ("s3:PutObject", query["ResultConfiguration"]["OutputLocation"].replace("s3://", "arn:aws:s3:::") + "*") in allowed
        assert all(("glue:GetTable", f"{GLUE}:table/rl_ops/{table}") in allowed for table in re.findall(r"rl_ops\.(\w+)", query["QueryString"]))
    (start,) = (item for item in parameters if "StateMachineArn" in item)
    assert ("states:StartExecution", start["StateMachineArn"]) in allowed


def test_the_notes_name_every_statement():
    notes = (render.TEMPLATES / "ACTION_ROLES.md").read_text(encoding="utf-8")
    for role in ("rl-data-action", "rl-data-ci-action"):
        assert all(f"`{statement['Sid']}`" in notes for statement in statements(role))
    assert set(re.findall(r"\d{12}", notes + json.dumps(statements("rl-data-action")))) == {ACCOUNT}
