"""tools/check_workflows.py: the workflows keep the rules, and every broken rule is noticed."""

from __future__ import annotations

import copy
import json
import os
import re
import subprocess
import sys

import pytest
import yaml

from tests.root_files import DRAFTS, ROOT, root_file
from tools import check_workflows

FILES = ["ci.yml", "terraform.yml", "dbt-pr.yml", "dbt-deploy.yml", "kb-release.yml"]
TEXT = {name: root_file(f".github/workflows/{name}").read_text(encoding="utf-8") for name in FILES}


@pytest.fixture
def root(tmp_path):
    """A repository in which both ADRs are accepted."""
    for rule in check_workflows.JOBS:
        path = tmp_path / rule.adr
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as file:
            file.write(f"Status: **accepted**\n{rule.file} {rule.role}\n")
    return tmp_path


@pytest.mark.parametrize("name", FILES)
def test_the_workflows_keep_the_rules(name, root):
    assert check_workflows.check(name, TEXT[name], root) == []


def broken(name: str, change, root) -> str:
    # Through JSON, so that a change of one job does not reach the others through a YAML anchor.
    workflow = json.loads(json.dumps({"on" if key is True else key: value for key, value in yaml.safe_load(TEXT[name]).items()}))
    before = copy.deepcopy(workflow)
    change(workflow)
    assert workflow != before
    return "\n".join(check_workflows.check(name, yaml.safe_dump(workflow, sort_keys=False), root))


def job(workflow, name):
    return workflow["jobs"][name]


@pytest.mark.parametrize(("name", "change", "message"), [
    ("ci.yml", lambda w: w.update(name="terraform"), "the name is"),
    ("ci.yml", lambda w: w["on"].update(pull_request_target=None), "only the triggers"),
    ("ci.yml", lambda w: w["on"].update(pull_request={"paths": ["brief-11/**"]}), "without a filter"),
    ("ci.yml", lambda w: w["on"].pop("pull_request"), "without a filter"),
    ("ci.yml", lambda w: w["on"].update(push={"branches": ["**"]}), "limited to main"),
    ("ci.yml", lambda w: w.update(permissions="write-all"), "at the top"),
    ("ci.yml", lambda w: w.pop("concurrency"), "concurrency is missing"),
    ("ci.yml", lambda w: w["concurrency"].update({"cancel-in-progress": True}), "may be cancelled"),
    ("ci.yml", lambda w: job(w, "ci").pop("if"), "skipped check as passed"),
    ("ci.yml", lambda w: job(w, "ci")["needs"].remove("secrets"), "needs every other job"),
    ("ci.yml", lambda w: job(w, "ci").update(name="summary"), "with the name ci"),
    ("ci.yml", lambda w: job(w, "ci").update(strategy={"matrix": {"x": [1]}}), "without a matrix"),
    ("ci.yml", lambda w: job(w, "brief-12").update({"if": "false"}), "every check always runs"),
    ("ci.yml", lambda w: job(w, "stacks")["steps"].pop(0), "the first step has to fail"),
    ("ci.yml", lambda w: job(w, "stacks").update(permissions={"contents": "read", "id-token": "write"}), "no accepted ADR names this job"),
    ("ci.yml", lambda w: job(w, "stacks").update(environment="data"), "no environment"),
    ("ci.yml", lambda w: job(w, "stacks")["steps"][1].update(env={"X": "${{ secrets.X }}"}), "gets no secret"),
    ("ci.yml", lambda w: job(w, "stacks").pop("timeout-minutes"), "timeout-minutes"),
    ("ci.yml", lambda w: job(w, "stacks").update({"runs-on": "self-hosted"}), "ubuntu-24.04"),
    ("ci.yml", lambda w: job(w, "stacks")["steps"][-1].update({"continue-on-error": True}), "a failure counts"),
    ("ci.yml", lambda w: job(w, "stacks")["steps"][1].update(uses="actions/checkout@v7"), "pinned actions"),
    ("ci.yml", lambda w: job(w, "stacks")["steps"][1].pop("with"), "persist-credentials"),
    ("ci.yml", lambda w: job(w, "stacks")["steps"][-1].update(run="echo ${{ github.head_ref }}"), "no ${{ }} in a script"),
    ("ci.yml", lambda w: job(w, "stacks")["steps"][-1].update(run="pip install boto3"), "--require-hashes"),
    ("terraform.yml", lambda w: w["on"].update(workflow_call=None), "only the triggers"),
    ("terraform.yml", lambda w: job(w, "plan-11-lake").update({"if": "true"}), "from a fork"),
    ("terraform.yml", lambda w: job(w, "plan-11-lake").update({"if": f"{check_workflows.NOT_A_FORK} || true"}), "from a fork"),
    ("terraform.yml", lambda w: job(w, "apply-11-lake").pop("environment"), "the environment is data"),
    ("terraform.yml", lambda w: job(w, "apply-11-lake").update({"if": "needs.plan-11-lake.outputs.changes == 'true'"}), "main only"),
    ("terraform.yml", lambda w: job(w, "apply-11-lake").update({"if": f"{check_workflows.MAIN} || true"}), "main only"),
    ("terraform.yml", lambda w: job(w, "plan-11-lake")["steps"][4].update(run="bash tools/oidc_env.sh rl-data-ci-apply"), "takes the role rl-data-ci-plan"),
    ("terraform.yml", lambda w: job(w, "plan-11-lake")["steps"].insert(0, job(w, "plan-11-lake")["steps"].pop(4)), "before the role"),
    ("terraform.yml", lambda w: job(w, "plan-11-lake")["steps"][5].update(run="terraform init"), "only inside a reviewed script"),
    ("terraform.yml", lambda w: job(w, "plan-11-lake")["steps"][5].update(env={"A": "${{ secrets.ACCOUNT_ID }}"}), "the only secret"),
    ("terraform.yml", lambda w: job(w, "plan-11-lake")["steps"][5].update(env={"T": "${{ github.token }}"}), "only to tools.pr_comment"),
    ("terraform.yml", lambda w: job(w, "plan-11-lake").update(env={"A": "${{ secrets.ACCOUNT_ID }}"}), "only to the step"),
    ("terraform.yml", lambda w: job(w, "stacks").update(permissions={"id-token": "write"}), "no accepted ADR"),
    ("terraform.yml", lambda w: job(w, "apply-11-lake")["permissions"].update(contents="write"), "the permissions are exactly"),
    ("dbt-pr.yml", lambda w: job(w, "cleanup").update({"if": "github.event.action == 'closed'"}), "from a fork"),
    ("dbt-pr.yml", lambda w: job(w, "cleanup")["steps"][-1].update(run='bash ci/dbt_pr.sh cleanup "$PULL_REQUEST"'), "through tools/mask.py"),
    ("dbt-pr.yml", lambda w: job(w, "build")["steps"][-1].update(run="python tools/parity.py --number 1 --pipeline"), "through tools/mask.py"),
    ("dbt-deploy.yml", lambda w: job(w, "build")["steps"].insert(0, {"run": "set -ex\nls"}), "no trace"),
    ("dbt-deploy.yml", lambda w: w.update(env={"X": "${{ vars.BUCKET }}"}), "no repository variables"),
])
def test_a_broken_rule_is_noticed(name, change, message, root):
    assert message in broken(name, change, root)


def test_an_adr_that_is_missing_or_only_proposed(tmp_path, root):
    assert "does not exist" in "\n".join(check_workflows.check("terraform.yml", TEXT["terraform.yml"], tmp_path / "empty"))
    path = root / check_workflows.ADR_CI
    path.write_text(path.read_text(encoding="utf-8").replace("accepted", "proposed"), encoding="utf-8")
    assert "is not accepted" in "\n".join(check_workflows.check("terraform.yml", TEXT["terraform.yml"], root))


def test_a_name_belongs_to_one_file(tmp_path, root):
    for name in ("ci.yml", "copy.yml"):
        (tmp_path / "w").mkdir(exist_ok=True)
        (tmp_path / "w" / name).write_text(TEXT["ci.yml"], encoding="utf-8")
    found, count = check_workflows.check_folders([tmp_path / "w"], root)
    assert count == 2 and found == ["ci.yml, copy.yml: the name brief-11-ci belongs to one file"]


def test_a_key_given_twice(root):
    assert "given twice" in check_workflows.check("ci.yml", TEXT["ci.yml"] + "\njobs: {}\n", root)[0]


def test_the_pins_are_those_of_the_lab_settings():
    text = (ROOT / "docs" / "lab-settings.md").read_text(encoding="utf-8")
    assert set(re.findall(r"`((?:actions|hashicorp)/[\w-]+@[0-9a-f]{40})`", text)) == check_workflows.ACTIONS


def test_the_table_agrees_with_the_trust_of_the_roles():
    """Role, environment, file and name of the workflow, as brief-NN/bootstrap/roles.yaml hands them to AWS."""
    names = {name: yaml.safe_load(text)["name"] for name, text in TEXT.items()}
    trusted = {}
    for brief in (11, 13, 15):
        roles = yaml.safe_load((ROOT / f"brief-{brief}/bootstrap/roles.yaml").read_text(encoding="utf-8"))["roles"]
        for role, content in roles.items():
            entries = content["trust"] if isinstance(content["trust"], list) else [content["trust"]]
            for entry in (entry["github"] for entry in entries if "github" in entry):
                trusted.setdefault(role, set()).add((entry.get("workflow_file"), entry.get("workflow"), entry.get("environment")))
    for rule in check_workflows.JOBS:
        entries = trusted[rule.role]
        if rule.environment:
            assert entries == {(rule.file, None, rule.environment)}
        else:
            assert (None, names[rule.file], None) in entries


@pytest.mark.parametrize(("triggers", "refused"), [
    ("{workflow_dispatch: {}}", False),
    ("{workflow_dispatch: {}, push: {branches: [main]}}", True),
    ("{pull_request: {}}", True),
])
def test_the_approved_action_is_started_by_hand_only(triggers, refused):
    text = f"name: brief-15-data-action\non: {triggers}\njobs: {{}}\n"
    assert any("by hand only" in problem for problem in check_workflows.check("data-action.yml", text)) is refused


def test_one_stack_at_a_time_and_only_13_kb_runs_after_a_rejected_one():
    jobs = yaml.safe_load(TEXT["terraform.yml"])["jobs"]
    assert {name: value["needs"] for name, value in jobs.items() if name.startswith("plan-")} == {
        "plan-11-lake": "stacks",
        "plan-12-ingest": ["stacks", "apply-11-lake"],
        "plan-13-kb": ["stacks", "apply-12-ingest"],
        "plan-14-serve": ["stacks", "apply-12-ingest", "apply-13-kb"],
        "plan-15-triage": ["stacks", "apply-14-serve"],
        "plan-15-action": ["stacks", "apply-15-triage"],
    }
    conditions = {name: " ".join(value["if"].split()).split(" && ") for name, value in jobs.items() if name != "stacks"}
    assert all("!cancelled()" in parts for parts in conditions.values())
    assert {name for name, parts in conditions.items() if "!failure()" not in parts} == {"plan-13-kb", "apply-13-kb"}
    assert "needs.stacks.result == 'success'" in conditions["plan-13-kb"]
    assert "needs.plan-13-kb.result == 'success'" in conditions["apply-13-kb"]


def test_the_allowed_roles_of_oidc_env():
    text = root_file("tools/oidc_env.sh").read_text(encoding="utf-8")
    allowed = re.search(r'^readonly ROLES="(.*)"$', text, re.MULTILINE).group(1).split()
    assert set(allowed) == {rule.role for rule in check_workflows.JOBS}


def test_a_proposal_equals_the_file_in_the_root():
    for draft in (path for path in DRAFTS.rglob("*") if path.suffix in (".yml", ".sh", ".py")):
        copy_in_root = ROOT / draft.relative_to(DRAFTS)
        assert not copy_in_root.is_file() or copy_in_root.read_bytes() == draft.read_bytes(), draft.name


def base_step(job):
    return next(s for s in yaml.safe_load(TEXT["ci.yml"])["jobs"][job]["steps"] if s.get("name") == "the commit to compare with")


def test_the_contract_jobs_compare_with_the_commit_before():
    jobs = yaml.safe_load(TEXT["ci.yml"])["jobs"]
    for name in ("contracts-12", "contracts-14"):
        steps = jobs[name]["steps"]
        assert "env" not in jobs[name]
        assert base_step(name)["env"] == {
            "BEFORE": "${{ github.event.before }}",
            "PULL_REQUEST_HEAD": "${{ github.event.pull_request.head.sha }}",
        }
        assert steps[1]["with"]["fetch-depth"] == 0 and steps[-2] == base_step(name)
        assert steps[-1]["run"] == f"bash brief-{name[-2:]}/ci/contracts.sh"
        assert name in jobs["ci"]["needs"]


def run_base_step(folder, **env):
    (folder / "env").write_text("")
    env = {"PATH": os.environ["PATH"], "GITHUB_ENV": str(folder / "env"), **env}
    result = subprocess.run(["bash", "-e", "-c", base_step("contracts-14")["run"]], env=env, cwd=folder)
    return result.returncode, (folder / "env").read_text()


@pytest.mark.skipif(os.name != "posix", reason="a shell step of the Linux runner")
@pytest.mark.parametrize(
    ("before", "expected"),
    [("0" * 40, (0, "BASE=\n")), ("0" * 39 + "a", (0, "BASE=" + "0" * 39 + "a\n")), ("", (1, ""))],
)
def test_a_push_compares_with_the_commit_before(tmp_path, before, expected):
    assert run_base_step(tmp_path, GITHUB_EVENT_NAME="push", BEFORE=before) == expected


@pytest.mark.skipif(os.name != "posix", reason="a shell step of the Linux runner")
def test_a_pull_request_compares_with_the_newest_main(tmp_path):
    def git(*args):
        command = ["git", "-c", "user.name=test", "-c", "user.email=test@example.com", *args]
        return subprocess.run(command, cwd=tmp_path, check=True, capture_output=True, text=True).stdout.strip()

    git("init", "-q", "-b", "main")
    git("commit", "-q", "--allow-empty", "-m", "first")
    git("switch", "-q", "-c", "topic")
    git("commit", "-q", "--allow-empty", "-m", "of the pull request")
    head = git("rev-parse", "HEAD")
    git("switch", "-q", "main")
    git("commit", "-q", "--allow-empty", "-m", "merged by others")
    newest = git("rev-parse", "HEAD")
    git("merge", "-q", "--no-ff", "-m", "the merge commit of GitHub", "topic")

    event = {"GITHUB_EVENT_NAME": "pull_request", "BEFORE": ""}
    assert run_base_step(tmp_path, PULL_REQUEST_HEAD=head, **event) == (0, f"BASE={newest}\n")
    assert run_base_step(tmp_path, PULL_REQUEST_HEAD=newest, **event) == (1, "")


def summary(results: dict) -> int:
    script = yaml.safe_load(TEXT["ci.yml"])["jobs"]["ci"]["steps"][-1]["run"]
    code = script.split("<<'PY'\n")[1].rsplit("PY", 1)[0]
    needs = json.dumps({name: {"result": result, "outputs": {}} for name, result in results.items()})
    return subprocess.run([sys.executable, "-c", code], env={"NEEDS": needs, "SYSTEMROOT": "C:\\Windows"}, capture_output=True).returncode


@pytest.mark.parametrize("bad", ["failure", "cancelled", "skipped"])
def test_the_summary_job(bad):
    assert summary({"brief-11": "success", "stacks": "success"}) == 0
    assert summary({"brief-11": "success", "stacks": bad}) == 1
    assert summary({}) == 1
