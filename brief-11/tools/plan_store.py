"""Keep the saved Terraform plan between the plan job and the apply job of terraform.yml.

    python -m tools.plan_store put    --stack 11-lake --plan <file>                             plan job, main only
    python -m tools.plan_store get    --stack 11-lake --key <key> --sha256 <hash> --out <file>  apply job
    python -m tools.plan_store delete --stack 11-lake --key <key>                               after the apply

A plan file holds every value in clear text, and anybody can download an artifact of a public repository. So it goes
to project51/plans/ in the state bucket: the plan role may only write there, the apply role only read and delete.

The key and the SHA-256 travel as job outputs, not through S3. A pull request can also use the plan role and write
to the prefix, so `get` compares the bytes with that SHA-256 and deletes a file that differs.

MASK_ACCOUNT_ID comes from tools/oidc_env.sh. Standard library and the AWS CLI only.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import subprocess
import sys
from pathlib import Path

from tools.probe_safety import Masker

PREFIX = "project51/plans"
STACK = re.compile(r"[0-9]{2}-[a-z]+")
SHA256 = re.compile(r"[0-9a-f]{64}")


class PlanError(Exception):
    """The plan cannot be stored or must not be applied."""


def account(env) -> str:
    value = env.get("MASK_ACCOUNT_ID", "")
    if not re.fullmatch(r"[0-9]{12}", value):
        raise PlanError("MASK_ACCOUNT_ID is missing: run tools/oidc_env.sh first")
    return value


def s3api(operation: str, env, *arguments: str) -> None:
    done = subprocess.run(
        ["aws", "s3api", operation, "--bucket", f"tfstate-{account(env)}-eu-north-1", *arguments],
        capture_output=True, text=True, check=False,
    )
    if done.returncode:
        raise PlanError(f"{operation} failed: {' '.join(done.stderr.split()[:80])}")


def checked_key(stack: str, key: str) -> str:
    """The SHA-256 in the key. The key of another stack or another place is refused."""
    match = re.fullmatch(rf"{PREFIX}/{re.escape(stack)}/([0-9a-f]{{64}})-[0-9]+-[0-9]+\.tfplan", key)
    if not match:
        raise PlanError(f"the key is not a plan of {stack}")
    return match.group(1)


def put(args, env) -> None:
    data = Path(args.plan).read_bytes()
    if not data:
        raise PlanError("the plan file is empty")
    run, attempt = env.get("GITHUB_RUN_ID", ""), env.get("GITHUB_RUN_ATTEMPT", "")
    if not (run.isdigit() and attempt.isdigit()):
        raise PlanError("GITHUB_RUN_ID or GITHUB_RUN_ATTEMPT is missing: run this in a workflow")
    sha256 = hashlib.sha256(data).hexdigest()
    key = f"{PREFIX}/{args.stack}/{sha256}-{run}-{attempt}.tfplan"
    s3api("put-object", env, "--key", key, "--body", str(args.plan))
    with open(env["GITHUB_OUTPUT"], "a", encoding="utf-8") as file:
        file.write(f"plan_key={key}\nplan_sha256={sha256}\n")
    print(f"stored the plan of {args.stack}, SHA-256 {sha256}")


def get(args, env) -> None:
    if not SHA256.fullmatch(args.sha256):
        raise PlanError("--sha256 is not a SHA-256")
    if checked_key(args.stack, args.key) != args.sha256:
        raise PlanError("the key and the SHA-256 belong to different plans")
    out = Path(args.out)
    out.unlink(missing_ok=True)
    s3api("get-object", env, "--key", args.key, str(out))
    found = hashlib.sha256(out.read_bytes()).hexdigest()
    if found != args.sha256:
        out.unlink()
        raise PlanError(f"the file in S3 is not the plan of the plan job (its SHA-256 is {found}); nothing is applied")
    print(f"the plan of {args.stack} has the expected SHA-256 {found}")


def delete(args, env) -> None:
    checked_key(args.stack, args.key)
    s3api("delete-object", env, "--key", args.key)
    print(f"deleted the stored plan of {args.stack}")


def main(argv: list[str] | None = None, env=None) -> int:
    env = os.environ if env is None else env
    parser = argparse.ArgumentParser(allow_abbrev=False, description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    for name, function, options in (
        ("put", put, ("--plan",)),
        ("get", get, ("--key", "--sha256", "--out")),
        ("delete", delete, ("--key",)),
    ):
        command = commands.add_parser(name, allow_abbrev=False)
        command.set_defaults(function=function)
        for option in ("--stack", *options):
            command.add_argument(option, required=True)
    args = parser.parse_args(argv)
    try:
        if not STACK.fullmatch(args.stack):
            raise PlanError("--stack looks like 11-lake")
        args.function(args, env)
    except (PlanError, OSError) as error:
        print(f"plan_store: {Masker(env.get('MASK_ACCOUNT_ID')).text(str(error))}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
