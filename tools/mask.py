#!/usr/bin/env python3
"""Replace private text in everything a workflow publishes: job logs, summaries, pull request comments.

    some command 2>&1 | python tools/mask.py          line by line, so a long run shows its progress
    python tools/mask.py build.log                    a file, or several

MASK_ACCOUNT_ID (set by tools/oidc_env.sh) is the account ID to hide wherever it stands, also in the form
1111-2222-3333. Without it only lone groups of 12 digits are replaced. The rules are those of
brief-11/tools/probe_safety.py, plus the IDs of AgentCore gateways and policy engines and IPv4 addresses;
brief-11/tests/test_mask.py compares the two. "::add-mask::" is not enough: it works in the job log only, not in
text that is sent to the GitHub API.

A pipe hides the exit code of the command before it: use `set -o pipefail`. Standard library only, because it runs
in jobs with AWS access.
"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Iterable, Iterator

_NOT_IN_NAME = r"\s\"'`()\[\]{}"
RULES = [
    (re.compile(r"(?i)(?:request|host)[ _-]?id[\"'\\]*\s*[:=][\s\"'\\]*[A-Za-z0-9+/=_-]{8,}"), "<request id>"),
    (re.compile(rf"(?<![A-Za-z0-9])arn:(?:[^{_NOT_IN_NAME}]*[^{_NOT_IN_NAME}.,;:])?"), "<arn>"),
    (re.compile(rf"(?i)s3[an]?://(?:[^{_NOT_IN_NAME}]*[^{_NOT_IN_NAME}.,;:])?"), "<s3 path>"),
    (re.compile(r"(?<![A-Z0-9])(?:AKIA|ASIA|ABIA|ACCA|AROA|AIDA)[A-Z0-9]{12,}"), "<key id>"),
    (re.compile(r"[\w.%+-]+@[\w-]+(?:\.[\w-]+)+"), "<e-mail>"),
    (re.compile(r"(?i)[\\/](?:users|home)[\\/]+(?:[^\\/\r\n\"'<>|:*?]+(?=[\\/])|[^\\/\s\"'<>|:*?]+)"), "/<home>"),
    (re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"), "<id>"),
    # The forms that brief-15/infra/15-triage/variables.tf accepts: the name and ten random characters.
    (re.compile(r"(?<![A-Za-z0-9])(rl-data-tools)-[0-9a-z]{10}(?![0-9A-Za-z])"), r"\1-<suffix>"),
    (re.compile(r"(?<![A-Za-z0-9])(rl_data_tools)-[0-9a-z_]{10}(?![0-9A-Za-z_])"), r"\1-<suffix>"),
    (re.compile(r"(?<![0-9.])(?:[0-9]{1,3}\.){3}[0-9]{1,3}(?![0-9]|\.[0-9])"), "<ip>"),
]
# "Lone": a batch ID is 16 hex characters and can hold 12 digits in a row (reference-data-stack.md, 4.2).
TWELVE_DIGITS = re.compile(r"(?<![0-9A-Fa-f])[0-9]{12}(?![0-9A-Fa-f])")
ACCOUNT = "<account>"


def account_pattern(account: str) -> re.Pattern:
    if not re.fullmatch(r"[0-9]{12}", account):
        raise ValueError("MASK_ACCOUNT_ID is not 12 digits")  # never the value
    return re.compile("-?".join((account[:4], account[4:8], account[8:])))


def mask(text: str, account: str | None = None) -> str:
    known = account_pattern(account) if account else None
    for pattern, replacement in RULES:
        text = pattern.sub(replacement, text)
    if known:
        text = known.sub(ACCOUNT, text)
    return TWELVE_DIGITS.sub(ACCOUNT, text)


def masked_lines(lines: Iterable[str], account: str | None) -> Iterator[str]:
    for line in lines:
        yield mask(line, account)


def main(argv: list[str]) -> int:
    account = os.environ.get("MASK_ACCOUNT_ID") or None
    try:
        mask("", account)
    except ValueError as error:
        print(f"mask.py: {error}", file=sys.stderr)
        return 2
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    if not argv:
        for line in masked_lines(sys.stdin, account):
            print(line, end="", flush=True)
        return 0
    for path in argv:
        with open(path, encoding="utf-8", errors="replace") as file:
            for line in masked_lines(file, account):
                print(line, end="")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
