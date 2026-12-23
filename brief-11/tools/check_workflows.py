"""Check the workflows of the repository against docs/lab-settings.md. Part of the required check.

    python -m tools.check_workflows                     every file in .github/workflows/
    python -m tools.check_workflows --folder <folder>   another folder, for proposals; give it more than once to
                                                        check proposals together with the files they will stand next to

A text check against mistakes, not a wall: a pull request can change this file too. What holds are the trust and
the policy of the roles, the environment with its reviewer, the repository settings and the review.

A role may be used only by the job that JOBS names, and only while the ADR next to it is accepted. Keep JOBS in step
with the `trust` entries in brief-NN/bootstrap/roles.yaml.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import NamedTuple

import yaml

ROOT = Path(__file__).resolve().parents[2]

# docs/lab-settings.md, "GitHub Actions"
ACTIONS = {
    "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1",
    "actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0",
    "hashicorp/setup-terraform@dfe3c3f87815947d99a8997f908cb6525fc44e9e",
}
# The pull request roles trust the name, so it belongs to one file and says which brief owns it.
# evals-data is the agreed exception: its name is that of the required check.
NAME = re.compile(r"brief-1[1-5]-[a-z-]+|evals-data")
# Required checks of main: file -> the job the ruleset asks for.
REQUIRED = {"ci.yml": "ci", "evals-data.yml": "evals-data"}
TRIGGERS = {"pull_request", "push", "workflow_dispatch"}
BY_HAND = {"data-action.yml"}  # changes data, so only the owner starts it


class Aws(NamedTuple):
    file: str
    job: str  # a pattern for the job ID
    role: str
    environment: str | None
    adr: str
    comments: bool = False  # may write to the pull request


ADR_CI = "brief-11/docs/adr/0002-aws-access-from-ci.md"
ADR_INDEX = "brief-13/docs/adr/0003-own-index-pipeline.md"
ADR_ACTION = "brief-15/docs/adr/0005-data-agent-proposes.md"
JOBS = [
    Aws("terraform.yml", r"plan-[0-9]{2}-[a-z]+", "rl-data-ci-plan", None, ADR_CI, comments=True),
    Aws("terraform.yml", r"apply-[0-9]{2}-[a-z]+", "rl-data-ci-apply", "data", ADR_CI),
    Aws("dbt-pr.yml", "build", "rl-data-ci-pr", None, ADR_CI, comments=True),
    Aws("dbt-pr.yml", "cleanup", "rl-data-ci-pr", None, ADR_CI),
    Aws("dbt-deploy.yml", "build|unpublish", "rl-data-ci-dbt", "data", ADR_CI),
    Aws("kb-release.yml", "index|switch", "rl-data-ci-index", "data", ADR_INDEX),
    Aws("data-action.yml", "data-action", "rl-data-ci-action", "data-ops", ADR_ACTION),
]

MAIN = "github.ref == 'refs/heads/main'"
NOT_A_FORK = "github.event.pull_request.head.repo.full_name == github.repository"
OR_NO_PULL_REQUEST = f"(github.event_name != 'pull_request' || {NOT_A_FORK})"
ONLY_PULL_REQUESTS_ARE_CANCELLED = "${{ github.event_name == 'pull_request' }}"
ACCOUNT_ID = {"ACCOUNT_ID": "${{ secrets.ACCOUNT_ID }}"}
TAKES_ROLE = re.compile(r"bash (?:\.\./)?tools/oidc_env\.sh (rl-data-[a-z-]+)")
COMMENTS = re.compile(r"python -m tools\.pr_comment [^|;&]*")
# Their output holds the account ID, so in a job with a role only a reviewed script calls them.
BARE_TOOL = re.compile(r"(?m)(?:^|[|;&(]|\bif|\bthen|\bdo)\s*(?:terraform|aws|dbt|gh|curl|wget)\s")
DBT_SCRIPT = re.compile(r"ci/dbt_(?:pr|deploy)\.sh|tools/parity\.py")
MASKED = re.compile(r'2>&1 \| python \.\./tools/mask\.py(?: \| tee -a "\$GITHUB_STEP_SUMMARY")?$')
LEAKS = re.compile(r"\bset -[a-z]*x|xtrace|TF_LOG|ACTIONS_ID_TOKEN_REQUEST_TOKEN|\bprintenv\b|(?m:^\s*env\s*$)")


class _Loader(yaml.SafeLoader):
    """PyYAML keeps the last of two equal keys without a word. Here that is an error."""


def _mapping(loader, node, deep=False):
    keys = [loader.construct_object(key, deep=True) for key, _ in node.value]
    twice = {key for key in keys if keys.count(key) > 1}
    if twice:
        raise yaml.YAMLError(f"key given twice: {sorted(map(str, twice))}")
    return yaml.SafeLoader.construct_mapping(loader, node, deep=True)


_Loader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping)


def one_line(text) -> str:
    return " ".join(str(text or "").split())


def parts_of(condition: str) -> list[str]:
    """The parts joined by `&&` outside of parentheses. A free `||` gives one part that fits no rule."""
    parts, depth, current = [], 0, ""
    for piece in re.split(r"(&&|\|\||[()])", condition):
        depth += (piece == "(") - (piece == ")")
        if piece == "&&" and depth == 0:
            parts.append(current.strip())
            current = ""
        else:
            if piece == "||" and depth == 0:
                return [condition]
            current += piece
    return [*parts, current.strip()]


def adr_problem(rule: Aws, root: Path) -> str | None:
    path = root / rule.adr
    if not path.is_file():
        return f"{rule.adr} does not exist, so no ADR allows this job an ID token"
    text = path.read_text(encoding="utf-8")
    if not re.search(r"(?im)\bstatus\W+accepted\b", text):
        return f"{rule.adr} is not accepted"
    if rule.file not in text or rule.role not in text:
        return f"{rule.adr} does not name {rule.file} and {rule.role}"
    return None


def check(file: str, text: str, root: Path = ROOT) -> list[str]:
    """Every broken rule of one workflow."""
    found: list[str] = []

    def rule(ok: object, message: str, where: str = "") -> None:
        if not ok:
            found.append(f"{file}: {where + ': ' if where else ''}{message}")

    try:
        workflow = yaml.load(text, Loader=_Loader)  # noqa: S506 - a SafeLoader
        jobs = workflow["jobs"]
        assert isinstance(jobs, dict) and all(isinstance(job, dict) for job in jobs.values())
    except (yaml.YAMLError, KeyError, TypeError, AssertionError) as error:
        return [f"{file}: not a workflow: {one_line(error)}"]

    everything = str(workflow)  # without comments
    on = workflow.get("on", workflow.get(True))  # YAML 1.1 reads the key `on` as true
    on = on if isinstance(on, dict) else {name: None for name in ([on] if isinstance(on, str) else on or [])}
    rule(NAME.fullmatch(str(workflow.get("name"))), "the name is brief-NN-<what>")
    rule(set(on) <= TRIGGERS, f"only the triggers {sorted(TRIGGERS)}: another one lends rights to foreign code")
    rule(file not in BY_HAND or set(on) == {"workflow_dispatch"}, "started by hand only")
    rule("push" not in on or (on["push"] or {}).get("branches") == ["main"], "push is limited to main")
    rule(workflow.get("permissions") == {"contents": "read"}, "the permissions at the top are exactly contents: read")
    group = workflow.get("concurrency")
    rule(isinstance(group, dict) and group.get("group"), "concurrency is missing")
    if isinstance(group, dict):
        rule(group.get("cancel-in-progress") in (False, ONLY_PULL_REQUESTS_ARE_CANCELLED), "only a pull request run may be cancelled")
    rule("vars." not in everything and "secrets: inherit" not in text, "no repository variables and no inherited secrets")
    rule("secrets." not in str(workflow.get("env")), "a secret goes only to the step that needs it")
    if file in REQUIRED:
        found.extend(f"{file}: {problem}" for problem in required_problems(file, on, jobs, everything))

    for job_id, job in jobs.items():
        where = f"job {job_id}"
        rule("uses" not in job, "no reusable workflow", where)
        rule(job.get("runs-on") == "ubuntu-24.04", "runs-on is ubuntu-24.04", where)
        minutes = job.get("timeout-minutes")
        rule(isinstance(minutes, int) and 0 < minutes < 60, "timeout-minutes is missing or not below 60", where)
        rule("container" not in job and "services" not in job, "no container", where)
        rule("continue-on-error" not in str(job), "a failure counts: no continue-on-error", where)
        permissions = job.get("permissions", {"contents": "read"})
        permissions = permissions if isinstance(permissions, dict) else {"everything": "write"}
        allowed = next((aws for aws in JOBS if aws.file == file and re.fullmatch(aws.job, str(job_id))), None)
        steps = [step for step in job.get("steps") or [] if isinstance(step, dict)]
        roles = [match.group(1) for step in steps for match in TAKES_ROLE.finditer(str(step.get("run", "")))]
        if "id-token" in permissions or roles or "oidc_env.sh" in str(job):
            if allowed is None:
                rule(False, "no accepted ADR names this job, so it gets no ID token and no role", where)
            else:
                found.extend(f"{file}: {where}: {problem}" for problem in aws_problems(allowed, job, steps, roles, on, root))
        expected = {"contents": "read"}
        if allowed:
            expected |= {"id-token": "write"} | ({"pull-requests": "write"} if allowed.comments else {})
        rule(permissions == expected, f"the permissions are exactly {expected}", where)
        rule(allowed or "secrets." not in str(job), "a job without a role gets no secret", where)
        rule(allowed or "environment" not in job, "a job without a role has no environment", where)
        rule("secrets." not in str(job.get("env")), "a secret goes only to the step that needs it", where)

        for number, step in enumerate(steps, 1):
            here = f"{where}, step {step.get('name') or step.get('uses') or number}"
            run = str(step.get("run", ""))
            rule("${{" not in run, "no ${{ }} in a script: pass the value through env", here)
            rule(not LEAKS.search(run), "no trace and no print of the environment or the token", here)
            if "pip install" in run:
                rule({"--require-hashes", "--no-deps"} <= set(run.split()), "pip install needs --require-hashes --no-deps", here)
            if "uses" in step:
                rule(step["uses"] in ACTIONS, f"{step['uses']} is not one of the pinned actions in docs/lab-settings.md", here)
                if str(step["uses"]).startswith("actions/checkout@"):
                    rule((step.get("with") or {}).get("persist-credentials") is False, "persist-credentials: false is missing", here)
            token = re.search(r"\bgithub\.token\b|secrets\.GITHUB_TOKEN", str(step))
            rule(not token or (allowed and allowed.comments and COMMENTS.fullmatch(one_line(run))),
                 "the GitHub token goes only to tools.pr_comment", here)
    return found


def required_problems(file: str, on: dict, jobs: dict, everything: str) -> list[str]:
    """A required check has no way to AWS, and GitHub always gets its result."""
    found = []
    name = REQUIRED[file]
    job = jobs.get(name, {})
    if "pull_request" not in on or on["pull_request"]:
        found.append("a required check runs on every pull request, without a filter")
    if job.get("name", name) != name or "strategy" in job:
        found.append(f"the required check is a job with the name {name} and without a matrix")
    if any(word in everything for word in ("id-token", "secrets.", "environment'", "oidc_env", "github.token", "boto3 ")):
        found.append("a required check has no ID token, no secret and no environment")
    if file == "ci.yml":
        others = [other for other in jobs if other != name]
        if job.get("needs") != others or job.get("if") != "always()":
            found.append(f"the job {name} needs every other job and runs always(): GitHub takes a skipped check as passed")
        for other, content in jobs.items():
            first = str((content.get("steps") or [{}])[0].get("run", ""))
            if not all(word in first for word in ("AWS_", "ACTIONS_ID_TOKEN_REQUEST_", "exit 1")):
                found.append(f"job {other}: the first step has to fail when it finds AWS access")
            if other != name and "if" in content:
                found.append(f"job {other}: no condition, every check always runs")
    return found


def aws_problems(allowed: Aws, job: dict, steps: list[dict], roles: list[str], on: dict, root: Path) -> list[str]:
    found = []
    problem = adr_problem(allowed, root)
    if problem:
        found.append(problem)
    if roles != [allowed.role]:
        found.append(f"takes the role {allowed.role} exactly once with tools/oidc_env.sh")
    if job.get("environment") != allowed.environment:
        found.append(f"the environment is {allowed.environment}: the trust of {allowed.role} depends on it")
    parts = parts_of(one_line(job.get("if")))
    if allowed.environment and MAIN not in parts:
        found.append(f"runs on main only: `{MAIN}` joined with &&")
    if not allowed.environment and "pull_request" in on:
        if not (NOT_A_FORK in parts or OR_NO_PULL_REQUEST in parts):
            found.append("a pull request from a fork must be skipped")
    if re.search(r"\balways\(\)", one_line(job.get("if"))):
        found.append("does not run after a failure")
    if "strategy" in job:
        found.append("no matrix: the outputs of its jobs would overwrite each other")
    has_role = False
    for step in steps:
        run = str(step.get("run", ""))
        if "secrets." in str(step) and not (TAKES_ROLE.fullmatch(run.strip()) and step.get("env") == ACCOUNT_ID):
            found.append("the only secret is ACCOUNT_ID, and only the step that takes the role gets it")
        if has_role and re.search(r"pip install|install_dbt|stacks\.sh prepare", run):
            found.append("packages are installed and built before the role is taken")
        has_role = has_role or bool(TAKES_ROLE.search(run))
        if BARE_TOOL.search(run):
            found.append("terraform, aws, dbt, gh and curl run only inside a reviewed script: their output holds the account ID")
        if DBT_SCRIPT.search(run) and not MASKED.search(run.strip()):
            found.append("the output of dbt goes through tools/mask.py")
    return found


def check_folders(folders: list[Path], root: Path = ROOT) -> tuple[list[str], int]:
    found, names, count = [], {}, 0
    for folder in folders:
        for path in sorted(folder.iterdir()):
            count += 1
            if path.suffix != ".yml":
                found.append(f"{path.name}: a workflow is a .yml file")
                continue
            text = path.read_text(encoding="utf-8")
            found += check(path.name, text, root)
            name = re.search(r"(?m)^name:\s*(.+?)\s*$", text)
            if name:
                names.setdefault(name.group(1).strip("\"'"), []).append(path.name)
    found += [f"{', '.join(files)}: the name {name} belongs to one file" for name, files in names.items() if len(files) > 1]
    if not count:
        found.append("there is no workflow to check")
    return found, count


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(allow_abbrev=False, description=__doc__.splitlines()[0])
    parser.add_argument("--folder", type=Path, action="append")
    args = parser.parse_args(argv)
    found, count = check_folders(args.folder or [ROOT / ".github" / "workflows"])
    print("\n".join(found) if found else f"{count} workflows keep the rules")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
