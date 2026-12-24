"""docs/runbooks/owner.md against the tools: every tool, option, class and file in a command exists.

Nothing is run, so this does not prove that a command works on AWS.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
TEXT = (ROOT / "docs" / "runbooks" / "owner.md").read_text(encoding="utf-8")
BLOCKS = re.findall(r"^```bash\n(.*?)^```$", TEXT, re.M | re.S)
CALLS = [call for block in BLOCKS for call in re.findall(r"\$PY (tools/\w+\.py[^;|&\n]*)", block)]
CATALOGUE = yaml.safe_load((ROOT / "drills" / "data" / "catalogue.yaml").read_text(encoding="utf-8"))["classes"]


def test_the_runbook_has_the_commands():
    assert len(CALLS) >= 12 and all(block.strip().count("\n") == 0 for block in BLOCKS), "one line each: the terminal runs it"


@pytest.mark.parametrize("call", CALLS)
def test_the_tool_knows_every_option(call):
    tool, *words = call.split()
    source = (ROOT / tool).read_text(encoding="utf-8")
    for option in (w for w in words if w.startswith("--")):
        assert f'add_argument("{option}"' in source, option
    for fault in re.findall(r"--(?:fault|class) ([a-z_]+)", call):
        assert fault == "none" or fault in CATALOGUE


def test_every_class_runs_as_often_as_the_catalogue_plans():
    text = "\n".join(BLOCKS)
    planned = {name: int(n) for name, n in re.findall(r"--class ([a-z_]+) --runs (\d+) --operator", text)}
    names, n = re.search(r"for CLASS in ([a-z_ ]+); do .*?--runs (\d+)", text).groups()
    planned.update(dict.fromkeys(names.split(), int(n)))
    planned["bad_publish"] = int(re.search(r"recover --runs (\d+)", text)[1])
    assert planned == {name: entry["runs"] for name, entry in CATALOGUE.items()}


def test_the_outage_is_the_last_drill():
    assert TEXT.rindex("--class upstream_outage") > max(TEXT.rindex(word) for word in ("--class late_data", "recover --runs", "for CLASS in"))


def test_links_and_files_exist():
    for link in re.findall(r"\]\(([^)#]+)\)", TEXT):
        assert (ROOT / "docs" / "runbooks" / link).exists(), link
    assert (ROOT / "requirements-drills.txt").is_file()
    assert "<ACCOUNT_ID>" in TEXT and not re.search(r"\d{12}", TEXT)
