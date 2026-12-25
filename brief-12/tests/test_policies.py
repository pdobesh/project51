"""The policies Brief 12 hands to the shared bootstrap (bootstrap/policies/README.md) follow Brief 6's
rules and Brief 12's own (D19). Checked on the documents rendered for the test account, before the
bootstrap of Brief 11 merges them and writes the golden files.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import yaml

BOOTSTRAP = Path(__file__).resolve().parents[1] / "bootstrap"
SUFFIX, FRAGMENT = ".json.tftpl", ".brief-12"
PLACEHOLDER = re.compile(r"\$\{(\w+)\}")

ACCOUNT = "111122223333"
REGION = "eu-north-1"
# The only variables Brief 11 fills in (its PLAN.md 10.4). A new one has to be asked for.
VARIABLES = {
    "partition": "aws",
    "region": REGION,
    "account_id": ACCOUNT,
    "raw_bucket": f"rl-data-raw-{ACCOUNT}-{REGION}",
    "lake_bucket": f"rl-data-lake-{ACCOUNT}-{REGION}",
    "results_bucket": f"rl-data-athena-results-{ACCOUNT}-{REGION}",
    "state_bucket": f"tfstate-{ACCOUNT}-{REGION}",
}

# "Resource": "*" is allowed for these actions only, each with the region condition. AWS defines no
# resource type for them, so a narrower resource would grant nothing.
STAR_ALLOWED = {"logs:DescribeLogGroups"}

NEW_ROLES = {"rl-data-sfn-ingest", "rl-data-fn-validate", "rl-data-fn-diagnose", "rl-data-events-ingest", "rl-data-operator"}
FRAGMENT_ROLES = {"rl-data-ci-apply", "rl-data-ci-plan", "rl-data-ci-dbt"}


def render(text: str) -> str:
    return PLACEHOLDER.sub(lambda m: VARIABLES[m.group(1)], text)


def template_names() -> set[str]:
    return {p.name[: -len(SUFFIX)] for p in (BOOTSTRAP / "policies").glob(f"*{SUFFIX}")}


def statements(doc: dict):
    for s in doc["Statement"]:
        yield s, [s["Action"]] if isinstance(s["Action"], str) else list(s["Action"]), \
            [s["Resource"]] if isinstance(s["Resource"], str) else list(s["Resource"])


@pytest.fixture(scope="module")
def docs() -> dict[str, dict]:
    """role name -> rendered document; a fragment stands under the name of the role it extends."""
    return {name.removesuffix(FRAGMENT): json.loads(render((BOOTSTRAP / "policies" / f"{name}{SUFFIX}").read_text(encoding="utf-8")))
            for name in template_names()}


@pytest.fixture(scope="module")
def roles() -> dict:
    return yaml.safe_load((BOOTSTRAP / "roles.yaml").read_text(encoding="utf-8"))


def test_the_documented_roles_exist(roles):
    assert template_names() == NEW_ROLES | {f"{r}{FRAGMENT}" for r in FRAGMENT_ROLES}
    assert set(roles["roles"]) == NEW_ROLES
    assert roles["path"] == "/rl/data/" and roles["max_session_duration"] == 3600


def test_who_may_assume_the_roles(roles):
    seen = {}
    for name, role in roles["roles"].items():
        trusts = role["trust"] if isinstance(role["trust"], list) else [role["trust"]]
        for trust in trusts:
            assert set(trust) in ({"identities"}, {"service"}, {"service", "source_arn"}), name
            if "source_arn" in trust:
                listed = trust["source_arn"]
                for arn in map(render, listed if isinstance(listed, list) else [listed]):
                    assert arn.startswith("arn:aws:") and f":{REGION}:{ACCOUNT}:" in arn and "*" not in arn, arn
            elif "service" in trust:
                assert trust["service"] == "lambda.amazonaws.com", f"{name}: this service sends aws:SourceArn, require it"
        seen[name] = [t.get("service", t.get("identities")) for t in trusts]
    assert seen["rl-data-operator"] == ["owner_operator"], "Claude's read-only identity must not send batches"
    assert seen["rl-data-events-ingest"] == ["events.amazonaws.com", "scheduler.amazonaws.com"]


def test_statements_are_allow_with_the_five_keys_only(docs):
    for role, doc in docs.items():
        assert doc["Version"] == "2012-10-17"
        sids = [s["Sid"] for s in doc["Statement"]]
        assert len(sids) == len(set(sids)), f"{role}: duplicate Sid"
        for s, _, _ in statements(doc):
            assert s["Effect"] == "Allow", f"{role}/{s['Sid']}: no Deny; what a role must not do it does not have"
            assert set(s) <= {"Sid", "Effect", "Action", "Resource", "Condition"}, f"{role}/{s['Sid']}: {set(s)}"


def test_no_action_contains_a_wildcard(docs):
    for role, doc in docs.items():
        for s, actions, _ in statements(doc):
            for a in actions:
                assert "*" not in a and ":" in a, f"{role}/{s['Sid']}: {a}"


def test_star_resources_only_for_listed_actions_with_the_region(docs):
    for role, doc in docs.items():
        for s, actions, resources in statements(doc):
            if "*" in resources:
                assert set(actions) <= STAR_ALLOWED, f"{role}/{s['Sid']}: {actions} on *"
                assert s["Condition"]["StringEquals"]["aws:RequestedRegion"] == REGION, f"{role}/{s['Sid']}"


def test_every_s3_statement_carries_the_resource_account(docs):
    for role, doc in docs.items():
        for s, actions, _ in statements(doc):
            if any(a.startswith("s3:") for a in actions):
                assert s["Condition"]["StringEquals"]["s3:ResourceAccount"] == ACCOUNT, f"{role}/{s['Sid']}"


def test_every_resource_names_the_test_account_or_a_lab_bucket(docs):
    for role, doc in docs.items():
        for s, _, resources in statements(doc):
            for r in resources:
                if r == "*":
                    continue
                assert r.startswith("arn:aws:"), f"{role}/{s['Sid']}: {r}"
                if r.startswith("arn:aws:s3:::"):
                    assert f"-{ACCOUNT}-{REGION}" in r, f"{role}/{s['Sid']}: S3 resource must be a lab bucket: {r}"
                else:
                    assert f":{ACCOUNT}:" in r, f"{role}/{s['Sid']}: {r}"
                    assert f":{REGION}:" in r or ":iam::" in r, f"{role}/{s['Sid']}: {r}"


def test_inline_policies_fit_the_iam_limit(docs):
    for role, doc in docs.items():
        compact = json.dumps({"Version": doc["Version"], "Statement": doc["Statement"]}, separators=(",", ":"))
        # A role has 10,240 characters for all its inline policies, and five briefs share the CI roles.
        assert len(compact) <= (4096 if role in FRAGMENT_ROLES else 10240), f"{role}: {len(compact)} characters"


# --- Brief 12's own rules (D19) -------------------------------------------------------------------

def all_actions(doc: dict) -> set[str]:
    return {a for _, actions, _ in statements(doc) for a in actions}


def test_no_iam_action_at_all(docs):
    """iam:PassRole stays in Brief 11's base policy (policies/README.md names the pairs of role and service)."""
    for role, doc in docs.items():
        assert not any(a.startswith("iam:") for a in all_actions(doc)), role


def test_the_plan_may_validate_the_state_machine(docs):
    """The provider calls it while it plans; without it every plan fails. The right is in Brief 11's base policies."""
    action = "states:ValidateStateMachineDefinition"
    for role in ("rl-data-ci-plan", "rl-data-ci-apply"):
        base = Path(__file__).resolve().parents[2] / "brief-11" / "bootstrap" / "policies" / f"{role}.json.tftpl"
        assert f'"{action}"' in base.read_text(encoding="utf-8"), f"{role}: Brief 11's base policy lost {action}"
        assert action not in all_actions(docs[role]), f"{role}: it is in the base policy, not needed twice"


def test_the_operator_cannot_delete_start_or_write_outside_incoming(docs):
    doc = docs["rl-data-operator"]
    actions = all_actions(doc)
    assert not any(a.startswith("s3:Delete") for a in actions)
    assert not any(a.startswith("s3:PutBucket") or a.startswith("s3:PutObjectAcl") for a in actions)
    assert "states:StartExecution" not in actions and "states:StopExecution" not in actions and "states:RedriveExecution" not in actions
    assert "lambda:InvokeFunction" not in actions
    assert not any(a.startswith("glue:") and not a.startswith("glue:Get") and not a.startswith("glue:BatchGet") for a in actions)
    assert not any(a.startswith("dynamodb:") for a in actions)
    for s, acts, resources in statements(doc):
        if "s3:PutObject" in acts:
            for r in resources:
                # not the whole of incoming/: the real sources would let a made-up batch pass as measured data
                assert r.endswith(("/incoming/source=synthetic_drills/*", "/incoming/source=data_drill_results/*", "/ingest/*")), f"operator writes {r}"
    # and what it must be able to do
    assert {"s3:PutObject", "athena:StartQueryExecution", "states:DescribeExecution", "states:GetExecutionHistory", "states:ListExecutions"} <= actions


def test_invoke_function_belongs_to_the_state_machine_role_only(docs):
    for role, doc in docs.items():
        has = "lambda:InvokeFunction" in all_actions(doc)
        assert has == (role == "rl-data-sfn-ingest"), role
    for s, actions, resources in statements(docs["rl-data-sfn-ingest"]):
        if "lambda:InvokeFunction" in actions:
            assert set(resources) == {f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:rl-data-fn-validate",
                                      f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:rl-data-fn-diagnose"}


def test_the_state_machine_role_writes_only_where_the_pipeline_writes(docs):
    doc = docs["rl-data-sfn-ingest"]
    for s, actions, resources in statements(doc):
        if "s3:PutObject" in actions:
            for r in resources:
                assert r.endswith(("/quarantine/*", "/tables/rl_stg/*", "/tables/rl_ops/ops_batches/*", "/tables/rl_ops/ops_dq_results/*",
                                   "/tables/rl_ops/ops_quarantine/*", "/ingest/*")), f"sfn writes {r}"
        if any(a.startswith("s3:Delete") for a in actions):
            pytest.fail(f"{s['Sid']}: the pipeline never deletes")
    actions = all_actions(doc)
    assert "glue:UpdateTable" in actions, "Iceberg commits update the Glue table"
    assert {a for a in actions if a.startswith("dynamodb:")} == {"dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:DeleteItem"}
    assert not any(a.startswith("iam:") for a in actions)
    states = {a: set(resources) for _, acts, resources in statements(doc) for a in acts if a.startswith("states:")}
    assert states == {"states:DescribeExecution": {f"arn:aws:states:{REGION}:{ACCOUNT}:execution:{name}:*"
                                                   for name in ("rl-data-ingest", "rl-data-unpublish")}}, "only the two that take the lock"
    for s, acts, resources in statements(doc):
        if "glue:UpdateTable" in acts:
            tables = [r for r in resources if ":table/" in r]
            written = ("rl_stg/stg_events", "rl_ops/ops_batches", "rl_ops/ops_dq_results", "rl_ops/ops_quarantine")
            assert set(tables) == {f"arn:aws:glue:{REGION}:{ACCOUNT}:table/{name}" for name in written}


def test_lambda_roles_are_minimal(docs):
    assert all_actions(docs["rl-data-fn-diagnose"]) == {"logs:CreateLogStream", "logs:PutLogEvents"}
    validate = all_actions(docs["rl-data-fn-validate"])
    assert validate == {"s3:GetObject", "s3:GetObjectVersion", "logs:CreateLogStream", "logs:PutLogEvents"}
    for s, actions, resources in statements(docs["rl-data-fn-validate"]):
        if "s3:GetObject" in actions:
            assert resources == [f"arn:aws:s3:::rl-data-raw-{ACCOUNT}-{REGION}/incoming/*"]


def test_events_role_starts_the_two_machines_and_nothing_else(docs):
    doc = docs["rl-data-events-ingest"]
    assert all_actions(doc) == {"states:StartExecution"}
    (_, _, resources), = list(statements(doc))
    assert set(resources) == {f"arn:aws:states:{REGION}:{ACCOUNT}:stateMachine:rl-data-ingest",
                              f"arn:aws:states:{REGION}:{ACCOUNT}:stateMachine:rl-data-freshness"}


def test_apply_fragment_touches_only_rl_data_resources(docs):
    for role in FRAGMENT_ROLES:
        for s, actions, resources in statements(docs[role]):
            for r in resources:
                if r == "*":
                    continue
                ok = ("rl-data-" in r) or (":table/rl_raw/quarantine_events" in r) or r.endswith(":catalog") \
                    or r.endswith(":database/rl_raw")
                if role == "rl-data-ci-dbt":
                    ok = ok or r.endswith(":database/rl_ops") or r.endswith(":table/rl_ops/*")
                assert ok, f"{role}/{s['Sid']}: {r}"
    plan_actions = all_actions(docs["rl-data-ci-plan"])
    assert all(a.split(":")[1].startswith(("Get", "Describe", "List", "Validate")) for a in plan_actions), plan_actions
    assert plan_actions < all_actions(docs["rl-data-ci-apply"]), "an apply refreshes first, so it needs every read of the plan"


# definition file -> name of the state machine
MACHINES = {"statemachine": "rl-data-ingest", "freshness": "rl-data-freshness", "unpublish": "rl-data-unpublish"}


@pytest.mark.parametrize("role", ["rl-data-ci-apply", "rl-data-ci-plan"])
def test_the_ci_roles_name_every_resource_exactly(docs, role):
    """With function:rl-data-* the role could put its own code under the role of another brief, and
    lambda:UpdateFunctionCode does not even need iam:PassRole (security finding, 2026-12-23)."""
    named: dict[str, set[str]] = {}
    for s, _, resources in statements(docs[role]):
        for r in resources:
            if r == "*":
                continue  # only the two actions of STAR_ALLOWED
            name = r.removesuffix(":*") if ":log-group:" in r else r
            assert "*" not in name and "?" not in name, f"{s['Sid']}: {r}"
            service, rest = name.split(":", 5)[2], name.split(":", 5)[5]
            named.setdefault(service, set()).add(rest)
    assert {p.name.removesuffix(".asl.json") for p in (BOOTSTRAP.parent / "infra" / "12-ingest").glob("*.asl.json")} == set(MACHINES)
    functions = {r.rsplit(":", 1)[1] for _, actions, resources in statements(docs["rl-data-sfn-ingest"])
                 if "lambda:InvokeFunction" in actions for r in resources}
    assert named == {
        "states": {f"stateMachine:{name}" for name in MACHINES.values()},
        "lambda": {f"function:{name}" for name in functions},
        "logs": {f"log-group:/aws/lambda/{name}" for name in functions},
        "events": {"rule/rl-data-ingest", "rule/rl-data-freshness"},
        "scheduler": {"schedule/default/rl-data-freshness"},
        "dynamodb": {"table/rl-data-locks"},
        "athena": {"workgroup/rl-data-ingest"},
        "glue": {"catalog", "database/rl_raw", "table/rl_raw/quarantine_events"},
    }


def test_nobody_may_open_a_function_to_others(docs):
    for role, doc in docs.items():
        assert not {"lambda:AddPermission", "lambda:RemovePermission", "lambda:CreateFunctionUrlConfig"} & all_actions(doc), role


def test_the_readme_names_the_roles_a_service_gets(roles):
    """Brief 11 derives iam:PassRole from the trust; the table shows the reader what comes out."""
    pairs = set()
    for name, role in roles["roles"].items():
        for trust in role["trust"] if isinstance(role["trust"], list) else [role["trust"]]:
            if "service" in trust:
                pairs.add((trust["service"], name))
    readme = (BOOTSTRAP / "policies" / "README.md").read_text(encoding="utf-8")
    table = {(service, name) for service, names in re.findall(r"^\| `(\w+\.amazonaws\.com)` \| (.+) \|$", readme, flags=re.M)
             for name in re.findall(r"`([\w-]+)`", names)}
    assert table == pairs and "rl-data-operator" not in {name for _, name in pairs}


def test_dbt_fragment_covers_the_migration_and_nothing_else(docs):
    doc = docs["rl-data-ci-dbt"]
    actions = all_actions(doc)
    assert {"glue:CreateTable", "glue:UpdateTable", "s3:PutObject", "s3:GetObject"} <= actions
    assert not any(a.startswith(("glue:Delete", "s3:Delete", "iam:", "lambda:", "dynamodb:")) for a in actions), actions
    for s, acts, resources in statements(doc):
        for r in resources:
            assert "rl_ops" in r or r.endswith(":catalog") or acts[0].startswith("states:"), f"{s['Sid']}: {r}"


def test_only_the_approved_job_starts_the_removal_of_a_batch(docs):
    """rl-data-ci-dbt is handed out by the environment `data` only (D17). No event, schedule or person
    may start the machine, and this role may start nothing else."""
    machine = f"arn:aws:states:{REGION}:{ACCOUNT}:stateMachine:rl-data-unpublish"
    starts = {role: {r for _, actions, resources in statements(doc) if "states:StartExecution" in actions for r in resources}
              for role, doc in docs.items()}
    assert starts["rl-data-ci-dbt"] == {machine}
    assert [role for role, targets in starts.items() if machine in targets or any("*" in t for t in targets)] == ["rl-data-ci-dbt"]
    states = {a: resources for _, actions, resources in statements(docs["rl-data-ci-dbt"]) for a in actions if a.startswith("states:")}
    assert states == {"states:StartExecution": [machine],
                      "states:DescribeExecution": [machine.replace(":stateMachine:", ":execution:") + ":*"]}


def test_the_migration_writes_where_the_policies_allow(docs):
    source = (BOOTSTRAP.parent / "tools" / "migrate.py").read_text(encoding="utf-8")
    prefix = re.search(r'"--ops-prefix", default="([^"]+)"', source).group(1)
    for role in ("rl-data-ci-dbt", "rl-data-sfn-ingest", "rl-data-operator"):
        s3 = {r for _, actions, resources in statements(docs[role]) if "s3:GetObject" in actions for r in resources}
        # the machine writes three tables and may touch no other one; the other two roles have the whole prefix
        tails = [f"{t}/*" for t in ("ops_batches", "ops_dq_results", "ops_quarantine")] if role == "rl-data-sfn-ingest" else ["*"]
        assert {f"arn:aws:s3:::{VARIABLES['lake_bucket']}/{prefix}{tail}" for tail in tails} <= s3, role
