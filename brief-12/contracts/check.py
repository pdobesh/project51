"""Check the data contracts of the tables Brief 12 publishes, contracts/odcs/*.odcs.yaml (PLAN.md, SHOULD items).

    python -m contracts.check                    lint every contract
    python -m contracts.check --base <commit>    also compare each contract with its version at that commit

Run in brief-12/ with datacontract-cli installed (ci/contracts.sh does both). The variable BASE does the same as
--base. Reads Git, changes nothing, needs no AWS access and no network. The form is the one of
brief-14/contracts/check.py; the comparison in contracts/compare.py is new here.

A contract passes the lint when datacontract-cli finds nothing, not even a warning: a warning is a quality rule that
could never run, and the tool exits with 0 then.

With a base the check fails when
  - `datacontract breaking` or contracts/compare.py calls a change breaking and the major version is not higher than at
    the base;
  - a contract of the base is gone. No version helps, and a renamed file is a removed one.
A contract that the base does not have is only linted. Without a base all of them are, and the output says so.

Exit code: 0 all contracts pass, 1 a contract does not, 2 the check could not run (unknown commit, a crash of a tool).
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

import yaml

from contracts.compare import allowed, breaking_changes, major

ROOT = Path(__file__).resolve().parents[1]
FOLDER = "contracts/odcs"
SUFFIX = ".odcs.yaml"

Runner = Callable[[list[str]], subprocess.CompletedProcess]


class CheckError(Exception):
    """The check could not run. It says nothing about the contracts, and it is never a pass."""


def run(command: list[str]) -> subprocess.CompletedProcess:
    """Run git or datacontract-cli in brief-12/. The tests put a fake in this place."""
    if command[0] == "datacontract":
        # The one of this environment, not another one that happens to be on PATH.
        tool = shutil.which("datacontract", path=str(Path(sys.executable).parent))
        if tool is None:
            raise CheckError("datacontract-cli is not installed for this Python; ci/contracts.sh installs it")
        command = [tool, *command[1:]]
    return subprocess.run(command, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", check=False)


def git(runner: Runner, *args: str) -> str:
    done = runner(["git", *args])
    if done.returncode != 0:
        raise CheckError(f"git {args[0]} failed: {done.stderr.strip() or 'no message'}")
    return done.stdout


def at_base(runner: Runner, base: str) -> dict[str, str]:
    """File name -> text of every contract at the base commit."""
    try:
        commit = git(runner, "rev-parse", "--verify", "--end-of-options", f"{base}^{{commit}}").strip()
    except CheckError as exc:
        raise CheckError(f"the base {base!r} is not a commit of this clone; a shallow clone does not have it. {exc}") from None
    # Both paths are relative to the working directory, brief-12/.
    paths = [path for path in git(runner, "ls-tree", "-z", "--name-only", commit, f"{FOLDER}/").split("\0") if path.endswith(SUFFIX)]
    return {path.rsplit("/", 1)[-1]: git(runner, "show", f"{commit}:./{path}") for path in paths}


def lint(runner: Runner, path: Path, scratch: Path) -> list[str]:
    """What datacontract-cli finds wrong with one contract."""
    report = scratch / "lint.json"
    report.unlink(missing_ok=True)
    done = runner(["datacontract", "lint", "--all-errors", "--no-inline-references",
                   "--output-format", "json", "--output", str(report), str(path)])
    try:
        result = json.loads(report.read_text(encoding="utf-8"))
        findings = [f"{check['name']}: {check['reason']}" for check in result["checks"] if check["result"] != "passed"]
        passed = result["result"] == "passed" and bool(result["checks"])
    except (OSError, ValueError, KeyError, TypeError):
        raise CheckError(f"datacontract lint gave no result for {path.name} (exit {done.returncode}): {_tail(done)}") from None
    if passed and not findings and done.returncode == 0:
        return []
    return findings or [f"datacontract lint: {result['result']}, exit {done.returncode}"]


def cli_breaking(runner: Runner, old: Path, new: Path) -> list[str]:
    """The breaking changes from old to new, as datacontract-cli sees them."""
    done = runner(["datacontract", "breaking", "--no-inline-references", "--output-format", "json", str(old), str(new)])
    # The tool exits with 1 for a breaking change and also when it crashes, so the exit code alone is not an answer.
    try:
        result = json.loads(done.stdout)
        messages = [entry["message"] for entry in result["entries"] if entry["level"] == "error"]
        consistent = (done.returncode, result["is_breaking"]) in ((0, False), (1, True)) and result["is_breaking"] == bool(messages)
    except (ValueError, KeyError, TypeError):
        consistent = False
    if not consistent:
        raise CheckError(f"datacontract breaking gave no result for {new.name} (exit {done.returncode}): {_tail(done)}")
    return messages


def _tail(done: subprocess.CompletedProcess) -> str:
    return " ".join((done.stderr or done.stdout or "no output").split())[-500:]


def _parse(text: str, name: str) -> dict:
    try:
        contract = yaml.safe_load(text)
    except yaml.YAMLError:
        contract = None
    if not isinstance(contract, dict):
        raise CheckError(f"{name} is not a YAML object")
    return contract


def check(folder: Path, base: str | None, runner: Runner = run) -> bool:
    """Check every contract of the folder and print one block per contract. True when all pass."""
    contracts = {path.name: path for path in sorted(folder.glob(f"*{SUFFIX}"))}
    if base:
        before = at_base(runner, base)
        print(f"base: {base}, {len(before)} contracts there")
    else:
        before = {}
        print("no base commit: the contracts are only linted, breaking changes are not looked for")
    if not contracts and not before:
        raise CheckError(f"there is no contract in {FOLDER}/")

    ok = True
    with tempfile.TemporaryDirectory() as temp:
        for name in sorted(contracts.keys() | before.keys()):
            if name not in contracts:
                passed, lines = False, ["removed since the base; a contract that readers rely on cannot be removed"]
            else:
                passed, lines = _check_one(contracts[name], before.get(name), bool(base), Path(temp), runner)
            ok = ok and passed
            print(f"{'ok  ' if passed else 'FAIL'} {name}")
            for line in lines:
                print(f"     {line}")
    return ok


def _check_one(path: Path, old_text: str | None, has_base: bool, scratch: Path, runner: Runner) -> tuple[bool, list[str]]:
    findings = lint(runner, path, scratch)
    new = _parse(path.read_text(encoding="utf-8"), path.name)
    if major(new) is None:
        findings.append("version is not MAJOR.MINOR.PATCH")
    if findings:
        return False, [f"lint: {finding}" for finding in findings]
    if not has_base:
        return True, ["lint passed"]
    if old_text is None:
        return True, ["lint passed; new since the base, nothing to compare with"]

    old_path = scratch / f"base-{path.name}"
    old_path.write_text(old_text, encoding="utf-8", newline="\n")
    old = _parse(old_text, f"{path.name} at the base")
    changes = [*breaking_changes(old, new), *(f"datacontract-cli: {message}" for message in cli_breaking(runner, old_path, path))]
    if not changes:
        return True, ["lint passed; no breaking change"]
    if allowed(old, new, changes):
        return True, [f"lint passed; breaking, allowed by the new major version {major(new)}:", *changes]
    return False, [f"breaking, and the major version {major(new)} is not a new one:", *changes]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", default=os.environ.get("BASE"), help="commit to compare with (default: the variable BASE)")
    args = parser.parse_args(argv)
    try:
        ok = check(ROOT / FOLDER, (args.base or "").strip() or None)
    except CheckError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
