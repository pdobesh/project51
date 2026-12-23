"""The bootstrap against bootstrap/rules.py: the real golden files pass, and each forbidden thing is refused."""

from __future__ import annotations

import copy
import json

import pytest
import yaml

from bootstrap import golden, rules

ACCOUNT = "111122223333"
APPLY = "rl-data-ci-apply"


@pytest.fixture
def documents():
    return copy.deepcopy(rules.load())


def add(documents, policy: str, **statement) -> None:
    roles, managed = documents
    target = managed[policy]["policy"] if policy in managed else roles[policy]["inline_policies"][policy]
    target["Statement"].append({"Sid": "Added", "Effect": "Allow", **statement})


def refused(documents, text: str) -> None:
    found = rules.problems(*documents)
    assert any(text in problem for problem in found), found


def test_the_golden_files_are_acceptable(documents):
    assert rules.problems(*documents) == []


def test_the_files_of_all_briefs_are_acceptable():
    assert rules.template_problems() == []


def test_every_role_of_every_brief_has_a_golden_file(documents):
    names, sources = set(), {}
    for brief in rules.BRIEFS:
        entry = yaml.safe_load((rules.REPOSITORY / f"brief-{brief}/bootstrap/roles.yaml").read_text(encoding="utf-8"))
        assert (entry["path"], entry["max_session_duration"]) == ("/rl/data/", 3600)
        assert not names & set(entry["roles"])
        names |= set(entry["roles"])
        sources.update(entry["roles"])
    held = rules.held_back()
    assert rules.held_back_problems(held, names, *documents) == []
    assert names - set(held) == set(documents[0])
    for name in documents[0]:
        entry = sources[name]
        asked = {t["service"] for t in rules.as_list(entry["trust"]) if "service" in t}
        assert asked == set(rules.trusted_services(documents[0][name])), name


def test_a_held_back_role_is_nowhere_and_the_list_is_not_stale(documents):
    held = {"rl-data-action": "waits", "rl-data-gone": "waits"}
    assert rules.held_back_problems(held, {"rl-data-action"}, *documents) == ["held-back.yaml: no roles.yaml has the role rl-data-gone"]
    statement = apply_statement(documents, "PassToStatesService")
    statement["Resource"] = [*rules.as_list(statement["Resource"]), f"arn:aws:iam::{ACCOUNT}:role/rl/data/rl-data-action"]
    assert any("is held back" in p for p in rules.held_back_problems(held, set(held), *documents))
    assert rules.held_back_problems({"rl-data-gateway": "waits"}, {"rl-data-gateway"}, *documents)
    assert rules.held_back_problems({"rl-data-action": ""}, {"rl-data-action"}, *rules.load()) == ["held-back.yaml: rl-data-action needs a reason"]


def test_golden_files_hold_only_the_example_account():
    for path in rules.GOLDEN.rglob("*.json"):
        text = path.read_text(encoding="utf-8")
        assert set(rules.re.findall(r"(?<![0-9])\d{12}(?![0-9])", text)) <= {ACCOUNT}, path.name


@pytest.mark.parametrize("policy", [f"{APPLY}-brief-12", "rl-data-ci-plan-brief-14"])
def test_a_part_may_not_deny_or_pass_a_role(documents, policy):
    add(documents, policy, Action="iam:PassRole", Resource=f"arn:aws:iam::{ACCOUNT}:role/rl/data/rl-data-fn-validate")
    refused(documents, "no IAM action in a part")
    documents[1][policy]["policy"]["Statement"][-1].update(Effect="Deny", Action="s3:GetObject")
    refused(documents, "a part holds Allow statements only")


def handed_in(tmp_path, brief: str, name: str, statement: dict) -> list[str]:
    folder = tmp_path / f"brief-{brief}" / "bootstrap" / "policies"
    folder.mkdir(parents=True)
    (tmp_path / "brief-14/bootstrap/policies").mkdir(parents=True, exist_ok=True)
    (tmp_path / "brief-14/bootstrap/policies/rl-data-gateway.json.tftpl").write_text('{"Statement": []}', encoding="utf-8")
    (folder / name).write_text(json.dumps({"Statement": [statement]}), encoding="utf-8")
    return rules.template_problems(tmp_path)


def test_a_function_in_roles_yaml_is_refused(tmp_path):
    folder = tmp_path / "brief-15" / "bootstrap"
    folder.mkdir(parents=True)
    (folder / "roles.yaml").write_text("description: \"${file(\\\"x\\\")}\"\n", encoding="utf-8")
    assert any("brief-15/roles.yaml" in problem for problem in rules.template_problems(tmp_path))


@pytest.mark.parametrize(("name", "statement", "text"), [
    ("rl-data-gateway.brief-15.json.tftpl", {"Effect": "Deny", "Action": "s3:GetObject"}, "Allow statements only"),
    ("rl-data-gateway.brief-15.json.tftpl", {"Effect": "Allow", "Action": ["s3:GetObject", "iam:PassRole"]}, "no IAM action"),
    ("rl-data-gateway.brief-15.json.tftpl", {"Effect": "Allow", "Action": "s3:GetObject", "Resource": "%{ if true }*%{ endif }"}, "no directive"),
    ("rl-data-gateway.brief-15.json.tftpl", {"Effect": "Allow", "Action": "s3:GetObject", "Resource": "${upper(region)}"}, "no directive"),
    ("rl-data-unknown.brief-15.json.tftpl", {"Effect": "Allow", "Action": "s3:GetObject"}, "unknown role"),
    ("rl-data-gateway.brief-12.json.tftpl", {"Effect": "Allow", "Action": "s3:GetObject"}, "does not read"),
])
def test_a_part_is_refused_before_it_is_merged(tmp_path, name, statement, text):
    found = handed_in(tmp_path, "15", name, statement)
    assert any(text in problem for problem in found), found


def test_a_part_for_a_role_of_another_brief_is_accepted_and_merged(tmp_path, documents):
    assert handed_in(tmp_path, "15", "rl-data-gateway.brief-15.json.tftpl", {"Effect": "Allow", "Action": "lambda:InvokeFunction"}) == []
    statements = documents[0]["rl-data-gateway"]["inline_policies"]["rl-data-gateway"]["Statement"]
    (part,) = [s for s in statements if s["Sid"] == "B15InvokeEvidenceTool"]
    assert part["Resource"].endswith(":function:rl-data-tool-evidence")


@pytest.mark.parametrize(("action", "resource"), [
    ("lambda:UpdateFunctionCode", "lambda:eu-north-1:111122223333:function:rl-data-*"),
    ("lambda:UpdateFunctionCode", "lambda:eu-north-1:111122223333:function:*"),
    ("lambda:UpdateFunctionCode", "lambda:eu-north-1:111122223333:function:rl-data-fn-?"),
    ("states:UpdateStateMachine", "states:eu-north-1:111122223333:stateMachine:rl-data-*"),
    ("states:UpdateStateMachine", "states:eu-north-1:111122223333:stateMachine:rl-data-ingest:*"),
    ("states:DescribeExecution", "states:eu-north-1:111122223333:execution:*:*"),
    ("events:PutRule", "events:eu-north-1:111122223333:rule/rl-data-*"),
    ("events:PutRule", "events:eu-north-1:111122223333:event-bus/*"),
    ("scheduler:UpdateSchedule", "scheduler:eu-north-1:111122223333:schedule/default/rl-data-*"),
    ("scheduler:UpdateSchedule", "scheduler:eu-north-1:111122223333:schedule/*/rl-data-freshness"),
    ("lambda:UpdateFunctionCode", "*:eu-north-1:111122223333:function:rl-data-fn-validate"),
    ("lambda:UpdateFunctionCode", "lambda:eu-north-1:111122223333:*"),
])
def test_functions_machines_rules_and_schedules_are_named_exactly(documents, action, resource):
    before = len(rules.problems(*documents))
    add(documents, f"{APPLY}-brief-12", Action=action, Resource=f"arn:aws:{resource}")
    assert len(rules.problems(*documents)) > before


def test_add_permission_needs_a_reason(documents, monkeypatch):
    policy = f"{APPLY}-brief-13"
    add(documents, policy, Action="lambda:AddPermission", Resource=f"arn:aws:lambda:eu-north-1:{ACCOUNT}:function:rl-data-fn-kb-search")
    refused(documents, "without a reason")
    monkeypatch.setitem(rules.ADD_PERMISSION_REASONS, (policy, "Added"), "only for this test")
    assert rules.problems(*documents) == []


def test_star_is_for_listed_actions_in_our_region(documents):
    region = {"StringEquals": {"aws:RequestedRegion": "eu-north-1"}}
    add(documents, f"{APPLY}-brief-12", Action=["logs:DescribeLogGroups", "logs:DeleteLogGroup"], Resource="*", Condition=region)
    refused(documents, "['logs:DeleteLogGroup']")
    documents[1][f"{APPLY}-brief-12"]["policy"]["Statement"][-1] = {
        "Sid": "Added", "Effect": "Allow", "Action": "logs:DescribeLogGroups", "Resource": "*"}
    refused(documents, "without the Region condition")
    add(documents, "rl-data-ci-plan-brief-12", Action="bedrock-agentcore:CreateGateway", Resource="*", Condition=region)
    refused(documents, "without the tag Project")


@pytest.mark.parametrize(("policy", "limit"), [(f"{APPLY}-brief-14", 6144), ("rl-data-gateway", 10240)])
def test_size_limits(documents, policy, limit):
    add(documents, policy, Action="dynamodb:GetItem", Resource=[f"arn:aws:dynamodb:eu-north-1:{ACCOUNT}:table/t{n}" for n in range(limit // 50)])
    refused(documents, f"the limit is {limit}")


def test_trust_size_limit(documents):
    trust = documents[0]["rl-data-agent"]["trust_policy"]["Statement"][0]
    trust["Principal"]["AWS"] = [f"arn:aws:iam::{ACCOUNT}:user/reader{n}" for n in range(60)]
    refused(documents, "the limit is 2048")


def github(documents, role=APPLY) -> dict:
    return documents[0][role]["trust_policy"]["Statement"][0]["Condition"]["StringEquals"]


@pytest.mark.parametrize(("claim", "value"), [
    ("sub", "repo:pdobesh@354404008/project51@1508367298:*"),
    ("sub", "repo:pdobesh/project51:environment:data"),
    ("sub", rules.SUB + "environment:other"),
    ("sub", [rules.SUB + "environment:data", rules.SUB + "pull_request"]),
    ("aud", "someone.else"),
    ("ref", "refs/heads/other"),
    ("job_workflow_ref", "pdobesh/project51/.github/workflows/terraform.yml@refs/heads/other"),
    ("job_workflow_ref", None),
])
def test_github_trust_is_exact(documents, claim, value):
    claims = github(documents)
    claims.pop(rules.OIDC + claim) if value is None else claims.update({rules.OIDC + claim: value})
    refused(documents, f"{APPLY} trust/")


def test_github_trust_uses_stringequals_only(documents):
    condition = documents[0][APPLY]["trust_policy"]["Statement"][0]["Condition"]
    condition["StringLike"] = {rules.OIDC + "sub": rules.SUB + "pull_request"}
    refused(documents, "StringEquals only")


@pytest.mark.parametrize("arn", ["arn:aws:states:eu-north-1:111122223333:stateMachine:*", "arn:aws:bedrock-agentcore:eu-north-1:111122223333:gateway/*"])
def test_no_wildcard_in_the_trust_of_a_service(documents, arn):
    for role in ("rl-data-sfn-ingest", "rl-data-gateway"):
        documents[0][role]["trust_policy"]["Statement"][0]["Condition"]["ArnLike"] = {"aws:SourceArn": arn}
    refused(documents, "rl-data-sfn-ingest trust/StatesService: wildcard")
    refused(documents, "rl-data-gateway trust/AgentCoreGateway: wildcard")


def test_no_wildcard_principal(documents):
    documents[0]["rl-data-agent"]["trust_policy"]["Statement"][0]["Principal"] = {"AWS": "*"}
    refused(documents, "wildcard in a trust policy")


@pytest.mark.parametrize("role", [APPLY, "rl-data-operator", "rl-data-agent", "rl-data-eval"])
def test_these_roles_never_go_to_a_service(documents, role):
    documents[0][role]["trust_policy"]["Statement"].append(
        {"Sid": "LambdaService", "Effect": "Allow", "Principal": {"Service": "lambda.amazonaws.com"}, "Action": "sts:AssumeRole"})
    refused(documents, "may never assume this role")


def apply_statement(documents, sid: str) -> dict:
    (found,) = [s for s in documents[0][APPLY]["inline_policies"][APPLY]["Statement"] if s["Sid"] == sid]
    return found


def test_pass_role_names_the_pairs_of_the_trust_policies(documents):
    apply_statement(documents, "PassToEventsService")["Resource"] = [f"arn:aws:iam::{ACCOUNT}:role/rl/data/rl-data-sfn-ingest"]
    refused(documents, "iam:PassRole and trust.service differ")


def test_pass_role_has_no_pattern_and_a_function(documents):
    statement = apply_statement(documents, "PassRlDataFnValidate")
    statement["Condition"].pop("ArnEquals")
    refused(documents, "its own function only")
    statement["Resource"] = f"arn:aws:iam::{ACCOUNT}:role/rl/data/*"
    refused(documents, "iam:PassRole names exact roles")


def test_other_iam_actions_are_refused(documents):
    add(documents, "rl-data-ci-dbt", Action="iam:GetRole", Resource=f"arn:aws:iam::{ACCOUNT}:role/rl/data/rl-data-agent")
    refused(documents, "only rl-data-ci-apply may pass a role")


def test_golden_reads_the_documents_from_the_test_output():
    message = 'Rendered roles: {"rl-data-x": {"path": "/rl/data/"}}'
    line = json.dumps({"type": "diagnostic", "diagnostic": {"severity": "error", "summary": "s", "detail": message}})
    other = json.dumps({"type": "diagnostic", "diagnostic": {"severity": "error", "summary": "s", "detail": "broken"}})
    files, others = golden.rendered(f"not json\n{line}\n{other}\n")
    assert files == {rules.GOLDEN / "rl-data-x.json": {"path": "/rl/data/"}}
    assert others == ["s: broken"]
    with pytest.raises(ValueError):
        golden.rendered(line.replace("rl-data-x", "../../x"))
