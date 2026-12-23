"""Render the role policies of Brief 15 for the golden files (bootstrap/policies/README.md).

    python -m bootstrap.render --check    exit 1 if a golden file differs
    python -m bootstrap.render --write    rewrite the golden files

Two kinds of templates, both handed to the shared bootstrap of Brief 11 (its PLAN.md 10.4):
  <role>.json.tftpl            the policy of a role of this brief; roles.yaml says who may assume it
  <role>.brief-15.json.tftpl   a fragment: statements this brief adds to a role that exists already

A template holds JSON and the placeholders of TEST_VALUES, and no other template syntax, so a plain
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
ROLES_FILE = HERE / "roles.yaml"
SUFFIX = ".json.tftpl"
FRAGMENT = ".brief-15"
PLACEHOLDER = re.compile(r"\$\{([a-z_]+)\}")
# The placeholders Brief 11 fills in, with the values of the golden files. A new one has to be asked for.
TEST_VALUES = {
    "partition": "aws",
    "region": "eu-north-1",
    "account_id": "111122223333",
    "raw_bucket": "rl-data-raw-111122223333-eu-north-1",
    "lake_bucket": "rl-data-lake-111122223333-eu-north-1",
    "results_bucket": "rl-data-athena-results-111122223333-eu-north-1",
    "state_bucket": "tfstate-111122223333-eu-north-1",
}
SERVICE_SIDS = {"lambda.amazonaws.com": "LambdaService", "states.amazonaws.com": "StatesService"}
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
    if "%{" in text or "$${" in text:
        raise ValueError(f"{label}: template directives and escapes are not allowed")
    unknown = set(PLACEHOLDER.findall(text)) - set(TEST_VALUES)
    if unknown:
        raise ValueError(f"{label}: unknown placeholders {sorted(unknown)}")
    rendered = PLACEHOLDER.sub(lambda match: TEST_VALUES[match.group(1)], text)
    if "${" in rendered:
        raise ValueError(f"{label}: an interpolation is left after rendering")
    return rendered


def render(name: str) -> dict:
    return json.loads(substitute((TEMPLATES / f"{name}{SUFFIX}").read_text(encoding="utf-8"), name))


def role_entries() -> dict:
    entries = yaml.safe_load(ROLES_FILE.read_text(encoding="utf-8"))
    if set(entries["roles"]) != set(roles()):
        raise ValueError(f"roles.yaml and policies/ do not name the same roles: {sorted(set(entries['roles']) ^ set(roles()))}")
    return entries


def trust_policy(trust: dict) -> dict:
    if trust.keys() == {"github"} and trust["github"].keys() == {"environment", "workflow_file", "ref"}:
        github = trust["github"]
        statement = {
            "Sid": "GitHubEnvironment", "Principal": {"Federated": f"arn:aws:iam::{TEST_VALUES['account_id']}:oidc-provider/{ISSUER}"},
            "Action": "sts:AssumeRoleWithWebIdentity",
            "Condition": {"StringEquals": {
                f"{ISSUER}:aud": "sts.amazonaws.com",
                f"{ISSUER}:sub": f"{SUBJECT}:environment:{github['environment']}",
                f"{ISSUER}:job_workflow_ref": f"{REPOSITORY}/.github/workflows/{github['workflow_file']}@{github['ref']}",
                f"{ISSUER}:ref": github["ref"],
            }}}
    elif trust.keys() in ({"service"}, {"service", "source_arn"}):
        statement = {"Sid": SERVICE_SIDS[trust["service"]], "Principal": {"Service": trust["service"]}, "Action": "sts:AssumeRole"}
        if "source_arn" in trust:
            source = substitute(trust["source_arn"], "source_arn")
            statement["Condition"] = {"StringEquals": {"aws:SourceAccount": TEST_VALUES["account_id"], "aws:SourceArn": source}}
    else:
        raise ValueError("trust is `service`, with or without source_arn, or `github` with environment, workflow_file and ref")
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
        "trust_policy": trust_policy(entries["roles"][name]["trust"]),
    }


def golden_text(name: str) -> str:
    return json.dumps(golden(name), indent=2, sort_keys=True) + "\n"


def differences() -> list[str]:
    """Names whose golden file is missing, differs, or has no template."""
    paths = {name: GOLDEN / f"{name}.json" for name in names()}
    wrong = [name for name, path in paths.items() if not path.is_file() or path.read_text(encoding="utf-8") != golden_text(name)]
    return wrong + sorted(path.stem for path in GOLDEN.glob("*.json") if path.stem not in paths)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="exit 1 if a golden file differs")
    mode.add_argument("--write", action="store_true", help="rewrite the golden files")
    args = parser.parse_args(argv)
    if args.write:
        GOLDEN.mkdir(parents=True, exist_ok=True)
        for name in names():
            (GOLDEN / f"{name}.json").write_text(golden_text(name), encoding="utf-8", newline="\n")
            print(f"wrote {name}.json")
        return 0
    wrong = differences()
    for name in wrong:
        print(f"differs: {name}")
    print(f"{len(roles())} roles, {len(fragments())} fragments, {len(wrong)} differences")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
