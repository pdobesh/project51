"""mask(): text that may go into a public repository (docs/lab-settings.md, "Never in Git").

Replaced: AWS access key IDs, the account ID, the ID suffix of a gateway and request IDs. Kept: evidence IDs
(ev:athena:<query id>). They have the form of a request ID, and an answer is worth nothing without them. A query
ID names one execution in the account's Athena history and opens nothing without credentials.
"""

from __future__ import annotations

import re

_UUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
_EVIDENCE = re.compile(rf"(ev:athena:{_UUID})")
# Request IDs go first: the last group of one can be twelve digits, which the account rule would take.
_RULES = (
    (re.compile(r"\b(?:AKIA|ASIA|ABIA|ACCA)[0-9A-Z]{16}\b"), "<access-key-id>"),
    (re.compile(rf"\b{_UUID}\b"), "<request-id>"),
    (re.compile(r"\b(rl-[a-z-]*tools[a-z-]*)-[a-z0-9]{10}\b"), r"\1-<suffix>"),
    (re.compile(r"(?<![0-9A-Za-z])\d{12}(?![0-9A-Za-z])"), "<account>"),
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
