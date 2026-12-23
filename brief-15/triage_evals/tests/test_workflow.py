"""The workflow evals-data.yml: the properties that a required check without AWS needs (docs/lab-settings.md).

The file waits in handover/ until it is copied into the root of the repository. Every copy that exists is checked,
and two copies must be the same.
"""

from __future__ import annotations

import importlib.util
import re

import pytest
import yaml

from triage_evals import config_hash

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
