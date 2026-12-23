"""What the probe may write into this public repository (reference-data-stack.md, section 5.6).

Two nets behind the allow-list of probe_calls.py: Masker replaces private text in everything that is recorded,
and write_evidence refuses to write a file in which find_private still finds something.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from pathlib import Path

# Masker and find_private share these patterns, so masked text always passes the scan.
_ARN = re.compile(r"(?<![A-Za-z0-9])arn:(?:[^\s\"'`()\[\]{}]*[^\s\"'`()\[\]{}.,;:])?")
_S3_PATH = re.compile(r"(?i)s3[an]?://(?:[^\s\"'`()\[\]{}]*[^\s\"'`()\[\]{}.,;:])?")
# Access keys (AKIA, ASIA) and the unique IDs of IAM users and roles, which have the same form.
_KEY_ID = re.compile(r"(?<![A-Z0-9])(?:AKIA|ASIA|ABIA|ACCA|AROA|AIDA)[A-Z0-9]{12,}")
_EMAIL = re.compile(r"[\w.%+-]+@[\w-]+(?:\.[\w-]+)+")
# The user name in a home folder: an error about a missing file or certificate can hold the whole path.
_HOME = re.compile(r"(?i)[\\/](?:users|home)[\\/]+(?:[^\\/\r\n\"'<>|:*?]+(?=[\\/])|[^\\/\s\"'<>|:*?]+)")
_UUID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
# "Request ID: 4442587FB7D0A2F9; S3 Extended Request ID: ...", as Athena quotes an error of S3.
_REQUEST_ID = re.compile(r"(?i)(?:request|host)[ _-]?id[\"'\\]*\s*[:=][\s\"'\\]*[A-Za-z0-9+/=_-]{8,}")
# "Lone": a batch ID is 16 hex characters and can hold 12 digits in a row (section 4.2).
_TWELVE_DIGITS = re.compile(r"(?<![0-9A-Fa-f])[0-9]{12}(?![0-9A-Fa-f])")

_OWN_PREFIXES = ("rl-data-", "rl_data_", "rl_probe", "/rl/data/", "rl_pr_")
_OWN_DATABASES = {"rl_raw", "rl_stg", "rl_core", "rl_mart", "rl_ops", "rl_serve"}


class UnsafeEvidence(Exception):
    """The evidence still holds private text. The message names the rules, never the text."""


def _account_pattern(account: str | None) -> re.Pattern | None:
    """The known account ID, also in the form 1111-2222-3333 that the console shows."""
    if not account:
        return None
    parts = (account[:4], account[4:8], account[8:])
    return re.compile("-?".join(re.escape(part) for part in parts))


class Masker:
    """Replaces private text. `account` may be None as long as the account is not known."""

    def __init__(self, account: str | None):
        # The order matters: whole IDs, ARNs and paths go first, and a UUID can end in twelve digits.
        self._rules = [
            (_REQUEST_ID, "<request id>"),
            (_ARN, "<arn>"),
            (_S3_PATH, "<s3 path>"),
            (_KEY_ID, "<key id>"),
            (_EMAIL, "<e-mail>"),
            (_HOME, "/<home>"),
            (_UUID, "<id>"),
        ]
        known = _account_pattern(account)
        if known:
            self._rules.append((known, "<account>"))
        self._rules.append((_TWELVE_DIGITS, "<account>"))

    def text(self, value: str) -> str:
        for pattern, replacement in self._rules:
            value = pattern.sub(replacement, value)
        return value


def find_private(text: str, account: str | None) -> list[str]:
    """Names of the rules that match, never the matched text."""
    rules = [
        ("account", _account_pattern(account)),
        ("12 digits", _TWELVE_DIGITS),
        ("arn", _ARN),
        ("access key", _KEY_ID),
        ("e-mail", _EMAIL),
        ("s3 path", _S3_PATH),
        ("home folder", _HOME),
        ("request id", _REQUEST_ID),
    ]
    return [name for name, pattern in rules if pattern and pattern.search(text)]


def write_evidence(folder: Path, name: str, record: dict, account: str | None) -> Path:
    """Writes the record as JSON and returns the path. Never overwrites a file; adds -2, -3 instead."""
    text = json.dumps(record, indent=2, ensure_ascii=False) + "\n"
    found = find_private(text, account)
    if found:
        raise UnsafeEvidence("not written, the record still matches: " + ", ".join(found))
    folder.mkdir(parents=True, exist_ok=True)
    number = 1
    while True:
        path = folder / (f"{name}.json" if number == 1 else f"{name}-{number}.json")
        try:
            with path.open("x", encoding="utf-8", newline="\n") as file:
                file.write(text)
            return path
        except FileExistsError:
            number += 1


def error_facts(exc: Exception, masker: Masker) -> dict:
    """Code, masked message and HTTP status. A botocore ClientError is known by its `response`."""
    response = getattr(exc, "response", None)
    if not isinstance(response, dict):
        return {"code": type(exc).__name__, "message": masker.text(str(exc)), "http_status": None}
    error = response.get("Error") or {}
    status = (response.get("ResponseMetadata") or {}).get("HTTPStatusCode")
    return {
        "code": masker.text(str(error.get("Code") or type(exc).__name__)),
        "message": masker.text(str(error.get("Message") or "")),
        "http_status": status if isinstance(status, int) else None,
    }


def own_names(names: Iterable[str], masker: Masker) -> dict:
    """How many names there are, and only those that belong to this project."""
    everything = [str(name) for name in names]
    ours = [name for name in everything if name in _OWN_DATABASES or name.startswith(_OWN_PREFIXES)]
    return {"count": len(everything), "ours": sorted(masker.text(name) for name in ours)}
