"""tools/plan_store.py against a fake S3 (a dict)."""

from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools import plan_store

ACCOUNT = "111122223333"
PLAN = b"a saved plan"
SHA = hashlib.sha256(PLAN).hexdigest()
KEY = f"project51/plans/11-lake/{SHA}-77-2.tfplan"


@pytest.fixture
def s3(monkeypatch):
    objects = {}

    def aws(command, **_):
        operation, options = command[2], dict(zip(command[3:7:2], command[4:8:2], strict=True))
        assert options["--bucket"] == f"tfstate-{ACCOUNT}-eu-north-1"
        key = options["--key"]
        if operation == "put-object":
            objects[key] = Path(command[command.index("--body") + 1]).read_bytes()
        elif key not in objects:
            return SimpleNamespace(returncode=254, stderr=f"AccessDenied for arn:aws:sts::{ACCOUNT}:assumed-role/x")
        elif operation == "get-object":
            Path(command[-1]).write_bytes(objects[key])
        else:
            del objects[key]
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(plan_store.subprocess, "run", aws)
    return objects


@pytest.fixture
def env(tmp_path):
    return {"MASK_ACCOUNT_ID": ACCOUNT, "GITHUB_RUN_ID": "77", "GITHUB_RUN_ATTEMPT": "2", "GITHUB_OUTPUT": str(tmp_path / "output")}


def get(env, out, stack="11-lake", key=KEY, sha=SHA):
    return plan_store.main(["get", "--stack", stack, "--key", key, "--sha256", sha, "--out", str(out)], env)


def test_the_way_of_a_plan(s3, env, tmp_path):
    (tmp_path / "tfplan").write_bytes(PLAN)
    assert plan_store.main(["put", "--stack", "11-lake", "--plan", str(tmp_path / "tfplan")], env) == 0
    assert s3 == {KEY: PLAN}
    assert Path(env["GITHUB_OUTPUT"]).read_text() == f"plan_key={KEY}\nplan_sha256={SHA}\n"
    assert get(env, tmp_path / "out") == 0 and (tmp_path / "out").read_bytes() == PLAN
    assert plan_store.main(["delete", "--stack", "11-lake", "--key", KEY], env) == 0 and s3 == {}


def test_a_changed_plan_is_not_applied(s3, env, tmp_path, capsys):
    s3[KEY] = b"another plan"
    assert get(env, tmp_path / "out") == 1
    assert not (tmp_path / "out").exists() and "nothing is applied" in capsys.readouterr().err


@pytest.mark.parametrize("change", [
    {"stack": "12-ingest"},  # the plan of another stack
    {"key": KEY.replace("plans", "brief-11")},
    {"key": KEY + "/../x"},
    {"sha": "0" * 64},
    {"sha": ""},
])
def test_a_key_that_does_not_belong_is_refused(s3, env, tmp_path, change):
    s3[KEY] = PLAN
    assert get(env, tmp_path / "out", **change) == 1 and not (tmp_path / "out").exists()


def test_errors_are_masked(s3, env, tmp_path, capsys):
    assert get(env, tmp_path / "out") == 1
    error = capsys.readouterr().err
    assert "AccessDenied" in error and ACCOUNT not in error


def test_an_empty_plan_and_a_missing_account(s3, env, tmp_path):
    (tmp_path / "tfplan").write_bytes(b"")
    assert plan_store.main(["put", "--stack", "11-lake", "--plan", str(tmp_path / "tfplan")], env) == 1
    (tmp_path / "tfplan").write_bytes(PLAN)
    assert plan_store.main(["put", "--stack", "11-lake", "--plan", str(tmp_path / "tfplan")], env | {"MASK_ACCOUNT_ID": ""}) == 1
    assert s3 == {}
