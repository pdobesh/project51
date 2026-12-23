"""Remove secrets and personal data from evidence text.

Moved unchanged in its rules from Brief 5 (`project45/triage-agent/redact.py`). Every tool result
goes through redact() inside the tool function, before it is returned (CLAUDE.md, agent and tool
rules), because the gateway log stores request and response bodies. A match becomes
"[REDACTED:<kind>]". Where a secret follows a name, such as "password=..." or
"aws_secret_access_key = ...", the name stays and only the value is replaced, so the model still
sees that a credential was there.

The rules are deliberately broad: a false positive costs a little evidence, a false negative leaks a
secret into a public recording. Two narrowings keep useful evidence: a value must sit on the same
line as its name, and a long base64 run counts only if it mixes upper case, lower case and digits,
so paths, image digests, git SHAs and container IDs stay readable.
"""

from __future__ import annotations

import re
from collections import Counter

_B64 = "A-Za-z0-9+/"
_NAME = r"[A-Za-z0-9_.-]*(?:password|passwd|secret|token|api[_-]?key|access[_-]?key)[A-Za-z0-9_.-]*"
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


def redact_text(text: str) -> str:
    """Return only the redacted text."""
    return redact(text)[0]
