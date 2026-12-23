"""Ask IAM about the golden files of the bootstrap, before anything is applied. Read-only; not part of CI.

From brief-11/, by hand, with the read-only profile:

    python tools/check_golden.py --profile default

  1. Access Analyzer ValidatePolicy on every trust, inline and managed policy: grammar, unknown actions.
  2. iam:SimulateCustomPolicy on the cases below: what a role must be able to do and what it must not.

The documents are rendered for account 111122223333, so no real resource is named. Exit code 1 if there is an
unexpected finding or a case that is not as expected. The simulator does not evaluate resource policies or
the trust policy, and it does not prove which condition keys a service really sends: only the first apply does.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bootstrap import rules  # noqa: E402
from tools.probe_safety import Masker  # noqa: E402

A, R = "111122223333", "eu-north-1"
ROLE = f"arn:aws:iam::{A}:role/rl/data/"
FUNCTION = f"arn:aws:lambda:{R}:{A}:function:"
STATE = f"arn:aws:s3:::tfstate-{A}-{R}/project51/"
RAW, LAKE, RESULTS, DOCS = (f"arn:aws:s3:::rl-data-{name}-{A}-{R}" for name in ("raw", "lake", "athena-results", "kb-docs"))
GLUE = f"arn:aws:glue:{R}:{A}:"
WORKGROUP = f"arn:aws:athena:{R}:{A}:workgroup/"
MACHINE = f"arn:aws:states:{R}:{A}:stateMachine:"

OWN = {"s3:ResourceAccount": A}
FOREIGN = {"s3:ResourceAccount": "444455556666"}
YES, NO, DENIED = "allowed", "implicitDeny", "explicitDeny"
APPLY, PLAN, PR, DBT = "rl-data-ci-apply", "rl-data-ci-plan", "rl-data-ci-pr", "rl-data-ci-dbt"

# (role, action, resource, context, expected decision)
CASES = [
    # iam:PassRole beyond the pairs, which pass_cases() derives from the trust policies
    (APPLY, "iam:PassRole", ROLE + "rl-data-fn-validate", {"iam:PassedToService": "ec2.amazonaws.com"}, NO),
    (APPLY, "iam:PassRole", ROLE + "rl-data-fn-validate", {"iam:PassedToService": "lambda.amazonaws.com", "iam:AssociatedResourceArn": FUNCTION + "rl-data-fn-diagnose"}, NO),
    (APPLY, "iam:PassRole", ROLE + "rl-data-sfn-ingest", {"iam:PassedToService": "lambda.amazonaws.com", "iam:AssociatedResourceArn": FUNCTION + "rl-data-fn-validate"}, NO),
    (APPLY, "iam:PassRole", ROLE + "rl-data-tool-metric", {"iam:PassedToService": "lambda.amazonaws.com", "iam:AssociatedResourceArn": FUNCTION + "rl-data-fn-boundary"}, YES),
    (APPLY, "iam:PassRole", f"arn:aws:iam::{A}:role/some-admin", {"iam:PassedToService": "lambda.amazonaws.com"}, DENIED),
    # the apply role: stacks, not data, not IAM
    (APPLY, "lambda:UpdateFunctionCode", FUNCTION + "rl-data-fn-validate", {}, YES),
    (APPLY, "lambda:UpdateFunctionCode", FUNCTION + "rl-data-something-else", {}, NO),
    (APPLY, "lambda:AddPermission", FUNCTION + "rl-data-fn-validate", {}, DENIED),
    (APPLY, "lambda:CreateFunctionUrlConfig", FUNCTION + "rl-data-fn-validate", {}, DENIED),
    (APPLY, "iam:PutRolePolicy", ROLE + APPLY, {}, DENIED),
    (APPLY, "iam:UpdateAssumeRolePolicy", ROLE + APPLY, {}, DENIED),
    (APPLY, "iam:CreateUser", f"arn:aws:iam::{A}:user/new", {}, DENIED),
    (APPLY, "iam:UpdateOpenIDConnectProviderThumbprint", f"arn:aws:iam::{A}:oidc-provider/token.actions.githubusercontent.com", {}, DENIED),
    (APPLY, "iam:GetRole", ROLE + "rl-data-table-care", {}, YES),
    (APPLY, "s3:PutObject", STATE + "brief-11/11-lake/terraform.tfstate", OWN, YES),
    (APPLY, "s3:PutObject", STATE + "brief-11/11-lake/terraform.tfstate", FOREIGN, NO),
    (APPLY, "s3:PutObject", STATE + "brief-11/bootstrap/terraform.tfstate", OWN, DENIED),
    (APPLY, "s3:GetObject", f"arn:aws:s3:::tfstate-{A}-{R}/project50/infra/terraform.tfstate", OWN, NO),
    (APPLY, "s3:GetObject", RAW + "/incoming/source=x/dt=2026-12-01/batch=0123456789abcdef/events.ndjson", OWN, DENIED),
    (APPLY, "s3:DeleteObject", LAKE + "/tables/rl_core/x", OWN, DENIED),
    (APPLY, "s3:DeleteBucket", LAKE, OWN, DENIED),
    (APPLY, "s3:PutBucketPolicy", RAW, OWN, YES),
    (APPLY, "s3:PutBucketPolicy", RAW, FOREIGN, NO),
    (APPLY, "s3:PutBucketTagging", DOCS, OWN, YES),
    (APPLY, "glue:GetPartitionIndexes", GLUE + "table/rl_raw/events", {}, YES),
    (APPLY, "glue:DeleteDatabase", GLUE + "database/rl_core", {}, DENIED),
    (APPLY, "states:ValidateStateMachineDefinition", "*", {"aws:RequestedRegion": R}, YES),
    (APPLY, "states:UpdateStateMachine", MACHINE + "rl-data-table-care", {}, YES),
    (APPLY, "states:UpdateStateMachine", MACHINE + "rl-data-other", {}, NO),
    (APPLY, "bedrock-agentcore:CreateGateway", "*", {"aws:RequestedRegion": R, "aws:RequestTag/Project": "aws-reliability-lab"}, YES),
    (APPLY, "bedrock-agentcore:CreateGateway", "*", {"aws:RequestedRegion": R}, NO),
    # the plan role reads
    (PLAN, "s3:GetObject", STATE + "brief-12/12-ingest/terraform.tfstate", OWN, YES),
    (PLAN, "s3:PutObject", STATE + "brief-12/12-ingest/terraform.tfstate.tflock", OWN, NO),
    (PLAN, "s3:PutObject", STATE + "brief-12/12-ingest/terraform.tfstate", OWN, DENIED),
    (PLAN, "s3:PutObject", STATE + "plans/abc-1-1.tfplan", OWN, YES),
    (PLAN, "s3:GetObject", STATE + "brief-11/bootstrap/terraform.tfstate", OWN, DENIED),
    (PLAN, "s3:GetObject", LAKE + "/tables/rl_core/x", OWN, DENIED),
    (PLAN, "iam:PassRole", ROLE + "rl-data-fn-validate", {"iam:PassedToService": "lambda.amazonaws.com"}, DENIED),
    (PLAN, "lambda:UpdateFunctionCode", FUNCTION + "rl-data-fn-validate", {}, NO),
    (PLAN, "glue:GetPartitionIndexes", GLUE + "table/rl_raw/events", {}, YES),
    (PLAN, "states:ValidateStateMachineDefinition", "*", {"aws:RequestedRegion": R}, YES),
    # a pull request writes its own databases and prefix
    (PR, "athena:StartQueryExecution", WORKGROUP + "rl-data-ci", {}, YES),
    (PR, "athena:StartQueryExecution", WORKGROUP + "rl-data-etl", {}, NO),
    (PR, "glue:CreateTable", GLUE + "table/rl_pr_12/fct", {}, YES),
    (PR, "glue:CreateTable", GLUE + "table/rl_core/fct", {}, DENIED),
    (PR, "glue:GetTable", GLUE + "table/rl_core/fct", {}, YES),
    (PR, "s3:PutObject", LAKE + "/pr/12/raw/x", OWN, YES),
    (PR, "s3:PutObject", LAKE + "/pr/12/raw/x", FOREIGN, NO),
    (PR, "s3:PutObject", LAKE + "/tables/rl_core/x", OWN, DENIED),
    (PR, "s3:DeleteObject", RAW + "/incoming/x", OWN, DENIED),
    (PR, "s3:GetObject", LAKE + "/ops/manifests/main/manifest.json", OWN, YES),
    (PR, "s3:GetObject", STATE + "brief-11/11-lake/terraform.tfstate", OWN, NO),
    # dbt on main
    (DBT, "athena:StartQueryExecution", WORKGROUP + "rl-data-etl", {}, YES),
    (DBT, "glue:DeleteTable", GLUE + "table/rl_core/fct__dbt_tmp", {}, YES),
    (DBT, "glue:DeleteTable", GLUE + "table/rl_serve/anything", {}, YES),
    (DBT, "glue:DeleteTable", GLUE + "table/rl_ops/ops_releases__dbt_tmp", {}, YES),
    (DBT, "glue:DeleteTable", GLUE + "table/rl_ops/ops_releases", {}, DENIED),
    (DBT, "glue:DeleteTable", GLUE + "table/rl_ops/ops_batches", {}, DENIED),
    (DBT, "s3:DeleteObject", LAKE + "/tables/rl_ops/ops_releases__dbt_tmp/u/x", OWN, YES),
    (DBT, "s3:DeleteObject", LAKE + "/tables/rl_ops/ops_batches/u/x", OWN, NO),
    (DBT, "s3:PutObject", LAKE + "/ops/manifests/main/manifest.json", OWN, YES),
    (DBT, "s3:PutObject", RAW + "/incoming/x", OWN, DENIED),
    (DBT, "states:StartExecution", MACHINE + "rl-data-unpublish", {}, YES),
    (DBT, "states:StartExecution", MACHINE + "rl-data-ingest", {}, NO),
    # table care stays in rl_core
    ("rl-data-table-care", "glue:UpdateTable", GLUE + "table/rl_core/fct", {}, YES),
    ("rl-data-table-care", "glue:UpdateTable", GLUE + "table/rl_stg/stg_events", {}, NO),
    ("rl-data-table-care", "s3:DeleteObject", LAKE + "/tables/rl_core/fct/u/x", OWN, YES),
    ("rl-data-table-care", "s3:DeleteObject", LAKE + "/tables/rl_stg/stg_events/u/x", OWN, NO),
    ("rl-data-table-care", "s3:PutObject", RESULTS + "/etl/x", OWN, YES),
    ("rl-data-events-care", "states:StartExecution", MACHINE + "rl-data-table-care", {}, YES),
    ("rl-data-events-care", "states:StartExecution", MACHINE + "rl-data-unpublish", {}, NO),
    # the part of Brief 15 is in the role of Brief 14
    ("rl-data-gateway", "lambda:InvokeFunction", FUNCTION + "rl-data-tool-metric", {}, YES),
    ("rl-data-gateway", "lambda:InvokeFunction", FUNCTION + "rl-data-tool-evidence", {}, YES),
    ("rl-data-gateway", "lambda:InvokeFunction", FUNCTION + "rl-data-fn-validate", {}, NO),
]

# Accepted by design: (role, policy, issue code). A pull request has no branch to pin; the workflow name is pinned.
ACCEPTED = {(role, "trust", "SPECIFIC_GITHUB_REPO_AND_BRANCH_RECOMMENDED") for role in (PLAN, PR)}


def pass_cases(roles: dict) -> list[tuple]:
    """Every pair of the trust policies is allowed; every role that no service assumes is refused for every service."""
    pairs = [(name, service) for name, role in roles.items() for service in rules.trusted_services(role)]
    cases = []
    for name, service in pairs:
        context = {"iam:PassedToService": service}
        if service == "lambda.amazonaws.com":
            context["iam:AssociatedResourceArn"] = FUNCTION + name
        cases.append((APPLY, "iam:PassRole", ROLE + name, context, YES))
    for name in sorted(set(roles) - {name for name, _ in pairs}):
        for service in sorted({service for _, service in pairs}):
            cases.append((APPLY, "iam:PassRole", ROLE + name, {"iam:PassedToService": service}, DENIED))
    return cases


def role_policies(role: dict, managed: dict) -> list[dict]:
    return [*role["inline_policies"].values(), *(managed[name]["policy"] for name in role["managed_policies"])]


def context_entries(context: dict[str, str]) -> list[dict]:
    return [{"ContextKeyName": k, "ContextKeyValues": [v], "ContextKeyType": "string"} for k, v in context.items()]


def validate(analyzer, roles: dict, managed: dict) -> int:
    checks = [(name, "trust", role["trust_policy"], {"policyType": "RESOURCE_POLICY", "validatePolicyResourceType": "AWS::IAM::AssumeRolePolicyDocument"})
              for name, role in roles.items()]
    checks += [(name, "permissions", policy, {"policyType": "IDENTITY_POLICY"}) for name, policy in rules.policies(roles, managed)]
    bad = 0
    for name, label, policy, kind in checks:
        pages = analyzer.get_paginator("validate_policy").paginate(policyDocument=json.dumps(policy), **kind)
        findings = [finding for page in pages for finding in page["findings"]]
        print(f"validate  {name:30} {label:12} findings={len(findings)}")
        for finding in findings:
            accepted = (name, label, finding["issueCode"]) in ACCEPTED
            print(f"          {finding['findingType']} {finding['issueCode']}{' (accepted)' if accepted else ''}: {finding['findingDetails'][:200]}")
            bad += finding["findingType"] in ("ERROR", "SECURITY_WARNING", "WARNING") and not accepted
    return bad


def simulate(iam, roles: dict, managed: dict) -> int:
    cases = CASES + pass_cases(roles)
    bad = 0
    for role, action, resource, context, expected in cases:
        answer = iam.simulate_custom_policy(
            PolicyInputList=[json.dumps(policy) for policy in role_policies(roles[role], managed)],
            ActionNames=[action], ResourceArns=[resource], ContextEntries=context_entries(context),
        )
        got = answer["EvaluationResults"][0]["EvalDecision"]
        bad += got != expected
        print(f"simulate  {'PASS' if got == expected else 'FAIL'}  {role:20} {action:42} {got:13} {resource.split(':', 5)[-1]}")
    print(f"simulate  {len(cases) - bad} of {len(cases)} as expected")
    return bad


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter, allow_abbrev=False)
    parser.add_argument("--profile", required=True, help="the read-only profile; there is no default")
    args = parser.parse_args(argv)
    import boto3
    from botocore.exceptions import BotoCoreError, ClientError

    roles, managed = rules.load()
    try:
        session = boto3.Session(profile_name=args.profile, region_name=R)
        bad = validate(session.client("accessanalyzer"), roles, managed) + simulate(session.client("iam"), roles, managed)
    except (BotoCoreError, ClientError) as error:
        print(f"Stopped: {Masker(None).text(str(error))}", file=sys.stderr)
        return 2
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
