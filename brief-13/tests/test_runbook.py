"""docs/runbook-owner.md against the code: does every tool, option, mode, file and object key in it exist?

The runbook is read as text and no command is run. Nothing here proves that a command works on AWS.
"""

from __future__ import annotations

import re

import pytest
import yaml

from kb import build_index, contract, experiment, measure
from tools import results

TEXT = (contract.ROOT / "docs" / "runbook-owner.md").read_text(encoding="utf-8")
BLOCKS = [block.strip() for block in re.findall(r"^```bash\n(.*?)^```$", TEXT, re.M | re.S)]
WORKFLOW = yaml.safe_load((contract.ROOT.parent / ".github/workflows/kb-release.yml").read_text(encoding="utf-8"))
REMOVED = "project44/runbooks/target-down.md"


def test_one_block_is_one_line():
    assert BLOCKS and all("\n" not in block for block in BLOCKS)


@pytest.mark.parametrize("command", [block for block in BLOCKS if "tools/" in block])
def test_the_tools_know_their_options(command):
    script = re.search(r"tools/\w+\.py", command)[0]
    source = (contract.ROOT / script).read_text(encoding="utf-8")
    for option in re.findall(r"--[a-z-]+", command):
        assert f'add_argument("{option}"' in re.sub(r"add_argument\(\s+", "add_argument(", source), option
    assert '--profile "$PROFILE"' in command


def test_every_aws_command_names_the_region_and_the_weakest_profile_that_can_do_it():
    for command in (block for block in BLOCKS if "aws.exe" in block):
        assert f'--profile "${"READ" if " s3 cp " in command else "PROFILE"}"' in command
        assert "--region eu-north-1" in command or "sts get-caller-identity" in command


def test_the_modes_and_the_name_of_the_workflow_exist():
    options = WORKFLOW[True]["workflow_dispatch"]["inputs"]["mode"]["options"]
    assert set(re.findall(r"mode `(\w+)`", TEXT)) == set(options)
    assert WORKFLOW["name"] in TEXT


def test_the_records_are_copied_from_where_the_commands_write_them():
    keys = set(re.findall(r"s3://\$DOCS/([^\s\"$]+)", TEXT))
    assert keys == {
        experiment.EXPERIMENTS,
        measure.release_prefix(2),
        measure.release_prefix(3),
        f"{build_index.MANIFESTS}v3-deleted/",
        f"{build_index.MANIFESTS}v4-drill/poison.json",
    }


def test_the_copied_files_have_names_that_the_results_tool_knows():
    names = {name.replace("$COMMIT", "0" * 12) for name in re.findall(r"kb/results/([\w$.-]+\.json)", TEXT)}
    assert len(names) == 4
    for name in names:
        assert any(pattern.fullmatch(name) for pattern in results.FILES.values()), name


def test_a_golden_query_needs_the_document_that_goes():
    """Without one the proof has nothing to ask. tests/test_golden.py checks that the document is in the corpus."""
    assert REMOVED in TEXT
    golden = yaml.safe_load(contract.GOLDEN.read_text(encoding="utf-8"))["queries"]
    assert any(REMOVED in query["relevant_docs"] for query in golden)


def test_the_plan_has_as_many_resources_as_the_stack():
    stack = (contract.ROOT / "infra" / "13-kb" / "main.tf").read_text(encoding="utf-8")
    parameters = len(re.findall(r'^    "/rl/data/kb/', stack, re.M))
    count = len(re.findall(r'^resource "', stack, re.M)) - 1 + parameters  # the parameters are one block
    assert f"Plan: {count} to add, 0 to change, 0 to destroy" in TEXT
