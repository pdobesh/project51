"""What git is asked: read only, on this repository, and what happens when it has no answer."""

from __future__ import annotations

import subprocess
from functools import partial
from types import SimpleNamespace

import pytest

import yaml

from triage_evals import changed, config_hash, gate, runs


@pytest.fixture(scope="module")
def head():
    done = subprocess.run(["git", "rev-parse", "HEAD"], cwd=runs.ROOT, capture_output=True, text=True)
    if done.returncode != 0:
        pytest.skip("this copy is not a git repository")
    return done.stdout.strip()


def git_in(folder, *arguments):
    """Git in a repository of the test."""
    done = subprocess.run(["git", "-c", "user.name=test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false", *arguments],
                          cwd=folder, capture_output=True, text=True, check=True)
    return done.stdout.strip()


# --- changed.py -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("files, relevant", [
    (None, True),
    ([], False),
    (["README.md", "brief-11/dbt/models/x.sql", "brief-12/ops/render_sql.py"], False),
    (["brief-12/ops/diagnose_rules.py"], True),
    (["brief-15/triage_agent/prompt.md"], True),
    (["brief-15/evals/data_incident/recordings/cfg-x/t001/trial1/step1.json"], True),
    (["brief-15/README.md"], True),
    ([".github/workflows/evals-data.yml"], True),
    ([".github/workflows/ci.yml"], False),
    (["docs/x.md", ".gitattributes"], True),
])
def test_which_changes_need_the_replay(files, relevant):
    assert changed.relevant(files) is relevant


@pytest.mark.parametrize("base", ["", None, "0" * 40, "f" * 40, "--output=x"])
def test_an_unknown_base_gives_no_list_of_files(base):
    assert changed.changed_files(base) is None


@pytest.mark.parametrize("arguments", [[], ["--base"], ["--base", ""], ["--base", "0" * 40]])
def test_without_a_base_the_job_is_told_that_the_change_is_relevant(arguments, capsys):
    assert changed.main(arguments) == 0 and capsys.readouterr().out == "relevant=true\n"


def test_no_git_is_relevant(monkeypatch):
    monkeypatch.setattr(changed.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError("git")))
    assert changed.changed_files("a" * 40) is None


def test_a_renamed_file_and_a_name_with_accents_are_still_seen(monkeypatch):
    asked = []

    def answer(command, **options):
        asked.append(command)
        return SimpleNamespace(stdout="brief-15/poznámky.md\0brief-11/x.sql\0".encode("utf-8"))

    monkeypatch.setattr(changed.subprocess, "run", answer)
    assert changed.changed_files("a" * 40) == ["brief-15/poznámky.md", "brief-11/x.sql"]
    assert {"--no-renames", "-z"} <= set(asked[0])


def test_no_change_is_not_relevant(head):
    assert changed.changed_files(head) == []


# --- gate.at_base ---------------------------------------------------------------------------------------------


def test_a_file_at_the_base_commit_is_read_there(head):
    content = gate.at_base(head, runs.ROOT / "BRIEF.md")
    if content is None:
        pytest.skip("BRIEF.md is not committed here")
    assert content.replace(b"\r\n", b"\n").startswith(b"Brief 15")


def test_a_file_that_was_not_there_is_none(head):
    assert gate.at_base(head, runs.ROOT / "evals" / "no such file.json") is None


@pytest.mark.parametrize("base", ["", None, "0" * 40])
def test_no_base_is_none(base):
    assert gate.at_base(base, runs.Paths().reference) is None


@pytest.mark.parametrize("base", ["f" * 40, "HEAD", "--help"])
def test_a_base_that_git_does_not_know_is_an_error_and_not_a_missing_file(base, head):
    with pytest.raises(gate.BaseUnknown):
        gate.at_base(base, runs.Paths().reference)


def test_deleting_the_recordings_does_not_open_the_exception_again(tmp_path):
    """Before the reference is written: a pull request that changes the prompt and deletes the old recording."""
    git = partial(git_in, tmp_path)

    def rule_1(base):
        report = gate.check(paths, base, hasher=lambda: "d" * 64, recordings_only=True)
        return [status for status, rule, _ in report.lines if rule == 1]

    paths = runs.Paths(tmp_path / "brief-15")
    folder = paths.recording("c" * 64)
    folder.parent.mkdir(parents=True)
    (folder.parent / "README.md").write_text("no recording yet\n", encoding="utf-8")
    git("init", "--quiet")
    git("add", ".")
    git("commit", "--quiet", "-m", "before")
    assert rule_1(git("rev-parse", "HEAD")) == [gate.WARN], "nothing was ever recorded"

    runs.write_json(folder / "manifest.json", {"status": "complete"})
    git("add", ".")
    git("commit", "--quiet", "-m", "recorded")
    recorded = git("rev-parse", "HEAD")
    (folder / "manifest.json").unlink()
    folder.rmdir()
    assert rule_1(recorded) == [gate.FAIL], "the base commit has a recording"
    assert rule_1("") == [gate.WARN], "without a base there is nothing to compare with"


PROMPT, LIST = "triage_agent/prompt.md", "triage_evals/config_inputs.yaml"
LISTED = {name: [f"{name}.txt"] for name in config_hash.INPUT_NAMES} | {"prompt": [PROMPT], "tools": ["one.txt", "two.txt"]}


@pytest.fixture
def configured(tmp_path):
    """A repository with a small configuration: its folder, and a function that commits a file and gives the commit."""
    git, root = partial(git_in, tmp_path), tmp_path / "brief-15"

    def commit(name, text):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8", newline="\n")
        git("add", ".")
        git("commit", "--quiet", "-m", name)
        return git("rev-parse", "HEAD")

    git("init", "--quiet")
    for name in (name for names in LISTED.values() for name in names):
        commit(name, "one\n")
    commit(LIST, yaml.safe_dump(LISTED, sort_keys=False))
    return root, commit


def test_a_changed_prompt_is_seen_as_soon_as_the_base_has_tasks(configured):
    root, commit = configured
    prompt, inputs = root / PROMPT, root / LIST
    without_tasks = commit("evals/data_incident/tasks/README.md", "no task yet\n")
    with_tasks = commit("evals/data_incident/tasks/t001/label.yaml", "diagnosis: late_data\n")
    assert gate.configuration_changes(with_tasks, root) == [], "the prompt is the one of the base"
    prompt.write_text("two\n", encoding="utf-8")
    assert gate.configuration_changes(with_tasks, root) == [f"brief-15/{PROMPT}"]
    assert gate.configuration_changes(without_tasks, root) == [], "nothing to record it with"
    assert gate.configuration_changes("", root) == [], "a run without a base"
    prompt.unlink()
    assert gate.configuration_changes(with_tasks, root) == [f"brief-15/{PROMPT}"], "a file that is gone is a change"
    prompt.write_text("one\n", encoding="utf-8", newline="\n")
    listed = inputs.read_bytes()
    inputs.write_bytes(listed.replace(b"- two.txt\n", b""))
    assert gate.configuration_changes(with_tasks, root) == [f"brief-15/{LIST}"], "a shorter list: the base is hashed with its own one"
    broken = commit(LIST, "prompt: [\n")
    inputs.write_bytes(listed)
    assert gate.configuration_changes(broken, root) == [f"brief-15/{LIST}"], "a base without a hash"


@pytest.mark.parametrize("name, change", [
    (LIST, lambda path: path.write_bytes(path.read_bytes() + b"# a comment\n")),
    (PROMPT, lambda path: path.write_bytes(b"\xef\xbb\xbf" + path.read_bytes())),
    (PROMPT, lambda path: path.chmod(0o755)),
], ids=["a comment in the list", "a BOM", "a file mode"])
def test_the_same_hash_is_no_changed_configuration(configured, name, change):
    """Nobody has to pay for a recording of the configuration that the base commit has already."""
    root, commit = configured
    base = commit("evals/data_incident/tasks/t001/label.yaml", "diagnosis: late_data\n")
    change(root / name)
    assert gate.configuration_changes(base, root) == []


# --- gate.ruler_changes ---------------------------------------------------------------------------------------


def test_a_changed_label_is_seen_and_a_new_task_is_not(tmp_path):
    git, root = partial(git_in, tmp_path), tmp_path / "brief-15"
    first, second = (root / "evals/data_incident/tasks" / name / "label.yaml" for name in ("t001", "t002"))

    def commit(path):
        path.parent.mkdir(parents=True)
        path.write_text("diagnosis: late_data\n", encoding="utf-8")
        git("add", ".")
        git("commit", "--quiet", "-m", path.parent.name)
        return git("rev-parse", "HEAD")

    git("init", "--quiet")
    base = commit(first)
    commit(second)
    assert gate.ruler_changes(base, root) == []
    first.write_text("diagnosis: unit_change\n", encoding="utf-8")
    assert gate.ruler_changes(base, root) == ["brief-15/evals/data_incident/tasks/t001/label.yaml"]
    first.unlink()
    assert gate.ruler_changes(base, root) == ["brief-15/evals/data_incident/tasks/t001/label.yaml"], "a deleted task is a change"
    with pytest.raises(gate.BaseUnknown):
        gate.ruler_changes("f" * 40, root)


def test_a_recording_that_was_made_again_is_seen(tmp_path):
    git, paths, full = partial(git_in, tmp_path), runs.Paths(tmp_path / "brief-15"), "d" * 64
    first, second = (paths.recording(full, run) / "t001/trial1/trial.json" for run in runs.RUNS)
    first.parent.mkdir(parents=True)
    first.write_text("one\n", encoding="utf-8")
    manifest = paths.recording(full) / "manifest.json"
    manifest.write_text("running\n", encoding="utf-8")
    git("init", "--quiet")
    git("add", ".")
    git("commit", "--quiet", "-m", "run 1")
    base = git("rev-parse", "HEAD")
    second.parent.mkdir(parents=True)
    second.write_text("two\n", encoding="utf-8")
    manifest.write_text("complete\n", encoding="utf-8")
    git("add", ".")
    assert gate.rewritten_files(base, paths.root) == [], "the second run is new, and a manifest holds no answer"
    first.write_text("another answer\n", encoding="utf-8")
    assert gate.rewritten_files(base, paths.root) == [first.relative_to(tmp_path).as_posix()], "of any configuration"
    first.unlink()
    assert gate.rewritten_files(base, paths.root) == []


def test_the_graders_that_the_gate_watches_exist():
    assert all((runs.ROOT / name).is_file() for name in gate.RULER_CODE), "a renamed one would be watched no more"
