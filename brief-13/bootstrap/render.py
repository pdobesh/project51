"""Render the role policies of Brief 13 for the golden files (bootstrap/policies/README.md).

    python -m bootstrap.render --check    exit 1 if a golden file differs
    python -m bootstrap.render --write    rewrite the golden files
    python -m bootstrap.render --sizes    the size of every policy, as IAM counts it

The shared bootstrap of Brief 11 creates the roles from the same templates (its PLAN.md 10.4):
  <role>.json.tftpl            the policy of a role of this brief; roles.yaml says who may assume it
  <role>.brief-13.json.tftpl   a fragment: statements this brief adds to a role of Brief 11

A template holds JSON and the placeholders of TEST_VALUES, no other template syntax, so a plain
substitution gives what Terraform's templatefile gives. The golden files have the shape of Brief 14's.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
TEMPLATES = HERE / "policies"
GOLDEN = HERE / "tests" / "golden"
SUFFIX = ".json.tftpl"
FRAGMENT = ".brief-13"
PLACEHOLDER = re.compile(r"\$\{([a-z_]+)\}")
# The placeholders Brief 11 fills in, with the values of the golden files. It added the two kb_ ones for
# this brief (brief-11/PLAN.md 10.5).
TEST_VALUES = {
    "partition": "aws",
    "region": "eu-north-1",
    "account_id": "111122223333",
    "raw_bucket": "rl-data-raw-111122223333-eu-north-1",
    "lake_bucket": "rl-data-lake-111122223333-eu-north-1",
    "results_bucket": "rl-data-athena-results-111122223333-eu-north-1",
    "state_bucket": "tfstate-111122223333-eu-north-1",
    "kb_vector_bucket": "rl-data-kb-111122223333-eu-north-1",
    "kb_docs_bucket": "rl-data-kb-docs-111122223333-eu-north-1",
}
ISSUER = "token.actions.githubusercontent.com"
REPOSITORY = "pdobesh/project51"
SUBJECT = "repo:pdobesh@354404008/project51@1508367298"  # with numeric IDs, so a re-created name is not trusted


def names() -> list[str]:
    return sorted(path.name[: -len(SUFFIX)] for path in TEMPLATES.glob(f"*{SUFFIX}"))


def roles() -> list[str]:
    return [name for name in names() if not name.endswith(FRAGMENT)]


def fragments() -> list[str]:
    return [name for name in names() if name.endswith(FRAGMENT)]


def substitute(text: str, label: str) -> str:
    if unknown := set(PLACEHOLDER.findall(text)) - TEST_VALUES.keys():
        raise ValueError(f"{label}: unknown placeholders {sorted(unknown)}")
    if re.search(r"[$%]\{", PLACEHOLDER.sub("", text)) or "$${" in text:
        raise ValueError(f"{label}: only plain placeholders are allowed")
    return PLACEHOLDER.sub(lambda match: TEST_VALUES[match[1]], text)


def render(name: str) -> dict:
    return json.loads(substitute((TEMPLATES / f"{name}{SUFFIX}").read_text(encoding="utf-8"), name))


def size(name: str) -> int:
    """Characters without white space, which is what IAM counts."""
    return len(re.sub(r"\s", "", json.dumps(render(name))))


def role_entries() -> dict:
    entries = yaml.safe_load((HERE / "roles.yaml").read_text(encoding="utf-8"))
    if set(entries["roles"]) != set(roles()):
        raise ValueError("roles.yaml and policies/ do not name the same roles")
    return entries


def trust_policy(role: str, trust: dict) -> dict:
    if trust.keys() == {"service"}:
        statement = {
            "Sid": "LambdaService",
            "Principal": {"Service": trust["service"]},
            "Action": "sts:AssumeRole",
        }
    elif trust.keys() == {"github"} and trust["github"].keys() == {"environment", "workflow_file", "ref"}:
        github = trust["github"]
        provider = f"arn:{TEST_VALUES['partition']}:iam::{TEST_VALUES['account_id']}:oidc-provider/{ISSUER}"
        workflow = f"{REPOSITORY}/.github/workflows/{github['workflow_file']}@{github['ref']}"
        statement = {
            "Sid": "GitHubEnvironment",
            "Principal": {"Federated": provider},
            "Action": "sts:AssumeRoleWithWebIdentity",
            "Condition": {
                "StringEquals": {
                    f"{ISSUER}:aud": "sts.amazonaws.com",
                    f"{ISSUER}:sub": f"{SUBJECT}:environment:{github['environment']}",
                    f"{ISSUER}:job_workflow_ref": workflow,
                    f"{ISSUER}:ref": github["ref"],
                }
            },
        }
    else:
        raise ValueError(f"{role}: trust is `service`, or `github` with environment, workflow_file and ref")
    return {"Version": "2012-10-17", "Statement": [{"Effect": "Allow", **statement}]}


def golden(name: str) -> dict:
    if name.endswith(FRAGMENT):
        return {"merged_into": name[: -len(FRAGMENT)], "statements": render(name)["Statement"]}
    entries = role_entries()
    return {
        "exclusive_inline": [name],
        "inline_policies": {name: render(name)},
        "managed_policy_arns": [],
        "max_session_duration": entries["max_session_duration"],
        "path": entries["path"],
        "trust_policy": trust_policy(name, entries["roles"][name]["trust"]),
    }


def golden_text(name: str) -> str:
    return json.dumps(golden(name), indent=2, sort_keys=True) + "\n"


def differences() -> list[str]:
    def current(name: str) -> str | None:
        path = GOLDEN / f"{name}.json"
        return path.read_text(encoding="utf-8") if path.is_file() else None

    stale = [name for name in names() if current(name) != golden_text(name)]
    return stale + sorted(path.stem for path in GOLDEN.glob("*.json") if path.stem not in names())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m bootstrap.render", description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    for option in ("--check", "--write", "--sizes"):
        mode.add_argument(option, action="store_true")
    args = parser.parse_args(argv)
    if args.sizes:
        for name in names():
            print(f"{size(name):>6} {name}")
        return 0
    if args.write:
        GOLDEN.mkdir(parents=True, exist_ok=True)
        for name in names():
            (GOLDEN / f"{name}.json").write_text(golden_text(name), encoding="utf-8", newline="\n")
    problems = differences()
    for name in problems:
        print(f"differs: {name}")
    print(f"{len(roles())} roles, {len(fragments())} fragments, {len(problems)} differences")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
