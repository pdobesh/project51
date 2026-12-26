"""The owner's apply tool with fake Terraform, git and identity. Nothing is started, no AWS."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from tools import apply as tool
from tools.probe_safety import Masker

ACCOUNT = "111122223333"
OWNER = {"Account": ACCOUNT, "Arn": f"arn:aws:iam::{ACCOUNT}:user/owner"}


def plan(*actions: str) -> dict:
    return {"resource_changes": [{"address": f"aws_iam_role.this[{n}]", "change": {"actions": a.split("+")}} for n, a in enumerate(actions)]}


class Terraform:
    def __init__(self, changes: dict, fail: str | None = None):
        self.changes, self.fail, self.calls = changes, fail, []

    def __call__(self, command, folder, env, masker, show=True):
        self.calls.append((command[1:], env))
        if command[1] == self.fail:
            raise tool.Refused(f"terraform {command[1]} failed")
        if command[1] == "version":
            return json.dumps({"terraform_version": (tool.REPOSITORY / ".terraform-version").read_text(encoding="utf-8").strip()})
        return json.dumps(self.changes) if command[1:3] == ["show", "-json"] else ""

    @property
    def names(self) -> list[str]:
        return [arguments[0] for arguments, _ in self.calls]


@pytest.fixture(autouse=True)
def merged_and_configured(monkeypatch):
    monkeypatch.setattr(tool, "git_problem", lambda reads, out: None)
    monkeypatch.setattr(tool, "backend_problem", lambda folder, module: None)


def start(terraform, *arguments, answer="yes", identity=OWNER):
    args = tool.parser().parse_args(["bootstrap", "--profile", "owner", *arguments])
    return tool.apply(args, ask=lambda _: answer, identity=lambda profile: identity, runner=terraform, tool=lambda name: name)


def test_applies_the_plan_it_showed():
    terraform = Terraform(plan("create", "no-op"))
    assert start(terraform) == 0
    assert terraform.names == ["version", "init", "test", "plan", "show", "apply"]
    out = next(a for a in terraform.calls[3][0] if a.startswith("-out=")).removeprefix("-out=")
    assert terraform.calls[-1][0][-1] == out
    assert not Path(out).is_relative_to(tool.REPOSITORY)
    assert not Path(out).parent.exists()


@pytest.mark.parametrize("answer", ["", "y", "apply", "no"])
def test_anything_but_yes_applies_nothing(answer):
    terraform = Terraform(plan("update"))
    assert start(terraform, answer=answer) == 1
    assert "apply" not in terraform.names


@pytest.mark.parametrize("actions", ["delete", "delete+create", "create+delete", "forget"])
def test_a_destroying_plan_needs_the_flag(actions):
    terraform = Terraform(plan(actions))
    with pytest.raises(tool.Refused, match="allow-destroy"):
        start(terraform)
    assert "apply" not in terraform.names
    assert start(Terraform(plan(actions)), "--allow-destroy") == 0


def test_plan_only_and_no_changes_stop():
    for terraform, arguments in ((Terraform(plan("create")), ["--plan-only"]), (Terraform(plan("no-op")), [])):
        assert start(terraform, *arguments) == 0
        assert "apply" not in terraform.names


def test_refuses_the_read_only_identity():
    terraform = Terraform(plan("create"))
    with pytest.raises(tool.Refused, match="claude-ro"):
        start(terraform, identity={"Account": ACCOUNT, "Arn": f"arn:aws:iam::{ACCOUNT}:user/claude-ro"})
    assert terraform.calls == []


def test_a_failed_golden_test_stops_before_the_plan():
    terraform = Terraform(plan("create"), fail="test")
    with pytest.raises(tool.Refused):
        start(terraform)
    assert "plan" not in terraform.names


def test_unmerged_code_and_broken_rules_are_refused(monkeypatch):
    monkeypatch.setattr(tool, "git_problem", lambda reads, out: "not merged")
    with pytest.raises(tool.Refused, match="not merged"):
        start(Terraform(plan("create")))
    assert start(Terraform(plan("create")), "--skip-git-check") == 0
    monkeypatch.setattr(tool.rules, "problems", lambda roles, managed: ["a wildcard"])
    with pytest.raises(tool.Refused, match="a wildcard"):
        start(Terraform(plan("create")), "--skip-git-check")


def test_the_environment_cannot_choose_the_identity_or_the_arguments():
    leftovers = {"Path": "x", "AWS_PROFILE": "other", "AWS_ENDPOINT_URL": "x", "TF_CLI_ARGS": "-auto-approve", "TF_LOG": "TRACE"}
    assert tool.clean_environment(leftovers, "owner") == {"Path": "x", "TF_IN_AUTOMATION": "1", "AWS_PROFILE": "owner"}
    terraform = Terraform(plan("create"))
    start(terraform)
    profiles = {arguments[0]: env.get("AWS_PROFILE") for arguments, env in terraform.calls}
    assert profiles["test"] is None
    assert profiles["plan"] == profiles["apply"] == "owner"


@pytest.mark.parametrize("arguments", [["bootstrap"], ["bootstrap", "--prof", "x"], ["elsewhere", "--profile", "x"]])
def test_the_profile_is_required_and_never_abbreviated(arguments):
    with pytest.raises(SystemExit):
        tool.parser().parse_args(arguments)


def git(**answers):
    values = {"rev-parse --abbrev-ref HEAD": "main", "status": "", "fetch": "", "rev-parse HEAD": "a", "rev-parse origin/main": "a", **answers}
    return lambda *a: values["status" if a[0] == "status" else "fetch" if a[0] == "fetch" else " ".join(a)]


# `git_problem` itself: the fixture above replaces the name in the module, not this reference.
GIT_PROBLEM, BACKEND_PROBLEM = tool.git_problem, tool.backend_problem


@pytest.mark.parametrize("answers", [{"rev-parse --abbrev-ref HEAD": "other"}, {"status": " M x"}, {"rev-parse origin/main": "b"}])
def test_git_state(answers):
    assert GIT_PROBLEM(["x"], git()) is None
    assert GIT_PROBLEM(["x"], git(**answers))


def test_backend_key(tmp_path):
    assert BACKEND_PROBLEM(tmp_path, "bootstrap")
    file = tmp_path / "backend.hcl"
    file.write_text('bucket = "b"\nkey = "project51/brief-11/bootstrap/terraform.tfstate"\n', encoding="utf-8")
    assert BACKEND_PROBLEM(tmp_path, "bootstrap") is None
    assert BACKEND_PROBLEM(tmp_path, "11-lake")


def test_code_that_runs_during_a_plan_is_refused(tmp_path):
    assert tool.module_problems(tool.BRIEF / "bootstrap") == []
    lock = tmp_path / ".terraform.lock.hcl"
    lock.write_text('provider "registry.terraform.io/hashicorp/aws" {\n}\n', encoding="utf-8")
    assert tool.module_problems(tmp_path) == []
    (tmp_path / "x.tf").write_text('data "external" "x" {}\nmodule "m" {\n  source = "git::https://example.com/x"\n}\n', encoding="utf-8")
    assert len(tool.module_problems(tmp_path)) == 2
    lock.write_text('provider "registry.terraform.io/hashicorp/null" {\n}\n', encoding="utf-8")
    assert len(tool.module_problems(tmp_path)) == 3


def test_output_is_masked(monkeypatch, capsys):
    class Done:
        def __init__(self, *args, **kwargs):
            self.stdout = io.StringIO(f"bucket rl-data-raw-{ACCOUNT}-eu-north-1\n")

        def wait(self):
            return 0

    monkeypatch.setattr(tool.subprocess, "Popen", Done)
    assert ACCOUNT in tool.run(["terraform", "plan"], Path("."), {}, Masker(ACCOUNT))
    assert ACCOUNT not in capsys.readouterr().out


def test_an_interrupted_apply_still_shows_what_terraform_says(monkeypatch, capsys):
    class Interrupted:
        def __init__(self, *args, **kwargs):
            self.events = [KeyboardInterrupt(), "Error releasing the state lock\n", ""]
            self.stdout = self

        def readline(self):
            event = self.events.pop(0)
            if isinstance(event, BaseException):
                raise event
            return event

        def wait(self):
            return 1

    monkeypatch.setattr(tool.subprocess, "Popen", Interrupted)
    with pytest.raises(tool.Refused, match="A part may have been applied"):
        tool.run(["terraform", "apply"], Path("."), {}, Masker(ACCOUNT))
    assert "Error releasing the state lock" in capsys.readouterr().out


@pytest.mark.parametrize("name, text", [
    ("override.tf", ""), ("roles_override.tf", ""), ("x.auto.tfvars", ""), ("terraform.tfvars.json", "{}"),
    ("terraform.tfvars", 'held_back_file = "other.yaml"\n'),
])
def test_a_local_file_that_changes_merged_code_is_refused(tmp_path, name, text):
    (tmp_path / name).write_text(text, encoding="utf-8")
    assert tool.variable_problems(tmp_path)


def test_the_values_the_runbook_writes_are_accepted(tmp_path):
    (tmp_path / "terraform.tfvars").write_text("care_schedule_enabled = true\n", encoding="utf-8")
    assert tool.variable_problems(tmp_path) == []
