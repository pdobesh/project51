"""Remove secrets and personal data from model output before it is recorded in a public repository.

Taken from Brief 10 (project50/rl_common/redact.py) with its rules unchanged, plus one rule for a bare
12-digit AWS account ID. A match becomes "[REDACTED:<kind>]". The rules are broad on purpose: a false
positive costs a little text, a false negative leaks a secret into a public recording. One false positive
costs more: the last group of a UUID can be all digits, and a query ID that the model cites as evidence has
to stay whole.

The agent works on the cleaned answer, and a replay reads it as it was recorded and does not clean it again. So
no replay can notice a change here, and this file is in the configuration hash.
"""

from __future__ import annotations

import re
from collections import Counter

KEEP = ("output", "stopReason", "usage", "metrics", "error")
_B64 = "A-Za-z0-9+/"
_NAME = r"[A-Za-z0-9_.-]*(?:password|passwd|secret|token|api[_-]?key|access[_-]?key)[A-Za-z0-9_.-]*"
_UUID_HEAD = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
_VALUE = r"""[\"']?[ \t]*[:=][ \t]*[\"']?((?!\[REDACTED)[^\s\"',;]+)"""

# (kind, pattern, group to replace). Group 0 replaces the whole match. Order matters: a PEM block is
# removed whole before the base64 rule could see its lines, and key IDs go before the generic rules.
_RULES: list[tuple[str, re.Pattern[str], int]] = [
    (
        "private-key",
        re.compile(
            r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)",
            re.DOTALL,
        ),
        0,
    ),
    # A dot is part of a number only with a digit on its other side: 0.123456789012 stays, an ID at the end of a
    # sentence or at the start of a host name goes. In a URL the character before the ID can be escaped: %3A.
    ("account-id", re.compile(rf"(?:(?<![0-9A-Za-z])|(?<=%[0-9A-Fa-f]{{2}}))(?<![0-9]\.)(?<!{_UUID_HEAD})[0-9]{{12}}(?![0-9A-Za-z])(?!\.[0-9])"), 0),
    ("aws-key-id", re.compile(r"\b(?:AKIA|ASIA|ABIA|ACCA)[0-9A-Z]{16}\b"), 0),
    ("aws-secret", re.compile(r"(?i)\baws_secret_access_key" + _VALUE), 1),
    ("bearer", re.compile(r"(?i)\bBearer[ \t]+((?!\[REDACTED)[A-Za-z0-9._~+/=-]{8,})"), 1),
    ("credential", re.compile(r"(?i)(?<![A-Za-z0-9_.-])(?:" + _NAME + r"|pwd)" + _VALUE), 1),
    ("url-password", re.compile(r"\b[A-Za-z][A-Za-z0-9+.-]*://[^\s:/@]+:((?!\[REDACTED)[^\s@/]+)@"), 1),
    # "(?!~)" keeps systemd journal files such as system@0005f1...-7e8f....journal~ readable.
    ("email", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b(?!~)"), 0),
    (
        "base64",
        re.compile(
            rf"(?<![{_B64}])"
            rf"(?=[{_B64}]*[A-Z])(?=[{_B64}]*[a-z])(?=[{_B64}]*[0-9])"
            rf"[{_B64}]{{40,}}={{0,2}}(?![{_B64}=])"
        ),
        0,
    ),
]


def redact(text: str) -> tuple[str, dict[str, int]]:
    """Return the redacted text and the number of replacements per kind."""
    counts: Counter[str] = Counter()
    for kind, pattern, group in _RULES:
        marker = f"[REDACTED:{kind}]"

        def replace(match: re.Match[str], kind: str = kind, marker: str = marker, group: int = group) -> str:
            counts[kind] += 1
            if group == 0:
                return marker
            whole, base = match.group(0), match.start(0)
            start, end = match.span(group)
            return whole[: start - base] + marker + whole[end - base :]

        text = pattern.sub(replace, text)
    return text, dict(counts)


def number_text(value: int | float) -> str:
    """A number as the text to redact: 111122223333.0 is the same account as 111122223333."""
    return str(int(value)) if isinstance(value, float) and value.is_integer() else str(value)


def redact_text(text: str) -> str:
    """Return only the redacted text."""
    return redact(text)[0]


def clean_response(raw: dict) -> tuple[dict, dict]:
    """Keep the documented fields and redact every text in them.

    The model writes the input of a tool call, so its keys and its numbers are model text too: an account ID
    can be a key, or a number without quotes.
    """
    counts: dict[str, int] = {}

    def clean(text: str) -> str:
        text, found = redact(text)
        for kind, n in found.items():
            counts[kind] = counts.get(kind, 0) + n
        return text

    def walk(value):
        if isinstance(value, str):
            return clean(value)
        if isinstance(value, dict):
            return {clean(k): walk(v) for k, v in value.items()}
        if isinstance(value, list):
            return [walk(v) for v in value]
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            text = number_text(value)
            return clean(text) if redact(text)[1] else value
        return value

    return walk({k: raw[k] for k in KEEP if k in raw}), counts
