"""mask(): text that may go into a public repository (docs/lab-settings.md, "Never in Git").

Replaced: AWS access key IDs, the account ID, the ID suffix of a gateway, a policy engine and its policies,
request IDs, role session names and IAM user names (a person often puts their own name there), e-mail addresses
and the user name in a home path. Mask first and cut afterwards: half an account ID no longer looks like one.
Kept: evidence IDs (ev:athena:<query id>). They have the form of a request ID, and an answer is worth nothing without them. A query
ID names one execution in the account's Athena history and opens nothing without credentials.
"""

from __future__ import annotations

import re

_UUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
_EVIDENCE = re.compile(rf"(ev:athena:{_UUID})")
# The order matters. A session name can be an e-mail address or a UUID, so it goes before both. Request IDs go
# before the account: the last group of one can be twelve digits. No replacement matches a rule again.
_RULES = (
    (re.compile(r"\b(?:AKIA|ASIA|ABIA|ACCA)[0-9A-Z]{16}\b"), "<access-key-id>"),
    (re.compile(r"(\bassumed-role/[\w+=,.@-]+)/[\w+=,.@-]+"), r"\1/<session>"),
    (re.compile(r"(\barn:aws:iam::(?:\d{12}|<account>):user)/[\w+=,.@/-]+"), r"\1/<user>"),
    (re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"), "<email>"),
    (re.compile(r"(?i)\b([a-z]:[\\/]+users[\\/]+)[^\\/\r\n\"'<>|:*?]+"), r"\1<user>"),
    # Also below a mounted drive (/mnt/c/Users), in a file URL and in a network path of WSL (//wsl.localhost/Ubuntu/home).
    (re.compile(r"(?i)((?:(?<![\w/\\.-])|:[\\/]{2,}[^\\/\s]*|[\\/]{2,}[\w.$-]+[\\/]+[\w.-]+)[\\/]+(?:(?:mnt[\\/]+)?[a-z][\\/]+)?(?:home|users)[\\/]+)[^\\/\s\"'<>]+"), r"\1<user>"),
    (re.compile(rf"\b{_UUID}\b"), "<request-id>"),
    (re.compile(r"\b(rl-[a-z-]*tools[a-z-]*)-[a-z0-9]{10}\b"), r"\1-<suffix>"),
    (re.compile(r"\b((?:rl_[a-z_]*tools|metric_[a-z_]+))-[a-z0-9_]{10}\b"), r"\1-<suffix>"),
    # The first branch keeps a number with exactly 12 decimal places as it is. It must stand alone: digits and a
    # dot inside a name (eu-central-1.<id>) or before a further label (1.<id>.dkr) hide no account ID.
    (re.compile(r"(?<![\w.-])(-?\d{1,11}\.\d{12})(?!\w|\.\w)|(?<![0-9A-Za-z])\d{12}(?![0-9A-Za-z])"),
     lambda match: match[1] or "<account>"),
)


def mask(text: str) -> str:
    parts = _EVIDENCE.split(text)
    for index in range(0, len(parts), 2):  # the odd parts are evidence IDs
        for pattern, replacement in _RULES:
            parts[index] = pattern.sub(replacement, parts[index])
    return "".join(parts)


def mask_tree(value: object) -> object:
    """The same value with every string masked, the keys of objects included."""
    if isinstance(value, str):
        return mask(value)
    if isinstance(value, dict):
        return {mask_tree(key): mask_tree(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [mask_tree(item) for item in value]
    return value
