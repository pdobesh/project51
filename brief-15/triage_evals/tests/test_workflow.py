"""The workflow evals-data.yml: the properties that a required check without AWS needs (docs/lab-settings.md).

The file waits in handover/ until it is copied into the root of the repository. Every copy that exists is checked,
and two copies must be the same.
"""

from __future__ import annotations

import importlib.util
import os
import re
import subprocess
from functools import partial

import pytest
import yaml

from triage_evals import config_hash
from triage_evals.tests.test_git import git_in

NAME = "evals-data"
PLACES = [root / ".github" / "workflows" / f"{NAME}.yml" for root in (config_hash.ROOT / "handover", config_hash.ROOT.parent)]
TEXTS = [path.read_text(encoding="utf-8") for path in PLACES if path.is_file()]
PINNED = {
    "actions/checkout": "3d3c42e5aac5ba805825da76410c181273ba90b1",
    "actions/setup-python": "6d4fd22b20465ccc0f7354476588e8df7c9ca0e0",
}


@pytest.fixture(scope="module")
def workflow():
    assert TEXTS, "there is no evals-data.yml in handover/ or in the root"
    return yaml.safe_load(TEXTS[0])


@pytest.fixture(scope="module")
def job(workflow):
    return workflow["jobs"][NAME]


def runs_of(job):
    return [step["run"] for step in job["steps"] if "run" in step]


def test_the_copies_are_the_same():
    assert len(set(TEXTS)) == 1


def test_the_check_has_one_fixed_name(workflow, job):
    assert workflow["name"] == NAME and list(workflow["jobs"]) == [NAME] and job["name"] == NAME
    assert "strategy" not in job and "if" not in job


def test_it_runs_on_every_pull_request_and_on_main(workflow):
    on = workflow[True]  # YAML 1.1 reads the key `on` as true
    assert on == {"pull_request": None, "push": {"branches": ["main"]}}, "no path filter: a filtered check stays pending"


def test_it_can_only_read_and_has_no_secret(workflow, job):
    assert workflow["permissions"] == {"contents": "read"} and "permissions" not in job
    assert "environment" not in job
    code = "\n".join(line.split(" #")[0] for line in TEXTS[0].splitlines() if not line.lstrip().startswith("#"))
    for word in ("secrets.", "id-token", "role-to-assume", "aws-actions", "vars."):
        assert word not in code, word


def test_the_job_has_the_settings_of_the_lab(workflow, job):
    assert job["runs-on"] == "ubuntu-24.04" and 0 < job["timeout-minutes"] <= 15
    assert job["defaults"]["run"]["working-directory"] == "brief-15"
    assert workflow["concurrency"]["cancel-in-progress"] == "${{ github.event_name == 'pull_request' }}"


def test_the_actions_are_pinned_by_commit(job):
    used = dict(step["uses"].split("@") for step in job["steps"] if "uses" in step)
    assert used == PINNED
    checkout, python = (step["with"] for step in job["steps"] if "uses" in step)
    assert checkout == {"fetch-depth": 0, "persist-credentials": False}
    assert python == {"python-version-file": ".python-version"}


def test_the_packages_are_pinned_by_hash(job):
    installs = [line for run in runs_of(job) for line in run.splitlines() if "pip install" in line]
    assert len(installs) == 1 and "--require-hashes --no-deps -r requirements-ci.txt" in installs[0]
    lock = config_hash.ROOT / "requirements-ci.txt"
    assert lock.is_file() and not re.search(r"^boto(3|core)\b", lock.read_text(encoding="utf-8"), re.MULTILINE)


def test_it_stops_when_it_finds_access_to_aws(job):
    """Before anything of ours runs, and never behind a condition."""
    guards = [i for i, step in enumerate(job["steps"]) if re.search(r"AWS_\[|boto3", step.get("run", ""))]
    ours = [i for i, step in enumerate(job["steps"]) if "triage_evals" in step.get("run", "")]
    assert len(guards) == 2 and max(guards) < min(ours)
    assert all("if" not in job["steps"][i] and "exit" in job["steps"][i]["run"] for i in guards)


def test_an_unknown_scope_means_that_the_replay_runs(job):
    conditions = {step["name"]: step["if"] for step in job["steps"] if "if" in step}
    assert conditions == {
        "evaluation tests": "steps.scope.outputs.relevant != 'false'",
        "replay and gate": "steps.scope.outputs.relevant != 'false'",
        "replay skipped": "steps.scope.outputs.relevant == 'false'",
    }
    assert not any(step.get("continue-on-error") for step in job["steps"])


def test_the_recording_is_checked_on_every_change(job):
    step = next(s for s in job["steps"] if "--recordings-exist" in s.get("run", ""))
    assert "if" not in step and '--base "$BASE_SHA"' in step["run"]


def test_one_step_sets_the_base_for_every_step_that_compares(workflow, job):
    """Not the base of the event: that one can be the `main` of the day when the pull request was opened."""
    steps = job["steps"]
    assert "env" not in workflow and "env" not in job and "base.sha" not in str(workflow)
    assert [i for i, step in enumerate(steps) if "BASE_SHA=" in step.get("run", "")] == [1], "right after the checkout"
    assert "if" not in steps[1] and steps[1]["env"] == {
        "BEFORE": "${{ github.event.before }}", "PULL_REQUEST_HEAD": "${{ github.event.pull_request.head.sha }}"}
    compares = [step for step in steps if "--base" in step.get("run", "")]
    assert len(compares) == 3 and all('--base "$BASE_SHA"' in step["run"] and "env" not in step for step in compares)


@pytest.fixture(scope="module")
def pull_request(tmp_path_factory):
    """The commits around a pull request by name, with the parents that GitHub gives them: `main` has moved on since it was opened."""
    folder = tmp_path_factory.mktemp("pull_request")
    git = partial(git_in, folder)
    git("init", "--quiet")
    tree = git("write-tree")

    def commit(name, *parents):
        commits[name] = git("commit-tree", tree, "-m", name, *(word for parent in parents for word in ("-p", commits[parent])))

    commits = {}
    commit("main, when it was opened")
    commit("main", "main, when it was opened")
    commit("older head", "main, when it was opened")
    commit("head", "older head")
    commit("merge", "main", "head")
    commit("merge of the older head", "main", "older head")
    commit("updated head", "older head", "main")  # the button "Update branch" merges main into the branch
    commit("merge of the updated head", "main", "updated head")
    return folder, commits


def base_sha(job, folder, tmp_path, event, **names) -> tuple[int, str, str]:
    """Runs the step that sets the base as GitHub does. Its exit code, its output and the file GITHUB_ENV."""
    script, written = tmp_path / "step.sh", tmp_path / "github_env"
    script.write_text(next(run for run in runs_of(job) if "BASE_SHA=" in run), encoding="utf-8")
    written.touch()
    env = {"PATH": os.environ["PATH"], "GITHUB_EVENT_NAME": event, "GITHUB_ENV": str(written), "BEFORE": "", "PULL_REQUEST_HEAD": ""} | names
    done = subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", str(script)], cwd=folder, env=env, capture_output=True, text=True)
    return done.returncode, done.stdout, written.read_text(encoding="utf-8")


on_the_runner = pytest.mark.skipif(os.name != "posix", reason="a shell step of the Linux runner")


@on_the_runner
@pytest.mark.parametrize("head", ["head", "updated head"])
def test_a_pull_request_is_compared_with_the_main_it_is_merged_into(job, pull_request, tmp_path, head):
    folder, commits = pull_request
    git_in(folder, "checkout", "--quiet", "--detach", commits["merge" if head == "head" else f"merge of the {head}"])
    assert base_sha(job, folder, tmp_path, "pull_request", PULL_REQUEST_HEAD=commits[head]) == (0, "", f"BASE_SHA={commits['main']}\n")


@on_the_runner
@pytest.mark.parametrize("before", ["a" * 40, "0" * 40], ids=["the commit before", "a new branch"])
def test_a_push_is_compared_with_the_commit_before_it(job, pull_request, tmp_path, before):
    folder, commits = pull_request
    git_in(folder, "checkout", "--quiet", "--detach", commits["main"])
    assert base_sha(job, folder, tmp_path, "push", BEFORE=before) == (0, "", f"BASE_SHA={before}\n")


@on_the_runner
@pytest.mark.parametrize("event, checkout, head", [
    ("pull_request", "head", "head"),  # no merge commit
    ("pull_request", "updated head", "updated head"),  # one, but not the one of GitHub
    ("pull_request", "merge of the older head", "head"),  # the one of an older push
    ("merge_group", "merge", None),
    ("workflow_dispatch", "main", None),
    ("push", "main", None),  # without the commit before it
])
def test_without_the_right_commit_the_job_stops(job, pull_request, tmp_path, event, checkout, head):
    """An empty base would open the exception of rule 1, and a wrong one would compare with something else."""
    folder, commits = pull_request
    git_in(folder, "checkout", "--quiet", "--detach", commits[checkout])
    code, output, written = base_sha(job, folder, tmp_path, event, PULL_REQUEST_HEAD=commits.get(head, ""))
    assert code == 1 and output.startswith("::error::no commit to compare with") and written == ""


@on_the_runner
def test_a_shallow_checkout_stops_too(job, pull_request, tmp_path):
    folder, commits = pull_request
    git_in(folder, "checkout", "--quiet", "--detach", commits["merge"])
    git_in(tmp_path, "clone", "--quiet", "--depth", "1", f"file://{folder}", "shallow")
    code, output, written = base_sha(job, tmp_path / "shallow", tmp_path, "pull_request", PULL_REQUEST_HEAD=commits["head"])
    assert code == 1 and "no commit to compare with" in output and written == ""


def test_no_expression_of_github_is_pasted_into_a_script(job):
    assert not any("${{" in run for run in runs_of(job))


def test_every_module_and_folder_the_job_calls_exists(job):
    called = set(re.findall(r"python -m (triage_evals\.\w+)", "\n".join(runs_of(job))))
    assert called == {"triage_evals.gate", "triage_evals.changed"}
    assert all(importlib.util.find_spec(name) for name in called)
    assert (config_hash.ROOT / "triage_evals" / "tests").is_dir()


def test_every_option_the_job_uses_exists(job):
    from triage_evals import changed, gate

    for module in (gate, changed):
        used = {option for run in runs_of(job) for line in run.splitlines() if module.__name__ in line for option in re.findall(r"--[a-z-]+", line)}
        source = (config_hash.ROOT / "triage_evals" / f"{module.__name__.split('.')[1]}.py").read_text(encoding="utf-8")
        assert used and all(f'add_argument("{option}"' in source for option in used), used
