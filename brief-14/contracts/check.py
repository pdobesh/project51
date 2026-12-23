"""Check the data contracts of the serving tables, contracts/serve/*.odcs.yaml (Brief 14, PLAN.md A3).

    python -m contracts.check                    lint every contract
    python -m contracts.check --base <commit>    also compare each contract with its version at that commit

Run in brief-14/ with the packages of requirements-contracts.txt installed (ci/contracts.sh does both). The variable
BASE does the same as --base. Reads Git, changes nothing, needs no AWS access and no network: datacontract-cli
brings the schema of the standard along, and --no-inline-references keeps it from following links.

A contract passes the lint when datacontract-cli finds nothing, not even a warning. A warning is a quality rule that
could never run, for example a misspelled argument, and the tool itself exits with 0 then.

With a base the check fails when
  - `datacontract breaking` calls a change breaking and the major version is not higher than at the base;
  - a contract of the base is gone. No version helps: the file with the higher version is what is missing. A renamed
    file is a removed one.
A contract that the base does not have is only linted. Without a base all of them are, and the output says so.

What datacontract-cli 1.3.1 calls breaking, from the view of a consumer: a removed table or column, another type or
physical name, a column that is no longer required, one more value in a closed list. A list whose rule has the severity
`warning` is open, so one more value there is not breaking. What the tool lets pass, so a reviewer has to see it: another
meaning or unit in a description, and a longer lag (slaProperties, latency).

Exit code: 0 all contracts pass, 1 a contract does not, 2 the check could not run (unknown commit, a crash of a tool).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[1]
FOLDER = "contracts/serve"
SUFFIX = ".odcs.yaml"
VERSION = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")

Runner = Callable[[list[str]], subprocess.CompletedProcess]


class CheckError(Exception):
    """The check could not run. It says nothing about the contracts, and it is never a pass."""


def run(command: list[str]) -> subprocess.CompletedProcess:
    """Run git or datacontract-cli in brief-14/. The tests put a fake in this place."""
    if command[0] == "datacontract":
        # The one of this environment, not another one that happens to be on PATH.
        tool = shutil.which("datacontract", path=str(Path(sys.executable).parent))
        if tool is None:
            raise CheckError("datacontract-cli is not installed for this Python; see requirements-contracts.txt")
        command = [tool, *command[1:]]
    return subprocess.run(command, cwd=REPO, capture_output=True, text=True, encoding="utf-8", check=False)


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
    # Both paths are relative to the working directory, brief-14/.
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


def breaking(runner: Runner, old: Path, new: Path) -> list[str]:
    """The breaking changes from old to new."""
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


def major(text: str) -> int | None:
    """The major version of a contract, None when its version is not MAJOR.MINOR.PATCH."""
    try:
        version = yaml.safe_load(text)["version"]
    except (yaml.YAMLError, KeyError, TypeError):
        return None
    match = VERSION.fullmatch(version) if isinstance(version, str) else None
    return int(match[1]) if match else None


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
                passed, lines = False, ["removed since the base; a contract that consumers rely on cannot be removed"]
            else:
                passed, lines = _check_one(contracts[name], before.get(name), bool(base), Path(temp), runner)
            ok = ok and passed
            print(f"{'ok  ' if passed else 'FAIL'} {name}")
            for line in lines:
                print(f"     {line}")
    return ok


def _check_one(path: Path, old_text: str | None, has_base: bool, scratch: Path, runner: Runner) -> tuple[bool, list[str]]:
    findings = lint(runner, path, scratch)
    new_major = major(path.read_text(encoding="utf-8"))
    if new_major is None:
        findings.append("version is not MAJOR.MINOR.PATCH")
    if findings:
        return False, [f"lint: {finding}" for finding in findings]
    if not has_base:
        return True, ["lint passed"]
    if old_text is None:
        return True, ["lint passed; new since the base, nothing to compare with"]

    old = scratch / f"base-{path.name}"
    old.write_text(old_text, encoding="utf-8", newline="\n")
    changes = breaking(runner, old, path)
    if not changes:
        return True, ["lint passed; no breaking change"]
    old_major = major(old_text)
    if old_major is not None and new_major > old_major:
        return True, [f"lint passed; breaking, allowed by the new major version {new_major}:", *changes]
    return False, [f"breaking, and the major version is still {new_major}:", *changes]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", default=os.environ.get("BASE"), help="commit to compare with (default: the variable BASE)")
    args = parser.parse_args(argv)
    try:
        ok = check(REPO / FOLDER, (args.base or "").strip() or None)
    except CheckError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
