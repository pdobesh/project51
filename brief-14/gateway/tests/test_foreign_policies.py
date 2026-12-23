"""No other brief writes a policy about our tools (PLAN.md U9).

Brief 15 puts its own targets on the gateway rl-data-tools and its own policies into the engine
rl_data_tools. Cedar allows a call when any permit matches, so a permit of another brief that names
`metric___query_metric` would widen what our policies allow, and neither our golden files nor the
configuration hash of data_qa (evals/data_qa/config_inputs.yaml) would show it.

The test reads the Cedar files of the other brief-*/ folders as text. It finds a policy that names an action
of our targets, `metric` and `sql`. A permit that names no action at all is not found here: the live decision matrix shows it.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

BRIEF = Path(__file__).resolve().parents[2]
REPOSITORY = BRIEF.parent
OUR_ACTION = re.compile(r"(?<![A-Za-z0-9_-])(metric|sql)___")  # <target>___<tool>, not the end of another target's name
SUFFIXES = (".cedar", ".cedar.tftpl")
SKIPPED = {".venv", "venv", ".git", ".terraform", ".pytest_cache", "__pycache__", "node_modules", "build", "target"}


def cedar_files(repository: Path, own: str = BRIEF.name) -> list[Path]:
    found = []
    for brief in sorted(path for path in repository.glob("brief-*") if path.is_dir() and path.name != own):
        for folder, names, files in os.walk(brief):
            names[:] = sorted(name for name in names if name not in SKIPPED)
            found += [Path(folder) / file for file in sorted(files) if file.endswith(SUFFIXES)]
    return found


def naming_our_target(repository: Path) -> list[str]:
    """`<file>:<line>` of every line that names an action of our target. A comment line does not count."""
    return [
        f"{path.relative_to(repository).as_posix()}:{number}"
        for path in cedar_files(repository)
        for number, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1)
        if OUR_ACTION.search(line) and not line.lstrip().startswith("//")
    ]


def test_no_policy_of_another_brief_names_our_tools():
    assert naming_our_target(REPOSITORY) == []


PERMIT = 'permit (\n  principal is AgentCore::IamEntity,\n  action == AgentCore::Action::"{action}",\n  resource\n);\n'


def write(root: Path, path: str, text: str) -> None:
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_text(text, encoding="utf-8")


@pytest.mark.parametrize("action", ["metric___query_metric", "sql___run_sql"])
@pytest.mark.parametrize("path", ["brief-15/gateway/policies/x.cedar.tftpl", "brief-13/deep/er/x.cedar"])
def test_a_policy_that_names_our_tool_is_caught(tmp_path, path, action):
    write(tmp_path, path, PERMIT.format(action=action))
    assert naming_our_target(tmp_path) == [f"{path}:3"]


def test_what_is_not_a_policy_about_our_tools_passes(tmp_path):
    ours = PERMIT.format(action="metric___query_metric")
    assert naming_our_target(tmp_path) == [], "a repository without Cedar files"
    write(tmp_path, "brief-15/gateway/policies/evidence.cedar.tftpl", PERMIT.format(action="evidence___get_batch_summary"))
    write(tmp_path, "brief-15/gateway/policies/other.cedar", PERMIT.format(action="other_metric___query_metric"))
    write(tmp_path, "brief-15/gateway/policies/note.cedar", "// never metric___query_metric here\n" + PERMIT.format(action="evidence___x"))
    write(tmp_path, "brief-15/.venv/lib/x.cedar", ours)
    write(tmp_path, "brief-15/PLAN.md", ours)
    write(tmp_path, f"{BRIEF.name}/gateway/policies/x.cedar.tftpl", ours)
    assert len(cedar_files(tmp_path)) == 3
    assert naming_our_target(tmp_path) == []


def test_our_own_policies_would_be_caught_in_another_folder():
    """The pattern is the one our templates really use."""
    templates = sorted((BRIEF / "gateway" / "policies").glob("*.cedar.tftpl"))
    assert templates and all(OUR_ACTION.search(path.read_text(encoding="utf-8")) for path in templates)
