"""Apply one root module of Brief 11. Owner only: Claude never runs this script.

From brief-11/, with the profile of an identity that may create the resources:

    python tools/apply.py bootstrap --profile <profile>                 the IAM roles of Briefs 11 to 15
    python tools/apply.py 11-lake --profile <profile>                   buckets, Glue, Athena, table care
    python tools/apply.py bootstrap --profile <profile> --plan-only     stop after the plan

In this order:
  1. The files the module reads are merged: main equals origin/main, no local change.
  2. The module cannot run or fetch foreign code: one provider, no provisioner, no `external`, no remote module.
     Terraform, backend.hcl and its state key are the right ones.
  3. bootstrap only: the rules of bootstrap/rules.py hold, and `terraform test` proves that the golden files are
     what will be applied. So the golden files are the text to review; the plan below hides every ARN.
  4. The identity behind the profile is not claude-ro.
  5. Terraform makes a plan file, shows it and counts it. A plan that destroys or replaces needs --allow-destroy.
  6. After `yes`, exactly this plan file is applied. It is deleted whatever happens: it can hold account data.

All output of Terraform is masked. The profile never comes from the environment.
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
from pathlib import Path

BRIEF = Path(__file__).resolve().parent.parent
REPOSITORY = BRIEF.parent
sys.path.insert(0, str(BRIEF))

from bootstrap import rules  # noqa: E402
from tools.probe_safety import Masker  # noqa: E402

# "reads": everything a plan depends on, seen from the repository root.
MODULES = {
    "bootstrap": {"folder": "bootstrap", "reads": ["brief-11/bootstrap", *(f"brief-{n}/bootstrap" for n in (12, 13, 14, 15))]},
    "11-lake": {"folder": "infra/11-lake", "reads": ["brief-11/infra/11-lake", "brief-11/collectors/sources.yaml"]},
}
ALWAYS_READS = [".terraform-version", "brief-11/tools"]
REFUSED_IDENTITY = "claude-ro"

LOCK_PROVIDER = re.compile(r'^\s*provider\s+"([^"]+)"', re.MULTILINE)
RUNS_CODE = re.compile(r'\bprovisioner\s+"|\bdata\s+"external"')
MODULE_SOURCE = re.compile(r'\bmodule\s+"[^"]*"\s*\{[^}]*?\bsource\s*=\s*"([^"]*)"', re.DOTALL)
STATE_KEY = re.compile(r'^\s*key\s*=\s*"([^"]*)"', re.MULTILINE)


class Refused(Exception):
    """Nothing was applied. The message says why."""


def find_tool(name: str) -> str:
    """An executable from PATH only: never from the current folder, never from inside this repository."""
    os.environ["NoDefaultCurrentDirectoryInExePath"] = "1"  # Windows looks in the current folder first
    found = shutil.which(name)
    if found is None:
        raise Refused(f"{name} is not on PATH")
    if Path(found).resolve().is_relative_to(REPOSITORY):
        raise Refused(f"{name} on PATH is a file inside the repository")
    return str(Path(found).resolve())


def git_problem(reads: list[str], out) -> str | None:
    """`out` runs git and returns its output. Other sessions share the checkout, so only `reads` must be clean."""
    if out("rev-parse", "--abbrev-ref", "HEAD") != "main":
        return "the checkout is not on main"
    if out("status", "--porcelain", "--", *reads):
        return "files of this module are not committed"
    out("fetch", "--quiet", "origin", "main")
    if out("rev-parse", "HEAD") != out("rev-parse", "origin/main"):
        return "main is not equal to origin/main"
    return None


def module_problems(folder: Path) -> list[str]:
    """Constructs that run or fetch code during init or plan. A tripwire, not a parser."""
    lock = folder / ".terraform.lock.hcl"
    if not lock.is_file():
        return [".terraform.lock.hcl is missing"]
    problems = [f"provider {name} is not allowed" for name in LOCK_PROVIDER.findall(lock.read_text(encoding="utf-8"))
                if name != "registry.terraform.io/hashicorp/aws"]
    for path in sorted([*folder.rglob("*.tf"), *folder.rglob("*.tf.json")]):
        if ".terraform" in path.relative_to(folder).parts:
            continue
        text = path.read_text(encoding="utf-8")
        if RUNS_CODE.search(text):
            problems.append(f"{path.name}: provisioners and the external data source are not allowed")
        problems += [f"{path.name}: module source {s!r} is not a local path" for s in MODULE_SOURCE.findall(text) if not s.startswith(("./", "../"))]
    return problems


def backend_problem(folder: Path, module: str) -> str | None:
    path = folder / "backend.hcl"
    if not path.is_file():
        return "backend.hcl is missing: copy backend.hcl.example and fill it in"
    wanted = f"project51/brief-11/{module}/terraform.tfstate"
    if STATE_KEY.findall(path.read_text(encoding="utf-8")) != [wanted]:
        return f"the key in backend.hcl is not {wanted}"
    return None


def clean_environment(environment: dict[str, str], profile: str | None) -> dict[str, str]:
    """No AWS_* or TF_* left over from the shell: neither may change the identity, the arguments or the log."""
    env = {k: v for k, v in environment.items() if not k.upper().startswith(("AWS_", "TF_"))}
    env["TF_IN_AUTOMATION"] = "1"
    if profile:
        env["AWS_PROFILE"] = profile
    return env


def read_identity(profile: str) -> dict:
    import boto3

    return boto3.Session(profile_name=profile, region_name="eu-north-1").client("sts").get_caller_identity()


def summarize(plan: dict) -> dict[str, list[str]]:
    """Addresses by what happens to them. Actions this script does not know count as a replacement."""
    known = {("create",): "create", ("update",): "update", ("delete",): "destroy"}
    summary = {"create": [], "update": [], "replace": [], "destroy": []}
    for change in plan.get("resource_changes", []):
        actions = tuple(change["change"]["actions"])
        if change.get("mode") == "data" or actions in (("no-op",), ("read",)):
            continue
        summary[known.get(actions, "replace")].append(change["address"])
    return summary


def run(command: list[str], folder: Path, env: dict[str, str], masker: Masker, show: bool = True) -> str:
    """Runs Terraform. Its output is masked before it is printed; the caller gets it as it is."""
    print("$ terraform " + " ".join(masker.text(part) for part in command[1:]), flush=True)
    result = subprocess.run(command, cwd=folder, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT if show else subprocess.PIPE,
                            text=True, encoding="utf-8", errors="replace", check=False)
    if show or result.returncode:
        print(masker.text(result.stdout + (result.stderr or "")), flush=True)
    if result.returncode:
        raise Refused(f"terraform {command[1]} failed with exit code {result.returncode}")
    return result.stdout


def apply(args: argparse.Namespace, ask=input, identity=read_identity, runner=run, tool=find_tool) -> int:
    module = MODULES[args.module]
    folder = BRIEF / module["folder"]
    git, terraform = tool("git"), tool("terraform")

    def out(*arguments: str) -> str:
        done = subprocess.run([git, *arguments], cwd=REPOSITORY, capture_output=True, text=True, check=False)
        if done.returncode:
            raise Refused(f"git {arguments[0]} failed")
        return done.stdout.strip()

    problem = git_problem([*module["reads"], *ALWAYS_READS], out)
    if problem and not args.skip_git_check:
        raise Refused(f"{problem}. Only merged code is applied")
    if problem:
        print(f"WARNING: {problem}. Going on because of --skip-git-check.")

    found = module_problems(folder) + [p for p in [backend_problem(folder, args.module)] if p]
    if args.module == "bootstrap":
        found += rules.problems(*rules.load()) + rules.template_problems()
    if found:
        raise Refused("\n  ".join(["the module is not acceptable:", *found]))

    who = identity(args.profile)
    if REFUSED_IDENTITY in who["Arn"] or args.profile == REFUSED_IDENTITY:
        raise Refused(f"this is the identity {REFUSED_IDENTITY}, which is read-only on purpose")
    masker = Masker(who["Account"])
    print(f"Module {args.module}, identity {who['Arn'].rsplit(':', 1)[-1]}")

    env = clean_environment(dict(os.environ), args.profile)
    version = json.loads(runner([terraform, "version", "-json"], folder, env, masker, show=False))["terraform_version"]
    wanted = (REPOSITORY / ".terraform-version").read_text(encoding="utf-8").strip()
    if version != wanted:
        raise Refused(f"Terraform is {version}, .terraform-version wants {wanted}")

    with tempfile.TemporaryDirectory(prefix="rl-plan-") as scratch:  # outside the repository, removed at the end
        plan = str(Path(scratch) / "tfplan")
        runner([terraform, "init", "-input=false", "-no-color", "-reconfigure", "-backend-config=backend.hcl", "-lockfile=readonly"], folder, env, masker)
        if args.module == "bootstrap":
            runner([terraform, "test", "-no-color"], folder, clean_environment(dict(os.environ), None), masker)
        runner([terraform, "plan", "-input=false", "-no-color", f"-out={plan}"], folder, env, masker)
        summary = summarize(json.loads(runner([terraform, "show", "-json", plan], folder, env, masker, show=False)))
        print("Plan: " + ", ".join(f"{name} {len(addresses)}" for name, addresses in summary.items()))
        for name, addresses in summary.items():
            for address in addresses:
                print(f"  {name:8}{masker.text(address)}")
        if not any(summary.values()):
            print("Nothing to apply.")
            return 0
        if (summary["destroy"] or summary["replace"]) and not args.allow_destroy:
            raise Refused("the plan destroys or replaces something. Read it; --allow-destroy accepts it")
        if args.plan_only:
            return 0
        if ask(f"Apply this plan to {args.module}? Type yes: ").strip() != "yes":
            print("Not applied.")
            return 1
        runner([terraform, "apply", "-input=false", "-no-color", plan], folder, env, masker)
    return 0


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter, allow_abbrev=False)
    top.add_argument("module", choices=sorted(MODULES))
    top.add_argument("--profile", required=True, help="AWS profile; there is no default")
    top.add_argument("--plan-only", action="store_true", help="stop after the plan")
    top.add_argument("--allow-destroy", action="store_true", help="accept a plan that destroys or replaces")
    top.add_argument("--skip-git-check", action="store_true", help="apply code that is not merged")
    return top


def main(argv: list[str] | None = None) -> int:
    try:
        return apply(parser().parse_args(argv))
    except Refused as refused:
        print(f"Refused: {refused}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
