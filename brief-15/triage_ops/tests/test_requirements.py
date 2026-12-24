"""The lists for the live runs and for the action are parts of Brief 14's locked list: same pins, same hashes, complete."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT.parent / "brief-14" / "requirements-agent.txt"
# An extra of botocore that the gateway client asks for. boto3 alone does not need it (../brief-13/requirements-aws.txt).
ONLY_WITH_THE_GATEWAY_CLIENT = {"awscrt"}


def packages(path: Path) -> dict[str, tuple[str, frozenset[str], set[str]]]:
    """Name to version, hashes and the packages that need it."""
    out = {}
    for block in re.split(r"^(?=[a-z0-9])", path.read_text(encoding="utf-8"), flags=re.M)[1:]:
        name, version = re.match(r"([a-z0-9-]+)==(\S+) \\$", block, re.M).groups()
        out[name] = version, frozenset(re.findall(r"--hash=(sha256:[0-9a-f]{64})", block)), set(re.findall(r"^    #(?: via|  ) +([a-z0-9-]+)$", block, re.M))
    return out


@pytest.mark.parametrize("name", ["agent", "action"])
def test_the_list_is_the_part_of_brief_14_that_is_needed(name):
    mine, source = packages(ROOT / f"requirements-{name}.txt"), packages(SOURCE)
    for package, (version, hashes, _) in mine.items():
        assert hashes and (version, hashes) == source[package][:2], package
    asked = re.findall(r"^([a-z0-9-]+)(?:==(\S+))?$", (ROOT / f"requirements-{name}.in").read_text(encoding="utf-8"), re.M)
    assert asked and all(version in ("", mine[package][0]) for package, version in asked)
    needed = {package for package, (_, _, parents) in source.items() if parents & set(mine)}
    if "mcp-proxy-for-aws" not in mine:
        needed -= ONLY_WITH_THE_GATEWAY_CLIENT
    assert set(mine) == needed | {package for package, _ in asked}


def test_the_job_with_an_aws_role_gets_no_model_and_no_gateway_client():
    assert not {"mcp", "mcp-proxy-for-aws", "fastmcp", "cedarpy", "awscrt"} & set(packages(ROOT / "requirements-action.txt"))


def test_the_versions_are_those_of_the_ci_run():
    ci = packages(ROOT / "requirements-ci.txt")
    for name in ("agent", "action"):
        mine = packages(ROOT / f"requirements-{name}.txt")
        assert all(mine[package][:2] == ci[package][:2] for package in set(mine) & set(ci))
