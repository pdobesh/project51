"""tools/mask.py of the repository root. Every private value here is made up."""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys

import pytest

from tests.root_files import root_file
from tools.probe_safety import Masker, find_private

PATH = root_file("tools/mask.py")
spec = importlib.util.spec_from_file_location("root_mask", PATH)
root_mask = importlib.util.module_from_spec(spec)
spec.loader.exec_module(root_mask)

ACCOUNT = "111122223333"
PRIVATE = [
    f"arn:aws:iam::{ACCOUNT}:role/rl/data/rl-data-ci-plan is not authorized",
    f"s3://rl-data-lake-{ACCOUNT}-eu-north-1/tables/rl_core/x/ (AccessDenied)",
    f"bucket rl-data-raw-{ACCOUNT}-eu-north-1",
    "account 1111-2222-3333",
    "444455556666",
    f"0{ACCOUNT}9",
    "Request ID: 4442587FB7D0A2F9; S3 Extended Request ID: abcdefgh12345678=",
    "someone@mail.example.com",
    "/home/someone/project/file",
    "AROAEXAMPLEEXAMPLE12",
]


@pytest.mark.parametrize("text", PRIVATE)
def test_it_hides_what_the_probe_hides(text):
    assert find_private(text, ACCOUNT), "the example is not private, so the test shows nothing"
    assert find_private(root_mask.mask(text, ACCOUNT), ACCOUNT) == []


@pytest.mark.parametrize("text", PRIVATE)
def test_it_agrees_with_the_probe(text):
    assert root_mask.mask(text, ACCOUNT) == Masker(ACCOUNT).text(text)


def test_agentcore_ids_and_addresses():
    text = "gateway_id = rl-data-tools-a1b2c3d4e5, engine rl_data_tools-ab_2c3d4e5, https://rl-data-tools-a1b2c3d4e5.gateway.example 192.0.2.7"
    assert root_mask.mask(text) == (
        "gateway_id = rl-data-tools-<suffix>, engine rl_data_tools-<suffix>, https://rl-data-tools-<suffix>.gateway.example <ip>"
    )


@pytest.mark.parametrize("text", [
    "Plan: 3 to add, 1 to change, 0 to destroy.",
    "batch=0a111122223333bc",  # a batch ID may hold 12 digits
    "rl-data-tools-logs rl-data-tools-traces rl-data-tools-abcdefghijk",
    "provider hashicorp/aws v6.75.0",
    "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1",
])
def test_it_leaves_the_rest(text):
    assert root_mask.mask(text) == text


def run(text: str, account: str | None, *arguments: str):
    env = {key: value for key, value in os.environ.items() if key != "MASK_ACCOUNT_ID"}
    env |= {"MASK_ACCOUNT_ID": account} if account else {}
    return subprocess.run([sys.executable, str(PATH), *arguments], input=text, env=env, capture_output=True, text=True, encoding="utf-8")


def test_the_command(tmp_path):
    (tmp_path / "log").write_text(f"x{ACCOUNT}y\n", encoding="utf-8")
    assert run("", ACCOUNT, str(tmp_path / "log")).stdout == "x<account>y\n"
    assert run(f"a {ACCOUNT}\nno newline {ACCOUNT}", None).stdout == "a <account>\nno newline <account>"


def test_a_wrong_account_stops_it_without_a_word_about_the_value():
    done = run("text", "12345")
    assert done.returncode == 2 and done.stdout == "" and "12345" not in done.stderr


def test_it_writes_each_line_at_once():
    process = subprocess.Popen([sys.executable, str(PATH)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    process.stdin.write("first\n")
    process.stdin.flush()
    assert process.stdout.readline() == "first\n"  # hangs if the output is held back until the end
    process.communicate()
