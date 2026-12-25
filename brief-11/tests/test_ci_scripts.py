"""The shell scripts of the workflows, with fake `aws`, `terraform`, `dbt` and `curl`. Linux only, like the runner."""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from tests.root_files import BRIEF, ROOT, root_file

pytestmark = pytest.mark.skipif(os.name != "posix", reason="shell scripts of the Linux runner")

ACCOUNT = "111122223333"
CI = BRIEF / "ci"


@pytest.fixture
def shell(tmp_path):
    """Runs a script with fake programs. `calls` holds their command lines."""
    programs = tmp_path / "bin"
    programs.mkdir()
    (programs / "python").symlink_to(sys.executable)

    class Shell:
        folder = tmp_path
        output = tmp_path / "output"
        env = {
            "PATH": f"{programs}:/usr/bin:/bin", "HOME": str(tmp_path), "RUNNER_TEMP": str(tmp_path), "GITHUB_OUTPUT": str(tmp_path / "output"),
            "GITHUB_ENV": str(tmp_path / "env"), "GITHUB_RUN_ID": "77", "GITHUB_RUN_ATTEMPT": "2", "GITHUB_SHA": "a" * 40, "CALLS": str(tmp_path / "calls"),
        }

        def fake(self, name: str, body: str) -> None:
            path = programs / name
            path.write_text(f'#!/usr/bin/env bash\necho "{name} $*" >> "$CALLS"\n{body}\n')
            path.chmod(0o755)

        def run(self, script: Path, *arguments: str, **env: str):
            return subprocess.run(["bash", str(script), *arguments], env=self.env | env, capture_output=True, text=True, timeout=60, check=False)

        @property
        def calls(self) -> list[str]:
            path = tmp_path / "calls"
            return path.read_text().splitlines() if path.is_file() else []

    return Shell()


@pytest.mark.parametrize("script", [*sorted(CI.glob("*.sh")), root_file("tools/oidc_env.sh")], ids=lambda path: path.name)
def test_the_syntax(script):
    assert subprocess.run(["bash", "-n", str(script)], check=False).returncode == 0
    assert b"\r" not in script.read_bytes()
    if shutil.which("shellcheck"):
        assert subprocess.run(["shellcheck", "-x", str(script)], cwd=BRIEF, check=False).returncode == 0


# --- stacks.sh ----------------------------------------------------------------------------------------------------

TERRAFORM = """case "$*" in
  *" test "*) echo "Success! ${PASSED:-3} passed, 0 failed." ;;
  *" plan "*) echo "bucket of 111122223333"; exit "${PLAN_CODE:-0}" ;;
esac"""


def stack(root: Path, folder: str) -> None:
    (root / folder / "tests").mkdir(parents=True)
    (root / folder / "providers.tf").write_text('terraform {\n  backend "s3" {}\n}\n')
    (root / folder / "tests" / "a.tftest.hcl").write_text("")


@pytest.fixture
def repository(shell, tmp_path):
    root = tmp_path / "repository"
    stack(root, "brief-11/infra/11-lake")
    stack(root, "brief-13/infra/13-kb")
    (root / "brief-13" / "tools").mkdir()
    (root / "brief-13" / "tools" / "package_lambda.py").write_text(
        "import os\nopen(os.environ['CALLS'], 'a').write('package 13\\n')\n")
    shell.env["STACKS_ROOT"] = str(root)
    shell.fake("terraform", TERRAFORM)
    return root


def test_every_existing_stack_is_packaged_and_checked(shell, repository):
    done = shell.run(CI / "stacks.sh", "check")
    assert done.returncode == 0, done.stderr
    calls = [call.replace(str(repository), "") for call in shell.calls]
    kb = [call for call in calls if "13" in call and " fmt " not in call]
    assert kb[0] == "package 13"
    assert [call.split()[2] for call in kb[1:]] == ["init", "validate", "test"]
    assert "-backend=false" in kb[1] and "-lockfile=readonly" in kb[1]
    assert sum(" test " in call for call in calls) == 2
    assert any(call.startswith("terraform fmt -check -recursive") and call.endswith("brief-13/infra") for call in calls)


def test_the_list_holds_only_what_exists_and_is_deployed(shell, repository):
    stack(repository, "brief-14/infra/14-governance")
    assert json.loads(shell.run(CI / "stacks.sh", "deployed").stdout) == ["11-lake", "13-kb"]


@pytest.mark.parametrize(("change", "env", "message"), [
    (lambda root: stack(root, "brief-13/infra/99-new"), {}, "not in the table"),
    (lambda root: (root / "brief-13/infra/13-kb/tests/a.tftest.hcl").unlink(), {}, "has no tests"),
    (lambda root: (root / "brief-13/tools/package_lambda.py").write_text("raise SystemExit(2)"), {}, ""),
    (lambda root: None, {"PASSED": "0"}, "no test passed"),
    (lambda root: None, {"AWS_REGION": "eu-north-1"}, "must not have access"),
    (lambda root: None, {"ACTIONS_ID_TOKEN_REQUEST_URL": "x"}, "must not have access"),
])
def test_the_check_fails(shell, repository, change, env, message):
    change(repository)
    done = shell.run(CI / "stacks.sh", "check", **env)
    assert done.returncode != 0 and message in done.stderr


def test_the_table_lists_every_stack_of_this_repository(shell):
    text = (CI / "stacks.sh").read_text()
    for file in ROOT.glob("brief-1*/infra/*/providers.tf"):
        assert str(file.parent.relative_to(ROOT)) in text


@pytest.mark.parametrize(("code", "expected"), [("0", "changes=false\n"), ("2", "changes=true\n"), ("1", None)])
def test_a_plan(shell, repository, code, expected):
    done = shell.run(CI / "stacks.sh", "plan", "11-lake", PLAN_CODE=code)
    assert (done.returncode == 0) == (expected is not None)
    assert (shell.output.read_text() if shell.output.is_file() else None) == expected
    assert ACCOUNT not in done.stdout + done.stderr and ACCOUNT in (shell.folder / "tf.log").read_text()


def test_the_backend(shell, repository):
    assert shell.run(CI / "stacks.sh", "init", "13-kb", MASK_ACCOUNT_ID=ACCOUNT).returncode == 0
    assert f"bucket=tfstate-{ACCOUNT}-eu-north-1" in shell.calls[-1]
    assert "key=project51/brief-13/13-kb/terraform.tfstate" in shell.calls[-1] and "use_lockfile=true" in shell.calls[-1]


@pytest.mark.parametrize("name", ["bootstrap", "14-governance", "12-ingest", "x", ""])
def test_no_plan_for_what_the_pipeline_does_not_deploy(shell, repository, name):
    stack(repository, "brief-11/bootstrap")
    stack(repository, "brief-14/infra/14-governance")
    assert shell.run(CI / "stacks.sh", "plan", name).returncode != 0 and shell.calls == []


def test_no_package_after_the_role(shell, repository):
    assert shell.run(CI / "stacks.sh", "prepare", "13-kb", AWS_REGION="eu-north-1").returncode != 0
    assert shell.calls == []


# --- oidc_env.sh --------------------------------------------------------------------------------------------------

CLAIMS = {"sub": "repo:x:pull_request", "aud": "sts.amazonaws.com", "jti": "unique-token-id"}
TOKEN = "e30." + base64.urlsafe_b64encode(json.dumps(CLAIMS).encode()).decode().rstrip("=") + ".c2lnbmF0dXJl"
SESSION = {"Credentials": {"AccessKeyId": "example-key-id", "SecretAccessKey": "example-secret", "SessionToken": "example-session"}}


@pytest.fixture
def oidc(shell):
    shell.fake("curl", f"""cat > /dev/null
while [ "$1" != -o ]; do shift; done
echo '{json.dumps({"value": TOKEN})}' > "$2" """)
    shell.fake("aws", f"""if [ -n "${{REFUSE:-}}" ]; then echo "AccessDenied: arn:aws:iam::{ACCOUNT}:role/x" >&2; exit 254; fi
echo '{json.dumps(SESSION)}'""")
    shell.env |= {"ACCOUNT_ID": ACCOUNT, "ACTIONS_ID_TOKEN_REQUEST_URL": "https://token.example/?x=1", "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "request-token"}
    return shell


def test_a_role_is_assumed_and_nothing_private_is_printed(oidc):
    done = oidc.run(root_file("tools/oidc_env.sh"), "rl-data-ci-index")
    assert done.returncode == 0, done.stderr
    shown = "\n".join(line for line in (done.stdout + done.stderr).splitlines() if not line.startswith("::add-mask::"))
    for private in (ACCOUNT, TOKEN, "example-secret", "example-session", "request-token", "unique-token-id"):
        assert private not in shown
    assert {f"::add-mask::{value}" for value in (TOKEN, "example-secret", "example-session")} <= set(done.stdout.splitlines())
    assert "sub = repo:x:pull_request" in shown
    environment = (oidc.folder / "env").read_text()
    assert "example-secret" not in environment and f"MASK_ACCOUNT_ID={ACCOUNT}\n" in environment
    file = oidc.folder / "oidc" / "credentials"
    assert "aws_session_token = example-session" in file.read_text() and stat.S_IMODE(file.stat().st_mode) == 0o600
    assert [path.name for path in file.parent.iterdir()] == ["credentials"]
    call = next(call for call in oidc.calls if call.startswith("aws"))
    assert f"arn:aws:iam::{ACCOUNT}:role/rl/data/rl-data-ci-index" in call and "--duration-seconds 3600" in call
    assert "request-token" not in "\n".join(oidc.calls)


@pytest.mark.parametrize("arguments", [["rl-data-operator"], ["rl-data-ci-"], ["rl-data-ci-plan rl-data-ci-pr"], ["rl-data-ci-plan", "x"], []])
def test_any_other_role_is_refused(oidc, arguments):
    assert oidc.run(root_file("tools/oidc_env.sh"), *arguments).returncode == 2 and oidc.calls == []


@pytest.mark.parametrize("env", [
    {"ACCOUNT_ID": "12345"}, {"ACCOUNT_ID": ""}, {"ACTIONS_ID_TOKEN_REQUEST_URL": ""}, {"AWS_PROFILE": "someone"}, {"GITHUB_RUN_ID": "1;ls"}])
def test_a_wrong_job_is_refused(oidc, env):
    done = oidc.run(root_file("tools/oidc_env.sh"), "rl-data-ci-plan", **env)
    assert done.returncode == 1 and oidc.calls == [] and "12345" not in done.stderr


def test_a_refused_role(oidc):
    done = oidc.run(root_file("tools/oidc_env.sh"), "rl-data-ci-plan", REFUSE="1")
    assert done.returncode == 1 and "AccessDenied" in done.stderr and ACCOUNT not in done.stderr
    assert not (oidc.folder / "env").exists()


# --- dbt ----------------------------------------------------------------------------------------------------------


@pytest.fixture
def brief(shell, tmp_path):
    """A copy of ci/ with an empty dbt project, so that nothing is written into this one."""
    root = tmp_path / "work"
    shutil.copytree(CI, root / "brief-11" / "ci")
    for folder in ("brief-11/dbt", "brief-11/fixtures/raw", "brief-12/tools", "brief-12/ops/migrations", "brief-14/tools"):
        (root / folder).mkdir(parents=True)
    log = "import os, sys\nopen(os.environ['CALLS'], 'a').write('{} ' + ' '.join(sys.argv[1:]) + '\\n')\n"
    (root / "brief-12/tools/migrate.py").write_text(log.format("migrate"))
    (root / "brief-14/tools/serve_release.py").write_text(log.format("serve_release"))
    shell.env |= {"MASK_ACCOUNT_ID": ACCOUNT, "NOT_DEPLOYED": ""}
    shell.fake("dbt", """[ -d ../ci ] && [ "$DBT_PROFILES_DIR" = . ] || exit 9 # dbt/README.md: run it in dbt/
mkdir -p "$DBT_TARGET_PATH"
echo '{"metadata": {"invocation_id": "1-2-3"}}' > "$DBT_TARGET_PATH/run_results.json"
echo "$1" > "$DBT_TARGET_PATH/manifest.json"
exit "${DBT_CODE:-0}" """)
    return root / "brief-11"


AWS = """error() { echo "An error occurred ($1) when calling the X operation: no" >&2; exit 254; }
case "$*" in
  "s3api get-object"*) if [ -n "${MANIFEST_ERROR:-}" ]; then error "$MANIFEST_ERROR"; fi; echo '{}' > "${@: -1}" ;;
  "glue get-table"*) echo '{"Table": {"Name": "events", "DatabaseName": "rl_raw", "CatalogId": "x", "TableType": "EXTERNAL_TABLE", "Parameters": {}, "PartitionKeys": [], "StorageDescriptor": {"Location": "s3://old/", "Columns": []}}}' ;;
  "glue delete-table"* | "glue delete-database"*) error EntityNotFoundException ;;
  "glue get-database"*) if [ -n "${DATABASE_ERROR:-}" ]; then error "$DATABASE_ERROR"; fi; echo '{}' ;;
  "s3api list-objects-v2"*) echo "${LEFT:-0}" ;;
esac"""


def dbt_calls(shell) -> list[str]:
    return [call for call in shell.calls if call.startswith("dbt")]


def test_a_slim_build(shell, brief):
    shell.fake("aws", AWS)
    done = shell.run(brief / "ci/dbt_pr.sh", "build", "7")
    assert done.returncode == 0, done.stderr
    [call] = dbt_calls(shell)
    assert "--select state:modified+ --exclude tag:volume tag:release --defer --favor-state" in call and "{scratch_schema: rl_pr_7}" in call
    assert shell.output.read_text() == "mode=slim\n"


def test_the_first_pull_request_has_no_manifest(shell, brief):
    shell.fake("aws", AWS)
    done = shell.run(brief / "ci/dbt_pr.sh", "build", "7", MANIFEST_ERROR="NoSuchKey")
    assert done.returncode == 0, done.stderr
    [call] = dbt_calls(shell)
    assert "--defer" not in call and "raw_schema: rl_pr_7" in call and "--exclude source:rl_ops+ path:models/serve tag:release" in call
    table = json.loads((brief / "build/pr-raw-table.json").read_text())
    assert table["StorageDescriptor"]["Location"] == f"s3://rl-data-lake-{ACCOUNT}-eu-north-1/pr/7/raw/"
    assert "DatabaseName" not in table and "CatalogId" not in table
    assert shell.output.read_text() == "mode=full\n"


def test_a_missing_right_is_not_a_missing_manifest(shell, brief):
    shell.fake("aws", AWS)
    assert shell.run(brief / "ci/dbt_pr.sh", "build", "7", MANIFEST_ERROR="AccessDenied").returncode != 0
    assert dbt_calls(shell) == [] and not shell.output.exists()


def test_a_failed_build_fails(shell, brief):
    shell.fake("aws", AWS)
    assert shell.run(brief / "ci/dbt_pr.sh", "build", "7", DBT_CODE="1").returncode != 0


def test_the_cleanup(shell, brief):
    shell.fake("aws", AWS)
    done = shell.run(brief / "ci/dbt_pr.sh", "cleanup", "7", DATABASE_ERROR="EntityNotFoundException")
    assert done.returncode == 0, done.stderr
    assert any(call.startswith(f"aws s3 rm s3://rl-data-lake-{ACCOUNT}-eu-north-1/pr/7/ --recursive") for call in shell.calls)
    assert [call.split()[-1] for call in shell.calls if "delete-database" in call] == ["rl_pr_7", "rl_pr_7_parity"]
    for left in ({}, {"DATABASE_ERROR": "AccessDeniedException"}, {"DATABASE_ERROR": "EntityNotFoundException", "LEFT": "1"}):
        assert shell.run(brief / "ci/dbt_pr.sh", "cleanup", "7", **left).returncode != 0


@pytest.mark.parametrize("number", ["", "0", "7/", "../7", "7 8", "x"])
def test_a_wrong_pull_request_number(shell, brief, number):
    shell.fake("aws", AWS)
    assert shell.run(brief / "ci/dbt_pr.sh", "cleanup", number).returncode != 0 and shell.calls == []


def test_the_docs_page(shell, brief):
    (shell.folder / "bin" / "python").unlink()  # a symlink: fake() would write into the interpreter
    shell.fake("python", '[ "$1" != - ] || cat > /dev/null')
    shell.fake("dbt", """[ "$1" = docs ] || exit 0
mkdir -p "$DBT_TARGET_PATH"
echo "{\\"root_path\\": \\"$PWD\\"}" > "$DBT_TARGET_PATH/static_index.html" """)
    done = shell.run(brief / "ci/offline.sh", "--no-install")
    assert done.returncode == 0, done.stderr
    calls = dbt_calls(shell)
    assert [call.split()[1] for call in calls] == ["build", "build", "docs"] and "generate --static --target duckdb" in calls[-1]
    assert (brief / "build/dbt-docs/static_index.html").read_text() == '{"root_path": "brief-11/dbt"}\n'


def deploy(shell, brief, *steps, **env):
    shell.fake("aws", AWS)
    for step in steps:
        done = shell.run(brief / "ci/dbt_deploy.sh", step, RELEASE_ID="77-2", **env)
        assert done.returncode == 0, done.stderr


def test_a_deployment(shell, brief):
    deploy(shell, brief, "migrate", "close", "build", "record", "open", "manifest")
    calls = shell.calls
    assert [call.split()[0] for call in calls] == ["migrate", "serve_release", "dbt", "dbt", "serve_release", "aws"]
    migrate, close, build, record, opened, manifest = calls
    assert "--profile" not in migrate and migrate.count("--dir") == 2 and close == "serve_release begin"
    assert build.startswith("dbt build") and build.endswith("--exclude tag:release")
    assert record.startswith("dbt build") and "--select ops_releases" in record
    assert "release_id: '77-2'" in record and "release_invocation_id: '1-2-3'" in record and opened == "serve_release finish --release-id 77-2"
    started, finished = (brief / "build/release/times").read_text().split()
    model = (BRIEF / "dbt/models/ops/ops_releases.sql").read_text()
    times = re.search(r"set times = '([^']+)'", model).group(1)
    assert re.fullmatch(times, started) and re.fullmatch(times, finished)
    assert f"release_started_at: '{started}', release_finished_at: '{finished}'" in record
    assert (brief / "build/release/manifest.json").read_text() == "build\n"  # not the one of the record step
    assert "build/release/manifest.json" in manifest and manifest.count("/ops/manifests/main/manifest.json") == 1


@pytest.mark.parametrize(("missing", "excluded", "programs"), [
    ("14", "tag:release path:models/serve", ["migrate", "dbt"]),
    ("12 14", "tag:release source:rl_ops+ path:models/serve", ["dbt"]),
])
def test_before_the_other_stacks_are_deployed(shell, brief, missing, excluded, programs):
    deploy(shell, brief, "migrate", "close", "build", "open", NOT_DEPLOYED=missing)
    assert [call.split()[0] for call in shell.calls] == programs and dbt_calls(shell)[0].endswith(f"--exclude {excluded}")


@pytest.mark.parametrize("value", ["12", "15", "12,14"])
def test_a_wrong_list_of_missing_briefs(shell, brief, value):
    assert shell.run(brief / "ci/dbt_deploy.sh", "build", RELEASE_ID="77-2", NOT_DEPLOYED=value).returncode != 0
    assert shell.calls == []


def test_a_failed_deployment_leaves_no_record(shell, brief):
    shell.fake("aws", AWS)
    assert shell.run(brief / "ci/dbt_deploy.sh", "build", RELEASE_ID="77-2", DBT_CODE="1").returncode != 0
    assert shell.run(brief / "ci/dbt_deploy.sh", "record", RELEASE_ID="77-2").returncode != 0
    assert len(dbt_calls(shell)) == 1
    assert shell.run(brief / "ci/dbt_deploy.sh", "build", RELEASE_ID="x; ls").returncode != 0


def test_the_migrations_run_in_the_order_of_their_numbers(shell, brief):
    deploy(shell, brief, "migrate")
    assert "--dir ../brief-12/ops/migrations --dir ../brief-15/ops/migrations" in shell.calls[0]


# --- unpublish.sh -------------------------------------------------------------------------------------------------


def unpublish(shell, *arguments, batch="0123456789abcdef", reason='bad "publish"; $(ls)', **env):
    shell.fake("aws", """case "$2" in
  start-execution) echo "${@: -3:1}" > "$RUNNER_TEMP/input"; echo '{}' ;;
  describe-execution) if [ -n "${REFUSE:-}" ]; then echo "AccessDenied arn:aws:states:eu-north-1:111122223333:x" >&2; exit 254; fi
    echo "{\\"status\\": \\"$STATUS\\", \\"error\\": \\"E\\", \\"cause\\": \\"in arn:aws:states:eu-north-1:111122223333:y\\"}" ;;
esac""")
    return shell.run(CI / "unpublish.sh", *arguments, BATCH_ID=batch, REASON=reason, MASK_ACCOUNT_ID=ACCOUNT,
                     MASK_TOOL=str(root_file("tools/mask.py")), POLL_SECONDS="0", **env)


def test_a_batch_is_removed(shell):
    done = unpublish(shell, STATUS="SUCCEEDED")
    assert done.returncode == 0, done.stderr
    assert json.loads((shell.folder / "input").read_text()) == {"batch_id": "0123456789abcdef", "reason": 'bad "publish"; $(ls)'}
    assert "--name gha-77-2" in shell.calls[0]


@pytest.mark.parametrize("env", [{"STATUS": "FAILED"}, {"STATUS": "TIMED_OUT"}, {"STATUS": "RUNNING", "WAIT_SECONDS": "0"}, {"STATUS": "x", "REFUSE": "1"}])
def test_everything_but_a_success_stops_the_job(shell, env):
    done = unpublish(shell, **env)
    assert done.returncode != 0 and ACCOUNT not in done.stdout + done.stderr
    if env["STATUS"] == "FAILED":
        assert "status: FAILED" in done.stdout and "cause: in <arn>" in done.stdout


@pytest.mark.parametrize("values", [
    {"batch": ""}, {"batch": "0123456789ABCDEF"}, {"batch": "0123456789abcde"}, {"batch": "0123456789abcdef\nx"},
    {"reason": ""}, {"reason": "  "}, {"reason": "a\nb"}, {"reason": "x" * 201}])
def test_wrong_inputs_never_reach_aws(shell, values):
    assert unpublish(shell, "check", **values).returncode != 0
    assert unpublish(shell, STATUS="SUCCEEDED", **values).returncode != 0
    assert shell.calls == []
