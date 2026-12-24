"""The collector of the drill results, on throwaway Git repositories with synthetic results.

No drill has been run for these tests: every result is built by test_results_table.py and lives in tmp_path.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from lambdas.validate.validator import load_contracts, validate
from ops.events import content_sha256
from ops.render_check import load_limits
from test_results_table import GOOD, aborted, make_run
from tools.collect_results import FOLDER, REPOSITORY, main
from tools.send_batch import check

class Repo:
    """Commits in memory: the tool reads them through the two methods it uses of Brief 11's GitRepo. One git process
    takes seconds on Windows, so only the tests at the end of this file use real commits."""

    def __init__(self):
        self.files: dict[str, dict] = {}
        self.commits: dict[str, dict[str, dict]] = {}

    def put(self, *runs: dict, folder: str = "", name: str | None = None) -> None:
        for run in runs:
            self.files[f"{FOLDER}{folder}{name or run['run']}.json"] = run

    def commit(self) -> str:
        name = f"{len(self.commits) + 1:040x}"
        self.commits[name] = json.loads(json.dumps(self.files))
        return name

    def open(self, _, commit: str):
        files = self.commits[commit]
        return SimpleNamespace(paths=lambda prefix: sorted(p for p in files if p.startswith(prefix)),
                               read_json=lambda paths: {p: files[p] for p in paths})


@pytest.fixture
def repo() -> Repo:
    return Repo()


def run_tool(repo: Repo, out: Path, commit: str, *more: str) -> int:
    return main(["--commit", commit, "--out", str(out), *more], open_commit=repo.open)


def events(out: Path) -> list[dict]:
    return [json.loads(line) for file in sorted(out.glob("*/events.ndjson")) for line in file.read_bytes().splitlines()]


def on_day(cls: str, n: int, day: int) -> dict:
    return make_run(cls, n, run=f"200001{day:02d}T{n:06d}Z-{cls}-{n}")


def test_every_class_gives_a_batch_that_the_sender_and_the_validator_take(repo, tmp_path):
    for n, cls in enumerate(GOOD, 1):
        repo.put(make_run(cls, n), folder="recovery/" if cls == "bad_publish" else "")
    repo.put(aborted("control", 20))
    commit = repo.commit()
    assert run_tool(repo, tmp_path / "out", commit) == 0
    [folder] = (tmp_path / "out").iterdir()
    batch = check(folder, load_limits())
    assert (batch.source, batch.dt, batch.row_count) == ("data_drill_results", "2000-01-01", len(GOOD) + 1)
    result = validate(batch.body.splitlines(), {"source": batch.source, "dt": batch.dt, "batch_id": batch.batch_id, "bytes": len(batch.body)},
                      load_limits(), load_contracts(REPOSITORY / "brief-11" / "contracts"))
    assert result["ok"], result
    for event in events(tmp_path / "out"):
        assert event["source_commit"] == commit and event["source_path"].startswith(FOLDER)
        assert event["synthetic"] is False and event["content_sha256"] == content_sha256(event)


def test_a_day_is_a_batch_and_the_bytes_repeat(repo, tmp_path):
    repo.put(on_day("control", 1, 1), on_day("control", 2, 1), on_day("control", 3, 2))
    commit = repo.commit()
    for out in ("a", "b"):
        assert run_tool(repo, tmp_path / out, commit) == 0
    found = {p.relative_to(tmp_path / "a"): p.read_bytes() for p in (tmp_path / "a").rglob("*.*") if p.is_file()}
    assert len(found) == 4 and found == {p.relative_to(tmp_path / "b"): p.read_bytes() for p in (tmp_path / "b").rglob("*.*") if p.is_file()}


def test_after_collects_only_what_is_new(repo, tmp_path):
    repo.put(on_day("control", 1, 1))
    first = repo.commit()
    repo.put(on_day("control", 2, 1), on_day("control", 3, 2))
    second = repo.commit()
    assert run_tool(repo, tmp_path / "old", first) == 0
    assert run_tool(repo, tmp_path / "new", second, "--after", first) == 0
    assert [e["payload"]["seed"] for e in events(tmp_path / "new")] == [2, 3]
    folders = [{p.name for p in (tmp_path / name).iterdir()} for name in ("old", "new")]
    assert not folders[0] & folders[1], "the first day has another batch ID, so its key is free"


def test_the_event_id_does_not_depend_on_the_commit(repo, tmp_path):
    repo.put(make_run("control", 1))
    first = repo.commit()
    repo.put(make_run("control", 2))
    second = repo.commit()
    assert run_tool(repo, tmp_path / "a", first) == 0 and run_tool(repo, tmp_path / "b", second) == 0
    [one], [again, _] = events(tmp_path / "a"), events(tmp_path / "b")
    assert (one["event_id"], one["content_sha256"]) == (again["event_id"], again["content_sha256"])


@pytest.mark.parametrize("change", ["edited", "removed"])
def test_a_result_that_changed_stops_the_tool(change, repo, tmp_path, capsys):
    repo.put(make_run("control", 1))
    first = repo.commit()
    if change == "edited":
        repo.put(make_run("control", 1, rows_inserted=99))
    else:
        repo.files.clear()
    second = repo.commit()
    assert run_tool(repo, tmp_path / "out", second, "--after", first) == 1
    assert "never edited" in capsys.readouterr().err and not (tmp_path / "out").exists()


@pytest.mark.parametrize("run, name, message", [
    (make_run("control", 1, final_status="fine, said Jana"), None, "final_status breaks"),
    (make_run("control", 1), "20000101T000009Z-control-9", "differs from the file name"),
    (make_run("control", 1, run="20001301T000001Z-control-1"), None, "no time in the name"),
])
def test_a_wrong_result_is_refused_without_its_value(run, name, message, repo, tmp_path, capsys):
    repo.put(run, name=name)
    assert run_tool(repo, tmp_path / "out", repo.commit()) == 1
    said = capsys.readouterr().err
    assert message in said and "Jana" not in said and not (tmp_path / "out").exists()


def test_no_new_result_writes_nothing(repo, tmp_path, capsys):
    assert run_tool(repo, tmp_path / "out", repo.commit()) == 0
    assert "nothing written" in capsys.readouterr().out and not (tmp_path / "out").exists()


def test_a_full_output_folder_is_left_alone(repo, tmp_path):
    (tmp_path / "keep.txt").write_text("x")
    with pytest.raises(SystemExit, match="2"):
        run_tool(repo, tmp_path, "0" * 40)


# --- real commits ---------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def real(tmp_path_factory) -> tuple[Path, str]:
    """A commit with one result and two files that are none; a second result is only in the working tree."""
    folder = tmp_path_factory.mktemp("git") / "repo"
    results = folder / FOLDER
    (results / "evidence" / "deeper").mkdir(parents=True)

    def git(*args: str) -> str:
        identity = ("-c", "user.name=test", "-c", "user.email=test@example.com", "-c", "core.autocrlf=false")
        # Without GIT_DIR and the like: from a Git hook they would point at the real repository.
        clean = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env = {**clean, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        return subprocess.run(["git", "-C", str(folder), *identity, *args], check=True, capture_output=True, text=True, env=env).stdout.strip()

    def put(n: int) -> None:
        run = make_run("control", n)
        (results / f"{run['run']}.json").write_text(json.dumps(run), encoding="utf-8")

    put(1)
    for path in ("evidence/raw.json", "evidence/deeper/raw.json"):
        (results / path).write_text("{}", encoding="utf-8")
    git("init", "-q")
    git("add", "-A")
    git("commit", "-q", "-m", "test")
    put(2)
    return folder, git("rev-parse", "HEAD")


def test_only_results_are_read_and_only_committed_ones(real, tmp_path):
    folder, commit = real
    assert main(["--commit", commit, "--out", str(tmp_path / "out")], repository=folder) == 0
    assert [(e["payload"]["seed"], e["source_commit"]) for e in events(tmp_path / "out")] == [(1, commit)]


@pytest.mark.parametrize("commit", ["HEAD", "abc1234", "0" * 40])
def test_a_commit_needs_its_full_hash_and_must_exist(commit, real, tmp_path, capsys):
    assert main(["--commit", commit, "--out", str(tmp_path / "out")], repository=real[0]) == 1
    assert "REFUSED" in capsys.readouterr().err
