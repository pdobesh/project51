"""The rules of .github/workflows/kb-release.yml (docs/lab-settings.md, ADR 0003), read as text.

The role rl-data-ci-index trusts this one file, so what the file may do is part of the access control.
"""

from __future__ import annotations

import copy
import re

import pytest
import yaml

from kb import build_index, contract

# GitHub reads names in an expression without regard to case, and a whole context needs no dot: toJSON(secrets).
STATUS_CHECK = re.compile(r"\b(always|failure|cancelled|success)\s*\(", re.IGNORECASE)
SECRETS = re.compile(r"\bsecrets\b", re.IGNORECASE)
PATH = contract.ROOT.parent / ".github" / "workflows" / "kb-release.yml"
WITH_AWS = {"index", "switch"}  # the jobs that ADR 0003 names
# docs/lab-settings.md, "GitHub Actions"
ACTIONS = {
    "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1",
    "actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0",
}


def problems(workflow: dict) -> list[str]:
    """Every broken rule, by name. One function, so that the tests below can break the file on purpose."""
    found = []

    def rule(name: str, ok: object) -> None:
        if not ok:
            found.append(name)

    triggers = workflow.get(True, workflow.get("on"))  # YAML 1.1 reads the key `on` as true
    rule("by hand only", isinstance(triggers, dict) and set(triggers) == {"workflow_dispatch"})
    rule("no secret for every job", not SECRETS.search(str({key: workflow[key] for key in workflow if key != "jobs"})))
    rule("name", workflow["name"] == "brief-13-kb-release")
    rule("read only", workflow["permissions"] == {"contents": "read"})
    rule("one run, never cancelled", workflow["concurrency"] == {"group": "kb-release", "cancel-in-progress": False})
    modes = triggers.get("workflow_dispatch", {}).get("inputs", {}).get("mode", {}).get("options", [])
    for name, job in workflow["jobs"].items():
        rule("runner", job.get("runs-on") == "ubuntu-24.04")
        rule("main only", job.get("if", "").split(" && ")[0] == "github.ref == 'refs/heads/main'")
        rule("no way around main", "||" not in job.get("if", ""))
        rule("no job after a failure", not STATUS_CHECK.search(job.get("if", "")))
        rule("no reusable workflow", "uses" not in job)
        rule("timeout", isinstance(job.get("timeout-minutes"), int) and job["timeout-minutes"] < 60)
        permissions = job.get("permissions", {"contents": "read"})
        if name in WITH_AWS:
            rule("token job permissions", permissions == {"contents": "read", "id-token": "write"})
            rule("approval", job.get("environment") == "data")
        else:
            rule("no token elsewhere", permissions == {"contents": "read"})
            rule("no environment elsewhere", "environment" not in job)
            rule("no secret elsewhere", not SECRETS.search(str(job)))
        rule("switch only after the numbers", name != "switch" or (job.get("needs"), job["if"].split(" && ")[1:]) == (
            "index", ["inputs.mode == 'release'"]))
        rule("no secret for every step", not SECRETS.search(str({key: job[key] for key in job if key != "steps"})))
        role_taken = False
        for step in job["steps"]:
            run = step.get("run", "")
            named = re.findall(r"inputs\.mode == '(\w+)'", step.get("if", ""))
            if STATUS_CHECK.search(step.get("if", "")):
                rule("after a failure only the status", run == 'python -m kb.release status --version "$VERSION"')
            else:
                rule("known modes", set(named) <= set(modes) and ("if" in step) == bool(named))
            if "uses" in step:
                rule("known actions", step["uses"] in ACTIONS)
                if step["uses"].startswith("actions/checkout@"):
                    rule("no Git credentials", step.get("with", {}).get("persist-credentials") is False)
            rule("no expression in a script", "${{" not in run)
            rule("hashes", "pip install" not in run or {"--require-hashes", "--no-deps"} <= set(run.split()))
            rule("every failure counts", "continue-on-error" not in step)
            takes_role = "oidc_env.sh" in run
            if SECRETS.search(str(step)):
                rule("the one secret", takes_role and step.get("env") == {"ACCOUNT_ID": "${{ secrets.ACCOUNT_ID }}"})
            if takes_role:
                rule("the one role", run.split() == ["bash", "../tools/oidc_env.sh", "rl-data-ci-index"])
                role_taken = True
            rule("only switch releases", "kb.release switch" not in run or name == "switch")
            rule("foreign text before the role", not (role_taken and ("kb.collect" in run or "pip install" in run)))
    return found


@pytest.fixture(scope="module")
def workflow() -> dict:
    return yaml.safe_load(PATH.read_text(encoding="utf-8"))


def test_the_workflow_keeps_the_rules(workflow):
    assert problems(workflow) == []


def steps_of(workflow: dict, mode: str) -> list[str]:
    """The modules that the job `index` runs in this mode, after the role is taken."""
    commands = []
    for step in workflow["jobs"]["index"]["steps"]:
        if "if" in step and f"'{mode}'" in step["if"]:
            commands += re.findall(r"python -m (kb\.\w+(?: [a-z]+)?)", step["run"])
    return commands


def test_every_mode_does_its_task_and_nothing_else(workflow):
    assert list(workflow["jobs"]) == ["check", "index", "switch"]
    assert workflow["jobs"]["index"]["needs"] == "check"
    assert {mode: steps_of(workflow, mode) for mode in inputs(workflow)["mode"]["options"]} == {
        "build": ["kb.build_index"],
        "experiment": ["kb.experiment", "kb.experiment"],
        "release": ["kb.build_index", "kb.release measure"],
        "drill": ["kb.drills build", "kb.drills measure"],
        "deleted": ["kb.drills deleted"],
    }


def inputs(workflow: dict) -> dict:
    return workflow[True]["workflow_dispatch"]["inputs"]


def test_the_trust_policy_names_this_file_and_its_environment(workflow):
    roles = yaml.safe_load((contract.ROOT / "bootstrap" / "roles.yaml").read_text(encoding="utf-8"))["roles"]
    trust = roles["rl-data-ci-index"]["trust"]["github"]
    assert trust["workflow_file"] == PATH.name
    assert {workflow["jobs"][job]["environment"] for job in WITH_AWS} == {trust["environment"]}


def test_the_commands_of_the_workflow_exist(workflow):
    text = PATH.read_text(encoding="utf-8")
    for module in set(re.findall(r"python -m (kb\.\w+)", text)):
        assert (contract.ROOT / (module.replace(".", "/") + ".py")).is_file()
    assert "python -m kb.experiment --hybrid" in text
    assert (contract.ROOT / "ci" / "offline.sh").is_file() and (contract.ROOT / "requirements-aws.txt").is_file()


def test_the_drill_has_the_history_it_reads(workflow):
    assert index(workflow)["steps"][0]["with"]["fetch-depth"] == 0


def test_inputs_reach_a_command_only_as_quoted_variables(workflow):
    """Unquoted, an input with a space could add an argument, for example another command of kb.release."""
    for job in workflow["jobs"].values():
        for step in job["steps"]:
            run = step.get("run", "")
            for name, value in step.get("env", {}).items():
                if value.startswith("${{ inputs."):
                    assert f'"${name}"' in run and run.count(f"${name}") == run.count(f'"${name}"')
            assert set(re.findall(r"\$([A-Z_]+)", run)) <= set(step.get("env", {}))


def index(workflow: dict) -> dict:
    return workflow["jobs"]["index"]


@pytest.mark.parametrize(
    ("change", "broken"),
    [
        (lambda w: w[True].update(workflow_call={}), "by hand only"),
        (lambda w: w[True].update(push={"branches": ["main"]}), "by hand only"),
        (lambda w: w["permissions"].update({"id-token": "write"}), "read only"),
        (lambda w: w["jobs"]["check"].update(permissions={"id-token": "write"}), "no token elsewhere"),
        (lambda w: w["jobs"]["check"].update(env={"X": "${{ secrets.ACCOUNT_ID }}"}), "no secret elsewhere"),
        (lambda w: w["jobs"]["check"].update(env={"X": "${{ toJSON(secrets) }}"}), "no secret elsewhere"),
        (lambda w: w["jobs"]["check"].update(env={"X": "${{ Secrets['ACCOUNT_ID'] }}"}), "no secret elsewhere"),
        (lambda w: w.update(env={"X": "${{ secrets.ACCOUNT_ID }}"}), "no secret for every job"),
        (lambda w: index(w).update(env={"X": "${{ secrets.ACCOUNT_ID }}"}), "no secret for every step"),
        (lambda w: index(w)["steps"][-1].update(env={"T": "${{ toJSON(secrets) }}"}), "the one secret"),
        (lambda w: index(w)["steps"][-1].update({"with": {"token": "${{ SECRETS.TOKEN }}"}}), "the one secret"),
        (lambda w: index(w).pop("environment"), "approval"),
        (lambda w: index(w).pop("if"), "main only"),
        (lambda w: index(w).update({"timeout-minutes": 90}), "timeout"),
        (lambda w: index(w)["steps"][0].update(uses="actions/checkout@v7"), "known actions"),
        (lambda w: index(w)["steps"][0].pop("with"), "no Git credentials"),
        (lambda w: index(w)["steps"][-1].update(run="echo ${{ inputs.version }}"), "no expression in a script"),
        (lambda w: index(w)["steps"][-1].update(env={"T": "${{ secrets.TOKEN }}"}), "the one secret"),
        (lambda w: index(w)["steps"][2].update(run="pip install boto3"), "hashes"),
        (lambda w: index(w)["steps"][4].update(run="bash ../tools/oidc_env.sh rl-data-ci-apply"), "the one role"),
        (lambda w: index(w)["steps"].insert(0, index(w)["steps"].pop(4)), "foreign text before the role"),
        (lambda w: w["jobs"]["switch"].update(needs="check"), "switch only after the numbers"),
        (lambda w: w["jobs"]["switch"].update({"if": "github.ref == 'refs/heads/main'"}), "switch only after the numbers"),
        (lambda w: index(w).update({"if": "github.ref == 'refs/heads/main' || true"}), "no way around main"),
        (lambda w: index(w)["steps"][-1].update(run="python -m kb.release switch --version 3"), "only switch releases"),
        (lambda w: index(w)["steps"][-1].update({"if": "inputs.mode == 'delete'"}), "known modes"),
        (lambda w: index(w)["steps"][-1].update({"if": "always()"}), "after a failure only the status"),
        (lambda w: index(w).update({"if": "github.ref == 'refs/heads/main' && !cancelled()"}), "no job after a failure"),
        (lambda w: index(w).update({"if": "github.ref == 'refs/heads/main' && !Cancelled ()"}), "no job after a failure"),
        (lambda w: index(w)["steps"][-1].update({"if": "ALWAYS()"}), "after a failure only the status"),
        (lambda w: w["jobs"]["switch"]["steps"][-1].update(run='python -m kb.release status --version "$VERSION"\nid'),
         "after a failure only the status"),
        (lambda w: w["concurrency"].update({"cancel-in-progress": True}), "one run, never cancelled"),
    ],
)
def test_a_broken_rule_is_noticed(workflow, change, broken):
    changed = copy.deepcopy(workflow)
    change(changed)
    assert broken in problems(changed)


def test_the_longest_build_fits_into_the_job(workflow):
    """Every wait of one call to a busy model, at its longest. The job has to outlive at least a few of them."""
    longest = sum(min(build_index.LONGEST_WAIT, 2.0**attempt) for attempt in range(build_index.ATTEMPTS - 1))
    assert longest * 10 < index(workflow)["timeout-minutes"] * 60
