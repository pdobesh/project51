"""Render the Cedar templates of the target `evidence` the way Terraform's templatefile does.

    python -m gateway.policies.render --check    exit 1 if a golden file differs
    python -m gateway.policies.render --write    rewrite the golden files

One template per tool, and in it one permit for the role rl-data-agent. The templates hold Cedar text and two
placeholders, each of them required, and no other template syntax:

    ${account_id}     the lab's account
    ${gateway_arn}    the ARN of the gateway rl-data-tools (exactly once per template)

The policies join those of Brief 14 in the one engine rl_data_tools, whose gateway stays in ENFORCE. Cedar
allows a call when any permit matches, so a template here names no action but evidence___*.

What they decide: who may call which tool, and that `days` is from 1 to 14. What they cannot: whether a batch
ID or a source is the incident's. The model loop checks that; the live function answers for any batch.

The golden files are in gateway/tests/rendered/, for account 111122223333 and a fixed gateway ARN.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

TEMPLATES = Path(__file__).resolve().parent
RENDERED = TEMPLATES.parent / "tests" / "rendered"
SUFFIX = ".cedar.tftpl"
TARGET = "evidence"

PLACEHOLDER = re.compile(r"\$\{([a-z_]+)\}")
PLACEHOLDERS = {"account_id", "gateway_arn"}

TEST_ACCOUNT = "111122223333"
TEST_GATEWAY_ARN = f"arn:aws:bedrock-agentcore:eu-north-1:{TEST_ACCOUNT}:gateway/rl-data-tools-abcdefghij"


def policy_names() -> list[str]:
    return sorted(path.name[: -len(SUFFIX)] for path in TEMPLATES.glob(f"*{SUFFIX}"))


def template(name: str) -> str:
    return (TEMPLATES / f"{name}{SUFFIX}").read_text(encoding="utf-8")


def render(name: str, *, account_id: str, gateway_arn: str) -> str:
    """The template with its placeholders filled. Refuses any template syntax templatefile would read
    differently: a directive (%{), an escaped interpolation ($${) or an unknown placeholder."""
    text = template(name)
    if "%{" in text or "$${" in text:
        raise ValueError(f"{name}: template directives and escapes are not allowed")
    if set(PLACEHOLDER.findall(text)) != PLACEHOLDERS or text.count("${gateway_arn}") != 1:
        raise ValueError(f"{name}: needs the placeholders {sorted(PLACEHOLDERS)}, the gateway ARN exactly once, and no other")
    filled = {"account_id": account_id, "gateway_arn": gateway_arn}
    rendered = PLACEHOLDER.sub(lambda match: filled[match.group(1)], text)
    if "${" in rendered:
        raise ValueError(f"{name}: an interpolation is left after rendering")
    return rendered


def render_for_tests(name: str) -> str:
    return render(name, account_id=TEST_ACCOUNT, gateway_arn=TEST_GATEWAY_ARN)


def golden_path(name: str) -> Path:
    return RENDERED / f"{name}.cedar"


def differences() -> list[str]:
    """Names whose golden file is missing, differs, or has no template."""
    names = policy_names()
    wrong = [
        name for name in names
        if not golden_path(name).is_file() or golden_path(name).read_text(encoding="utf-8") != render_for_tests(name)
    ]
    return wrong + sorted(path.stem for path in RENDERED.glob("*.cedar") if path.stem not in names)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="exit 1 if a golden file differs")
    mode.add_argument("--write", action="store_true", help="rewrite the golden files")
    args = parser.parse_args(argv)
    if args.write:
        RENDERED.mkdir(parents=True, exist_ok=True)
        for name in policy_names():
            golden_path(name).write_text(render_for_tests(name), encoding="utf-8", newline="\n")
            print(f"wrote {name}.cedar")
        return 0
    wrong = differences()
    for name in wrong:
        print(f"differs: {name}")
    print(f"{len(policy_names())} policies, {len(wrong)} differences")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
