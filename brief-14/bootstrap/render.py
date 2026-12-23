"""Render the role policies of Brief 14 for the golden files (bootstrap/policies/README.md).

    python -m bootstrap.render --check    exit 1 if a golden file differs
    python -m bootstrap.render --write    rewrite the golden files
    python -m bootstrap.render --sizes    the size of every policy, as IAM counts it

Two kinds of templates, both handed to the shared bootstrap of Brief 11 (its PLAN.md 10.4):
  <role>.json.tftpl            the policy of a role of this brief; roles.yaml says who may assume it
  <role>.brief-14.json.tftpl   a fragment: statements this brief adds to a role of Brief 11, which merges
                               them into that role's one inline policy

A template holds JSON and the placeholders of TEST_VALUES. The only other template syntax is `$${*}`,
which Terraform's templatefile renders as `${*}`, IAM's literal asterisk (AgentCore checks TagResource
on `gateway/*` before a new gateway has an ID). So a plain substitution gives what templatefile gives.

The golden file of a role has the shape of Brief 6: the inline policy, the trust policy, the path and the
session length. The golden file of a fragment names its role and holds its statements.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
TEMPLATES = HERE / "policies"
GOLDEN = HERE / "tests" / "golden"
ROLES_FILE = HERE / "roles.yaml"
SUFFIX = ".json.tftpl"
FRAGMENT = ".brief-14"
PLACEHOLDER = re.compile(r"(?<!\$)\$\{([a-z_]+)\}")
LITERAL_ASTERISK = "$${*}"
MANAGED_POLICY_LIMIT = 6_144  # characters of one managed policy, which each fragment becomes; IAM does not count white space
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
TEST_IDENTITIES = {"owner_read_only": ("OwnerReadOnlyIdentities", ["arn:aws:iam::111122223333:user/reader"])}
SERVICE_SIDS = {"lambda.amazonaws.com": "LambdaService", "bedrock-agentcore.amazonaws.com": "AgentCoreGateway"}


def names() -> list[str]:
    return sorted(path.name[: -len(SUFFIX)] for path in TEMPLATES.glob(f"*{SUFFIX}"))


def roles() -> list[str]:
    return [name for name in names() if not name.endswith(FRAGMENT)]


def fragments() -> list[str]:
    return [name for name in names() if name.endswith(FRAGMENT)]


def substitute(text: str, label: str, values: dict[str, str] = TEST_VALUES) -> str:
    rest = text.replace(LITERAL_ASTERISK, "")
    if "%{" in rest or "$${" in rest:
        raise ValueError(f"{label}: template directives are not allowed, and the only escape is {LITERAL_ASTERISK}")
    unknown = set(PLACEHOLDER.findall(rest)) - set(values)
    if unknown:
        raise ValueError(f"{label}: unknown placeholders {sorted(unknown)}")
    if "${" in PLACEHOLDER.sub("", rest):
        raise ValueError(f"{label}: an interpolation is left after rendering")
    return PLACEHOLDER.sub(lambda match: values[match.group(1)], text).replace(LITERAL_ASTERISK, "${*}")


def render(name: str, values: dict[str, str] = TEST_VALUES) -> dict:
    return json.loads(substitute((TEMPLATES / f"{name}{SUFFIX}").read_text(encoding="utf-8"), name, values))


def size(name: str) -> int:
    """Characters of the rendered policy without white space, what IAM counts against MANAGED_POLICY_LIMIT."""
    return len(re.sub(r"\s", "", json.dumps(render(name))))


def role_entries() -> dict:
    import yaml

    raw = yaml.safe_load(ROLES_FILE.read_text(encoding="utf-8"))
    if set(raw["roles"]) != set(roles()):
        raise ValueError(f"roles.yaml and policies/ do not name the same roles: {sorted(set(raw['roles']) ^ set(roles()))}")
    return raw


def trust_policy(role: str, trust: dict) -> dict:
    """The trust policy as Brief 6 writes it (project46, bootstrap/roles.tf)."""
    if set(trust) == {"identities"}:
        sid, arns = TEST_IDENTITIES[trust["identities"]]
        statement = {"Sid": sid, "Principal": {"AWS": arns}}
    elif "service" in trust and set(trust) <= {"service", "source_arn"}:
        statement = {"Sid": SERVICE_SIDS[trust["service"]], "Principal": {"Service": trust["service"]}}
        if "source_arn" in trust:
            statement["Condition"] = {
                "StringEquals": {"aws:SourceAccount": TEST_VALUES["account_id"]},
                "ArnLike": {"aws:SourceArn": substitute(trust["source_arn"], f"{role} trust")},
            }
    else:
        raise ValueError(f"{role}: trust is `identities`, or `service` with an optional `source_arn`")
    return {"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Action": "sts:AssumeRole", **statement}]}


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
    problems = [
        name for name in names()
        if not (GOLDEN / f"{name}.json").is_file() or (GOLDEN / f"{name}.json").read_text(encoding="utf-8").replace("\r\n", "\n") != golden_text(name)
    ]
    extra = sorted(path.stem for path in GOLDEN.glob("*.json") if path.stem not in names())
    return problems + extra


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--write", action="store_true")
    mode.add_argument("--sizes", action="store_true")
    args = parser.parse_args(argv)
    if args.sizes:
        for name in names():
            print(f"{size(name):>6} {name}")
        return 0
    if args.write:
        GOLDEN.mkdir(parents=True, exist_ok=True)
        for name in names():
            (GOLDEN / f"{name}.json").write_text(golden_text(name), encoding="utf-8", newline="\n")
            print(f"wrote {name}.json")
        return 0
    problems = differences()
    for name in problems:
        print(f"differs: {name}")
    print(f"{len(roles())} roles, {len(fragments())} fragments, {len(problems)} differences")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
