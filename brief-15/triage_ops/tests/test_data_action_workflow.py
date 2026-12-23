"""The rules of data-action.yml (docs/interfaces.md, section 9; docs/lab-settings.md), read as text.

The role rl-data-ci-action trusts this one file, so what the file may do is part of the access control. The file waits in
handover/ until it is copied into the root of the repository. Every copy that exists is checked, and copies must be the same.
"""

from __future__ import annotations

import copy
import re
from pathlib import Path

import pytest
import yaml

from triage_ops import actions, proposal_store, start_action

ROOT = Path(__file__).resolve().parents[2]
NAME = "data-action"
PLACES = [root / ".github" / "workflows" / f"{NAME}.yml" for root in (ROOT / "handover", ROOT.parent)]
TEXTS = [path.read_text(encoding="utf-8") for path in PLACES if path.is_file()]
# docs/lab-settings.md, "GitHub Actions"
PINNED = {
    "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1",
    "actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0",
}
SECRET = "${{ secrets.ACCOUNT_ID }}"
# What the last step sets for the program. oidc_env.sh gives MASK_ACCOUNT_ID to the steps after it.
ACCOUNT = 'account="${MASK_ACCOUNT_ID:?the step before sets it}"'
START_ENV = {
    "LAKE_BUCKET": "rl-data-lake-${account}-eu-north-1",
    "STATE_MACHINE_ARN": "arn:aws:states:eu-north-1:${account}:stateMachine:rl-data-action",
}
INPUT_ENV = {"PROPOSAL_ID": "${{ inputs.proposal_id }}", "SHA256": "${{ inputs.sha256 }}", "ACTION": "${{ inputs.action }}"}


def job(w: dict) -> dict:
    return w["jobs"][NAME]


def inputs(w: dict) -> dict:
    return w[True]["workflow_dispatch"]["inputs"]  # YAML 1.1 reads the key `on` as true


def runs(w: dict) -> list[str]:
    return [step.get("run", "") for step in job(w)["steps"]]


def position(w: dict, text: str) -> int:
    """The one step whose command or action holds the text; -1 when it is not exactly one."""
    found = [i for i, step in enumerate(job(w)["steps"]) if text in step.get("run", "") + step.get("uses", "")]
    return found[0] if len(found) == 1 else -1


def step(w: dict, text: str) -> dict:
    return job(w)["steps"][position(w, text)]


def exports(w: dict) -> dict[str, str]:
    return dict(re.findall(r'^export (\w+)="(.*)"$', step(w, "triage_ops.start_action")["run"], re.M))


def quoted(w: dict) -> bool:
    """Unquoted, an input with a space could add an argument."""
    script = "\n".join(runs(w))
    return all(len(re.findall(rf"\${name}\b", script)) == len(re.findall(rf'"\${name}"|`\${name}\\`', script)) > 0 for name in INPUT_ENV)


def summary_lines(w: dict) -> str:
    """The scripts that write to the summary, without the form check above the block."""
    return "\n".join(line for run in runs(w) if "GITHUB_STEP_SUMMARY" in run for line in run.splitlines() if line.strip().startswith("echo"))


RULES = {
    "the name says the brief": lambda w: w["name"] == f"brief-15-{NAME}",
    "started by hand only": lambda w: set(w[True]) == {"workflow_dispatch"},
    "three required inputs": lambda w: list(inputs(w)) == ["proposal_id", "sha256", "action"] and all(i["required"] is True for i in inputs(w).values()),
    "the actions of the table": lambda w: inputs(w)["action"]["type"] == "choice" and inputs(w)["action"]["options"] == list(actions.ACTIONS),
    "no release of a batch": lambda w: "release_batch" not in yaml.safe_dump(w),
    "no preselected action": lambda w: "default" not in inputs(w)["action"],
    "the approver sees the inputs": lambda w: all(value in w["run-name"] for value in INPUT_ENV.values()),
    "only reading at the top": lambda w: w["permissions"] == {"contents": "read"},
    "one job": lambda w: list(w["jobs"]) == [NAME] and "strategy" not in job(w) and "uses" not in job(w),
    "the token on this job": lambda w: job(w)["permissions"] == {"contents": "read", "id-token": "write"},
    "approval": lambda w: job(w).get("environment") == "data-ops",
    "main only": lambda w: job(w).get("if") == "github.ref == 'refs/heads/main'",
    "never cancelled": lambda w: w["concurrency"] == {"group": NAME, "cancel-in-progress": False} and "concurrency" not in job(w),
    "timeout": lambda w: isinstance(job(w).get("timeout-minutes"), int) and 0 < job(w)["timeout-minutes"] <= 15,
    "runner": lambda w: job(w)["runs-on"] == "ubuntu-24.04",
    "pinned actions": lambda w: {s["uses"] for s in job(w)["steps"] if "uses" in s} == PINNED,
    "no Git credentials": lambda w: step(w, "actions/checkout@")["with"] == {"persist-credentials": False},
    "no expression in a script": lambda w: not any("${{" in run for run in runs(w)),
    "inputs only as variables": lambda w: job(w)["env"] == INPUT_ENV and quoted(w),
    "form check first": lambda w: position(w, "=~") == 0,
    "packages with hashes": lambda w: [line.split("pip install ")[1] for run in runs(w) for line in run.splitlines() if "pip install" in line]
    == ["--quiet --disable-pip-version-check --require-hashes --no-deps -r requirements-action.txt"],
    "packages before the role": lambda w: 0 <= position(w, "pip install") < position(w, "oidc_env.sh") < position(w, "triage_ops.start_action"),
    "the one role": lambda w: step(w, "oidc_env.sh")["run"].split() == ["bash", "../tools/oidc_env.sh", "rl-data-ci-action"],
    "the secret in one step": lambda w: step(w, "oidc_env.sh")["env"] == {"ACCOUNT_ID": SECRET} and str(w).count("secrets.") == 1,
    "the two names for the program": lambda w: exports(w) == START_ENV and "env" not in step(w, "triage_ops.start_action")
    and step(w, "triage_ops.start_action")["run"].splitlines()[0] == ACCOUNT,
    "one program of ours, last": lambda w: re.findall(r"python -m (?!pip\b)(\S+)", "\n".join(runs(w))) == ["triage_ops.start_action"]
    and position(w, "triage_ops.start_action") == len(job(w)["steps"]) - 1,
    "every failure stops the run": lambda w: not any({"if", "continue-on-error"} & set(s) for s in job(w)["steps"]) and "continue-on-error" not in job(w)
    and "||" not in step(w, "triage_ops.start_action")["run"] and job(w)["defaults"]["run"]["shell"] == "bash",
    "the summary names the three inputs": lambda w: all(f"${name}" in summary_lines(w) for name in INPUT_ENV),
    "the summary holds nothing else": lambda w: set(re.findall(r"\$\{?(\w+)", summary_lines(w))) <= {*INPUT_ENV, "GITHUB_STEP_SUMMARY"}
    and not re.search(r"\$\(|arn:", summary_lines(w)),
}


def replace_in(w: dict, text: str, old: str, new: str) -> None:
    target = step(w, text)
    assert old in target["run"]
    target["run"] = target["run"].replace(old, new)


# One way to break each rule. A rule without an entry fails test_every_rule_can_fail.
BREAK = {
    "the name says the brief": lambda w: w.update(name=NAME),
    "started by hand only": lambda w: w[True].update(workflow_call={}),
    "three required inputs": lambda w: inputs(w)["sha256"].update(required=False),
    "the actions of the table": lambda w: inputs(w)["action"].update(options=["rebuild_marts"]),
    "no release of a batch": lambda w: inputs(w)["action"]["options"].append("release_batch"),
    "no preselected action": lambda w: inputs(w)["action"].update(default="unpublish_batch"),
    "the approver sees the inputs": lambda w: w.update({"run-name": "data-action"}),
    "only reading at the top": lambda w: w.update(permissions={"id-token": "write"}),
    "one job": lambda w: w["jobs"].update(other={"steps": []}),
    "the token on this job": lambda w: job(w)["permissions"].update(contents="write"),
    "approval": lambda w: job(w).pop("environment"),
    "main only": lambda w: job(w).update({"if": "github.ref == 'refs/heads/main' || true"}),
    "never cancelled": lambda w: w["concurrency"].update({"cancel-in-progress": True}),
    "timeout": lambda w: job(w).pop("timeout-minutes"),
    "runner": lambda w: job(w).update({"runs-on": "ubuntu-latest"}),
    "pinned actions": lambda w: step(w, "actions/checkout@").update(uses="actions/checkout@v7"),
    "no Git credentials": lambda w: step(w, "actions/checkout@").update({"with": {"fetch-depth": 1}}),
    "no expression in a script": lambda w: replace_in(w, "start_action", '"$SHA256"', "${{ inputs.sha256 }}"),
    "inputs only as variables": lambda w: replace_in(w, "start_action", '"$SHA256"', "$SHA256"),
    "form check first": lambda w: job(w)["steps"].insert(0, {"run": "true"}),
    "packages with hashes": lambda w: replace_in(w, "pip install", "--require-hashes ", ""),
    "packages before the role": lambda w: job(w)["steps"].insert(0, job(w)["steps"].pop(position(w, "oidc_env.sh"))),
    "the one role": lambda w: replace_in(w, "oidc_env.sh", "rl-data-ci-action", "rl-data-ci-apply"),
    "the secret in one step": lambda w: job(w)["env"].update(X=SECRET),
    "the two names for the program": lambda w: replace_in(w, "start_action", "stateMachine:rl-data-action", "stateMachine:rl-data-unpublish"),
    "one program of ours, last": lambda w: job(w)["steps"].append({"run": "python -m triage_ops.proposal_store"}),
    "every failure stops the run": lambda w: step(w, "start_action").update({"continue-on-error": True}),
    "the summary names the three inputs": lambda w: replace_in(w, "=~", "- sha256: \\`$SHA256\\`", "- sha256"),
    "the summary holds nothing else": lambda w: replace_in(w, "start_action", "started: yes", "started: $STATE_MACHINE_ARN"),
}


@pytest.fixture(scope="module")
def workflow() -> dict:
    assert TEXTS, "there is no data-action.yml in handover/ or in the root"
    return yaml.safe_load(TEXTS[0])


def test_the_copies_are_the_same():
    assert len(set(TEXTS)) == 1


@pytest.mark.parametrize("rule", RULES)
def test_the_workflow_keeps_the_rule(workflow, rule):
    assert RULES[rule](workflow)


@pytest.mark.parametrize("rule", RULES)
def test_every_rule_can_fail(workflow, rule):
    changed = copy.deepcopy(workflow)
    BREAK[rule](changed)
    assert not RULES[rule](changed)


def test_the_form_check_accepts_what_the_program_accepts(workflow):
    script = step(workflow, "=~")["run"]
    form = {name: re.compile(pattern) for name, pattern in re.findall(r'\[\[ "\$(\w+)" =~ (\S+) \]\]', script)}
    assert set(form) == set(INPUT_ENV)
    good = "20261223T101112Z-0123456789abcdef"
    for value in (good, good.upper(), good[:-1], good + "0", "../" + good, good.replace("-", "/"), ""):
        assert bool(form["PROPOSAL_ID"].search(value)) == bool(proposal_store.PROPOSAL_ID.fullmatch(value)), value
    for value in ("a" * 64, "A" * 64, "a" * 63, "a" * 65, "`" + "a" * 63, ""):
        assert bool(form["SHA256"].search(value)) == bool(start_action.SHA256.fullmatch(value)), value
    assert all(form["ACTION"].search(name) for name in actions.ACTIONS) and not form["ACTION"].search("a`b")


def test_the_program_accepts_the_environment_of_the_step(workflow):
    """A changed name of the bucket or of the machine would stop every run with invalid_environment."""
    env = {name: value.replace("${account}", "111122223333") for name, value in exports(workflow).items()}
    given_by_github = {"GITHUB_RUN_ID", "GITHUB_ACTOR"}
    assert set(env) | given_by_github == set(start_action.ENVIRONMENT)
    assert all(start_action.ENVIRONMENT[name].fullmatch(value) for name, value in env.items())
