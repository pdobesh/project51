"""The behaviour of commit 9968e23: the slim build without Brief 12, held-back batches, and the dbt command of parity."""

from __future__ import annotations

import json
import os
import re

import pytest

from tests.test_ci_scripts import AWS, brief, dbt_calls, shell  # noqa: F401  (brief and shell are fixtures)
from tools import parity

posix = pytest.mark.skipif(os.name != "posix", reason="shell scripts of the Linux runner")

# --- ci/dbt_pr.sh: the slim build while rl_ops.ops_batches is missing ---------------------------------------------

# As AWS of test_ci_scripts, but the table of Brief 12 has an answer of its own. It must be the first case.
AWS_WITH_OPS = AWS.replace('case "$*" in\n', """case "$*" in
  "glue get-table --database-name rl_ops --name ops_batches"*) if [ -n "${OPS_ERROR:-}" ]; then error "$OPS_ERROR"; fi; echo '{}' ;;
""")


@posix
@pytest.mark.parametrize(("error", "excluded"), [
    ("", "tag:volume tag:release"),
    ("EntityNotFoundException", "tag:volume tag:release source:rl_ops+"),
])
def test_the_slim_build_leaves_out_what_reads_brief_12_only_while_its_table_is_missing(shell, brief, error, excluded):
    shell.fake("aws", AWS_WITH_OPS)
    done = shell.run(brief / "ci/dbt_pr.sh", "build", "7", OPS_ERROR=error)
    assert done.returncode == 0, done.stderr
    assert any(call.startswith("aws glue get-table --database-name rl_ops --name ops_batches") for call in shell.calls)
    [call] = dbt_calls(shell)
    assert f"--exclude {excluded} --defer " in call
    assert shell.output.read_text() == "mode=slim\n"


@posix
@pytest.mark.parametrize("error", ["AccessDeniedException", "ThrottlingException"])
def test_another_error_of_the_table_check_is_not_a_missing_table(shell, brief, error):
    shell.fake("aws", AWS_WITH_OPS)
    done = shell.run(brief / "ci/dbt_pr.sh", "build", "7", OPS_ERROR=error)
    assert done.returncode != 0 and error in done.stderr
    assert dbt_calls(shell) == []


# --- dbt/tests/raw_event_has_one_content.sql: batches that were removed or held back ------------------------------

CHANGED = "2" * 16


@pytest.fixture(scope="module")
def changed(tmp_path_factory):
    """A project with one event that has another content in a second batch: (project, first batch, second batch)."""
    from tests.test_dbt_build import Project  # skips here without dbt, not the whole module

    project = Project(tmp_path_factory.mktemp("changed"))
    first = next(e for e in project.events() if e["source"] == "drills_b04")
    batch = [e for e in project.events() if e["batch_id"] == first["batch_id"]]
    project.add_batch(CHANGED, [{**batch[0], "content_sha256": "d" * 64}, *batch[1:]])
    return project, first["batch_id"], CHANGED


def content_test(project, log: list[tuple[str, str, str]], external: bool) -> tuple[int, str]:
    """Writes the status log (batch, status, recorded_at), in this order, and runs the one data test."""
    path = project.folder / "dbt" / "fixtures" / "ops" / "ops_batches.ndjson"
    lines = [json.dumps({"batch_id": batch, "status": status, "recorded_at": f"2026-12-23 {at}"}) for batch, status, at in log]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return project.dbt("test", "--select", "raw_event_has_one_content", stg_events_external=external)


@pytest.mark.parametrize(("external", "log", "fails"), [
    pytest.param(True, [("old", "published", "09:00:00"), ("new", "published", "10:00:00")], True, id="both-published"),
    pytest.param(True, [("old", "published", "09:00:00"), ("old", "unpublished", "10:00:00")], False, id="first-removed"),
    pytest.param(True, [("new", "received", "09:00:00"), ("new", "quarantined", "10:00:00")], False, id="second-held-back"),
    # the file order is the reverse of the time order in the next two: recorded_at decides, not the position
    pytest.param(True, [("old", "published", "11:00:00"), ("old", "unpublished", "10:00:00")], True, id="published-again"),
    pytest.param(True, [("old", "unpublished", "11:00:00"), ("old", "published", "10:00:00")], False, id="removed-last"),
    pytest.param(False, [("old", "unpublished", "10:00:00"), ("new", "quarantined", "10:00:00")], True, id="without-the-pipeline"),
])
def test_only_a_batch_whose_latest_status_is_removed_or_held_back_does_not_count(changed, external, log, fails):
    project, old, new = changed
    code, out = content_test(project, [({"old": old, "new": new}[batch], status, at) for batch, status, at in log], external)
    if fails:
        assert code == 1 and re.search(r"FAIL 1 raw_event_has_one_content", out), out[-3000:]
    else:
        assert code == 0 and re.search(r"PASS=1 WARN=0 ERROR=0", out), out[-3000:]


# --- tools/parity.py: the dbt command -----------------------------------------------------------------------------


def option(command: list[str], name: str) -> str:
    assert command.count(name) == 1
    return command[command.index(name) + 1]


def without(command: list[str], *names: str) -> list[str]:
    """The arguments after the program, without these options and their values: Project.dbt adds its own."""
    args = command[1:]
    for name in names:
        at = args.index(name)
        del args[at:at + 2]
    return args


@pytest.mark.parametrize(("target", "scratch"), [("duckdb", None), ("athena", parity.Scratch(7, "111122223333"))])
def test_parity_builds_both_sides_without_the_pipeline_and_with_cautious_selection(target, scratch):
    command = parity.dbt_command(target, scratch)
    assert option(command, "--target") == target
    assert option(command, "--indirect-selection") == "cautious"
    assert json.loads(option(command, "--vars"))["stg_events_external"] is False


@pytest.fixture(scope="module")
def fresh(tmp_path_factory):
    from tests.test_dbt_build import Project

    return Project(tmp_path_factory.mktemp("parity"))


def test_cautious_selects_fewer_data_tests_than_the_default(fresh):
    """Parse only: without the flag, dbt would also run a test that reads something parity does not build."""
    selected = {}
    for mode in ("cautious", "eager"):
        code, out = fresh.dbt("ls", "--quiet", "--output", "name", "--resource-type", "test", "--select", *parity.SELECT,
                              "--indirect-selection", mode)
        assert code == 0, out[-3000:]
        selected[mode] = {line for line in out.splitlines() if re.fullmatch(r"\w+", line)}
    assert selected["cautious"] and selected["cautious"] < selected["eager"]


def test_the_duckdb_side_of_parity_builds_an_empty_database(fresh):
    """The arguments of parity itself, on a database that has nothing, so no earlier full build can help."""
    command = parity.dbt_command("duckdb", None)
    code, out = fresh.dbt(*without(command, "--target", "--vars"))
    assert code == 0, out[-6000:]
    assert re.search(r"Done\. PASS=[1-9]\d* WARN=\d+ ERROR=0 SKIP=0", out), out[-3000:]
