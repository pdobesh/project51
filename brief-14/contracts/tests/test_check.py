"""The logic of contracts/check.py with a fake in the place of git and datacontract-cli."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from contracts import check as module
from contracts.check import CheckError, check, main, major

COMMIT = "0123456789abcdef0123456789abcdef01234567"
REMOVED = {"level": "error", "message": "Removed property tasks"}
ADDED = {"level": "info", "message": "Added property note"}


def contract(version: str = "1.0.0") -> str:
    return f"version: {version}\n"


class Fake:
    """Answers like git and datacontract-cli 1.3.1, and keeps the commands."""

    def __init__(self, base: dict[str, str] | None = None, entries=(), findings=(), crash: str | None = None):
        self.base = base or {}
        self.entries = list(entries)
        self.findings = list(findings)
        self.crash = crash
        self.commands: list[list[str]] = []
        self.compared: list[tuple[str, str]] = []

    def called(self, *start: str) -> int:
        return sum(command[: len(start)] == list(start) for command in self.commands)

    def __call__(self, command: list[str]) -> subprocess.CompletedProcess:
        self.commands.append(command)
        if self.crash == command[1]:
            return self.done(1, err="Error: something else")
        return getattr(self, command[1].replace("-", "_"))(command)

    @staticmethod
    def done(code: int = 0, out: str = "", err: str = "") -> subprocess.CompletedProcess:
        return subprocess.CompletedProcess([], code, out, err)

    def rev_parse(self, command):
        return self.done(out=COMMIT + "\n") if command[-1] == "main^{commit}" else self.done(128, err="fatal: Needed a single revision")

    def ls_tree(self, command):
        assert COMMIT in command
        return self.done(out="".join(f"contracts/serve/{name}\0" for name in [*self.base, "README.md"]))

    def show(self, command):
        commit, path = command[-1].split(":./contracts/serve/")
        assert commit == COMMIT
        return self.done(out=self.base[path])

    def lint(self, command):
        checks = [{"name": "Data contract is valid", "result": "passed", "reason": None}]
        checks += [{"name": "a rule", "result": level, "reason": reason} for level, reason in self.findings]
        levels = {level for level, _ in self.findings}
        result = "failed" if "failed" in levels else "warning" if "warning" in levels else "passed"
        Path(command[command.index("--output") + 1]).write_text(json.dumps({"result": result, "checks": checks}), encoding="utf-8")
        return self.done(1 if result == "failed" else 0)  # a warning exits with 0

    def breaking(self, command):
        old, new = (Path(path).read_text(encoding="utf-8") for path in command[-2:])
        self.compared.append((old, new))
        is_breaking = any(entry["level"] == "error" for entry in self.entries)
        return self.done(int(is_breaking), json.dumps({"entries": self.entries, "is_breaking": is_breaking}))


@pytest.fixture
def folder(tmp_path):
    (tmp_path / "a.odcs.yaml").write_text(contract(), encoding="utf-8")
    return tmp_path


def test_without_a_base_only_the_lint_runs_and_the_output_says_so(folder, capsys):
    fake = Fake()
    assert check(folder, None, fake)
    assert fake.called("datacontract", "lint") == 1
    assert not fake.called("git") and not fake.called("datacontract", "breaking")
    assert "breaking changes are not looked for" in capsys.readouterr().out


def test_a_breaking_change_without_a_new_major_version_fails(folder, capsys):
    (folder / "a.odcs.yaml").write_text(contract("1.9.0"), encoding="utf-8")
    fake = Fake(base={"a.odcs.yaml": contract("1.0.0")}, entries=[REMOVED, ADDED])
    assert not check(folder, "main", fake)
    assert fake.compared == [(contract("1.0.0"), contract("1.9.0"))]
    out = capsys.readouterr().out
    assert "Removed property tasks" in out and "Added property note" not in out


@pytest.mark.parametrize(("old", "new", "allowed"), [
    ("1.0.0", "2.0.0", True),
    ("9.3.1", "10.0.0", True),  # a number, not a text
    ("2.0.0", "1.0.0", False),
    ("2.1.0", "2.2.0", False),
    ("no version", "2.0.0", False),
])
def test_only_a_higher_major_version_allows_a_breaking_change(folder, old, new, allowed):
    (folder / "a.odcs.yaml").write_text(contract(new), encoding="utf-8")
    assert check(folder, "main", Fake(base={"a.odcs.yaml": contract(old)}, entries=[REMOVED])) is allowed


def test_a_change_that_is_not_breaking_passes(folder, capsys):
    assert check(folder, "main", Fake(base={"a.odcs.yaml": contract()}, entries=[ADDED]))
    assert "no breaking change" in capsys.readouterr().out


def test_a_removed_contract_fails_whatever_the_others_say(folder, capsys):
    (folder / "a.odcs.yaml").write_text(contract("2.0.0"), encoding="utf-8")
    assert not check(folder, "main", Fake(base={"a.odcs.yaml": contract(), "b.odcs.yaml": contract()}))
    assert "FAIL b.odcs.yaml" in capsys.readouterr().out


def test_all_contracts_removed_fails(tmp_path):
    assert not check(tmp_path, "main", Fake(base={"a.odcs.yaml": contract()}))


def test_a_new_contract_is_only_linted_and_the_output_says_so(folder, capsys):
    fake = Fake(base={})
    assert check(folder, "main", fake)
    assert fake.called("datacontract", "lint") == 1 and not fake.compared
    assert "new since the base" in capsys.readouterr().out


@pytest.mark.parametrize("level", ["failed", "warning"])
def test_every_finding_of_the_lint_fails_also_a_warning(folder, level, capsys):
    fake = Fake(base={"a.odcs.yaml": contract()}, findings=[(level, "validValues is missing")])
    assert not check(folder, "main", fake)
    assert "validValues is missing" in capsys.readouterr().out and not fake.compared


def test_a_version_that_cannot_be_compared_fails(folder):
    (folder / "a.odcs.yaml").write_text("version: 1.0\n", encoding="utf-8")
    assert not check(folder, None, Fake())


@pytest.mark.parametrize("command", ["lint", "breaking", "ls-tree", "show"])
def test_a_crash_is_not_a_result_even_with_a_new_major_version(folder, command):
    """datacontract exits with 1 for a breaking change and for a crash."""
    (folder / "a.odcs.yaml").write_text(contract("2.0.0"), encoding="utf-8")
    with pytest.raises(CheckError):
        check(folder, "main", Fake(base={"a.odcs.yaml": contract()}, entries=[REMOVED], crash=command))


def test_an_unknown_base_stops_the_check(folder):
    with pytest.raises(CheckError, match="not a commit of this clone"):
        check(folder, "gone", Fake())


def test_a_folder_without_contracts_is_not_a_pass(tmp_path):
    with pytest.raises(CheckError, match="no contract"):
        check(tmp_path, None, Fake())


@pytest.mark.parametrize(("argv", "variable", "expected"), [
    ([], None, None), ([], "", None), ([], " main ", "main"), (["--base", "main"], "other", "main"), (["--base", ""], "other", None),
])
def test_the_base_comes_from_the_option_or_the_variable(monkeypatch, argv, variable, expected):
    monkeypatch.delenv("BASE", raising=False)
    if variable is not None:
        monkeypatch.setenv("BASE", variable)
    seen = []
    monkeypatch.setattr(module, "check", lambda folder, base: seen.append(base) or True)
    assert main(argv) == 0 and seen == [expected]


def test_exit_codes(monkeypatch, capsys):
    monkeypatch.setattr(module, "check", lambda folder, base: False)
    assert main([]) == 1

    def broken(folder, base):
        raise CheckError("no such commit")

    monkeypatch.setattr(module, "check", broken)
    assert main([]) == 2
    assert "no such commit" in capsys.readouterr().err


def test_major():
    assert [major(contract(version)) for version in ("1.0.0", "12.3.4", "1.0", "v1.0.0", "01.0.0")] == [1, 12, None, None, None]
    assert major("- a list\n") is None and major("a: [\n") is None
