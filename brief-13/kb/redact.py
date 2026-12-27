"""Remove secrets and identifiers from a document before anything is written or embedded.

An embedding of a secret is a secret, and a vector index is hard to clean afterwards. So this runs on
the whole raw text, before the title is taken and before the text is split into chunks: a secret cut
in half by a chunk border would match no rule.

`rl_redact.py` is an unchanged copy of the rules of Brief 10 (`project50/rl_common/redact.py`; a test
pins its hash). They were written for logs. This module adds what the lab's documents need on top:
AWS account IDs, ARNs, tokens with a well-known prefix, and passwords in Markdown markup, which the
log rules miss because a `*`, a backtick or a table border stands between the name and the value.

The rules prefer a false positive to a leak. Git SHAs, image digests, UUIDs and the usual timestamps
stay readable, because a runbook without them is useless. A bare 12-digit number is always taken for an
account ID, so a time written as YYYYMMDDhhmm is lost.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable

from kb import rl_redact

_HEX = "[0-9a-fA-F]"
_MARKER = r"\[REDACTED:[a-z0-9-]+\]"
_NAME = (
    r"(?<![A-Za-z0-9_.-])[A-Za-z0-9_.-]*"
    r"(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key)[A-Za-z0-9_.-]*"
)
# A value worth hiding when only markup connects it to its name: 6 or more characters with a letter
# and a digit. Without this limit the first word of every description in a table would disappear.
_SECRET_WORD = r"(?=[^\s|`*]*[0-9])(?=[^\s|`*]*[A-Za-z])[^\s|`*\"'\[\]()<>]{6,}"

# Passwords in Markdown. They run before the log rules, which would take the "**" of "**Password:** x"
# for the value and leave x behind.
_MARKDOWN_RULES: list[tuple[str, re.Pattern[str]]] = [
    # **Password:** x, **Password**: x, `password`: x, password = **x**
    ("credential", re.compile(rf"(?i)({_NAME}[`*_]*[ \t]*[:=][`*_ \t]*){_SECRET_WORD}")),
    # | password | x |
    ("credential", re.compile(rf"(?i)(\|[ \t]*[`*]*{_NAME}[`*]*[ \t]*\|[ \t]*[`*]*){_SECRET_WORD}(?=[`*]*[ \t]*\|)")),
    # **Password:** x, also without a digit: a bold "Password" with a colon is a label, not a description
    ("credential", re.compile(r"(?i)(\*\*passw(?:or)?d(?::\*\*|\*\*:)[ \t]*)[^\s\"'<>$`|*\[\]]{6,}")),
]

# Forms that the rules below and the log rules let through (found by a review of this module). Group 1, where
# there is one, is the name and stays. No value may hold "[", so that a marker is never taken for a value.
_VALUE_REST = r"[^\s\"'<>$`|*\[\]]{6,}"
_EXTRA_RULES: list[tuple[str, re.Pattern[str]]] = [
    (
        "private-key",
        re.compile(
            r"(?s)-----BEGIN [A-Z0-9 ]*PRIVATE KEY BLOCK-----.*?(?:-----END[^\n]*|\Z)"
            r"|---- BEGIN SSH2 [A-Z ]*PRIVATE KEY ----.*?(?:---- END[^\n]*|\Z)"
            r"|PuTTY-User-Key-File.*?(?:Private-MAC:[^\n]*|\Z)"
        ),
    ),
    ("aws-key-id", re.compile(r"(?<![A-Z0-9])(?:AKIA|ASIA|ABIA|ACCA)[A-Z0-9]{16}(?![A-Z0-9])")),
    ("arn", re.compile(r"(?i)\barn(?::|%3A)(?:aws[a-z-]*|\$\{\w+\})(?::|%3A)[^\s\"'`|,;()\[\]]+(?<![.:])")),
    ("account-id", re.compile(r"(?i)(%3A)[0-9]{12}(?![0-9])")),
    (
        "account-id",
        re.compile(r"(?<![0-9])(?<![0-9][ \u00a0\u2013])(?:[0-9]{4}[ \u00a0\u2013]){2}[0-9]{4}(?![ \u00a0\u2013]?[0-9])"),
    ),
    (
        "email",
        re.compile(r"[\w.+'-]{1,64}(?:%40|&#64;| ?\[at\] ?)[\w-]{1,63}(?:\.[\w-]{1,63}){0,8}\.[A-Za-z]{2,}"),
    ),
    ("credential", re.compile(rf"(?i)(--(?:password|token|secret|api-key)(?:=|[ \t]+))(?!-){_VALUE_REST}")),
    ("credential", re.compile(rf"(?i)(\bPGPASSWORD(?:=|[ \t]+)){_VALUE_REST}")),
    ("credential", re.compile(rf"(?i)((?:heslo|passphrase|client_key)[\"'`*]*[ \t]*[:=][ \t\"'`*]*){_SECRET_WORD}")),
    ("credential", re.compile(r"(?i)(authorization:[ \t]*(?:basic|token)[ \t]+)[A-Za-z0-9_+/=.-]{8,}")),
    ("credential", re.compile(rf"(\bcurl\b[^\n]*?[ \t]-u[ \t]+[^\s:\[\]]+:){_VALUE_REST}")),
    ("url-password", re.compile(r"(://[^\s/@:\[\]]*:)[^\s/\[\]$<{]+(?=@[\w.-])")),
    (
        "api-key",
        re.compile(
            r"(?<![A-Za-z0-9])(?:hf_[A-Za-z0-9]{30,}|SG\.[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}"
            r"|xapp-[A-Za-z0-9-]{20,}|whsec_[A-Za-z0-9]{24,}|dckr_pat_[A-Za-z0-9_-]{20,})"
        ),
    ),
    ("api-key", re.compile(r"(?i)(X-Amz-Signature=)[0-9a-f]{64}")),
    # The command of the AWS CLI that stores a key has no "=" or ":" between the name and the value. The base64
    # rule takes most such values, but not one without a digit.
    (
        "aws-secret",
        re.compile(
            r"(?i)(\bconfigure[ \t]+set[ \t]+[\w.-]*aws_(?:secret_access_key|session_token)[ \t]+[\"']?)" + _VALUE_REST
        ),
    ),
]

# Order matters: an ARN contains an account ID, so the ARN goes first and whole.
_SHAPE_RULES: list[tuple[str, re.Pattern[str]]] = [
    # The log rules may already have replaced a part of the ARN, hence the marker inside it.
    ("arn", re.compile(rf"\barn:aws[a-z-]*:(?:{_MARKER}|[^\s\"'`|,;()\[\]])+(?<![.:])")),
    # GitHub: classic and app tokens, then fine-grained ones. Installation tokens may hold "." and "-".
    (
        "github-token",
        re.compile(r"(?<![A-Za-z0-9])(?:gh[pousr]_[A-Za-z0-9_.-]{16,}|github_pat_[A-Za-z0-9_]{16,})(?<!\.)"),
    ),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*")),
    (
        "api-key",
        re.compile(
            r"(?<![A-Za-z0-9])(?:"
            r"sk-[A-Za-z0-9_-]{20,}"  # Anthropic, OpenAI
            r"|[sr]k_live_[A-Za-z0-9]{16,}"  # Stripe
            r"|AIza[A-Za-z0-9_-]{35}"  # Google
            r"|xox[a-z]-[A-Za-z0-9-]{10,}"  # Slack
            r"|glpat-[A-Za-z0-9_-]{16,}"  # GitLab
            r"|gl(?:sa|c)_[A-Za-z0-9_+/=]{20,}"  # Grafana
            r"|npm_[A-Za-z0-9]{30,}"
            r"|pypi-[A-Za-z0-9_-]{30,}"
            r")"
        ),
    ),
    # IDs of IAM users, roles and similar. Not secret, but they lead to one account.
    ("aws-unique-id", re.compile(r"\b(?:AIDA|AROA|AGPA|AIPA|ANPA|ANVA|APKA)[0-9A-Z]{16,17}\b")),
]

# 12 digits, but not the last group of a UUID.
_ACCOUNT_ID = re.compile(rf"(?<![0-9])(?<!{_HEX}{{8}}-{_HEX}{{4}}-{_HEX}{{4}}-{_HEX}{{4}}-)[0-9]{{12}}(?![0-9])")
# 1234-5678-9012, as the AWS console prints it, but not the middle of a UUID.
_ACCOUNT_ID_DASHES = re.compile(
    rf"(?<![0-9A-Za-z])(?<!{_HEX}{{8}}-)[0-9]{{4}}-[0-9]{{4}}-[0-9]{{4}}(?![0-9A-Za-z])(?!-{_HEX}{{12}})"
)
_MAX_ROUNDS = 10


def _inside_hex_word(match: re.Match[str]) -> bool:
    """True for 12 digits inside a longer hexadecimal word: a git SHA or a digest, not an account."""
    text, start, end = match.string, match.start(), match.end()
    while start > 0 and text[start - 1].isalnum():
        start -= 1
    while end < len(text) and text[end].isalnum():
        end += 1
    word = text[start:end]
    return not word.isdigit() and re.fullmatch(f"{_HEX}+", word) is not None


def _one_round(text: str) -> tuple[str, Counter[str]]:
    counts: Counter[str] = Counter()

    def marker(kind: str, keep: Callable[[re.Match[str]], bool] | None = None) -> Callable[[re.Match[str]], str]:
        def replace(match: re.Match[str]) -> str:
            if keep and keep(match):
                return match.group(0)
            counts[kind] += 1
            name = match.group(1) if match.re.groups else ""  # group 1 is what stays: the name
            return f"{name}[REDACTED:{kind}]"

        return replace

    for kind, pattern in _MARKDOWN_RULES:
        text = pattern.sub(marker(kind), text)
    text, log_counts = rl_redact.redact(text)
    counts.update(log_counts)
    for kind, pattern in _SHAPE_RULES + _EXTRA_RULES:
        text = pattern.sub(marker(kind), text)
    text = _ACCOUNT_ID.sub(marker("account-id", _inside_hex_word), text)
    text = _ACCOUNT_ID_DASHES.sub(marker("account-id"), text)
    return text, counts


def redact_document(text: str) -> tuple[str, dict[str, int]]:
    """Return the redacted text and the number of replacements per kind.

    The rules repeat until nothing changes. A marker written by a late rule can complete the pattern of
    an early one, for example a token in the user part of a URL; without the loop a second call would
    still change the text.
    """
    counts: Counter[str] = Counter()
    for _ in range(_MAX_ROUNDS):
        text, found = _one_round(text)
        if not found:
            return text, dict(sorted(counts.items()))
        counts.update(found)
    raise RuntimeError(f"redaction did not settle after {_MAX_ROUNDS} rounds")
