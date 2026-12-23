#!/usr/bin/env python3
"""Mask what must not reach the public repository in the evidence of a data drill.

    python tools/redact.py <file or folder> [...] --out <folder>    # write masked copies
    python tools/redact.py --check <file or folder> [...]           # exit 1 if something is left

Every value is replaced by the name of its kind:

    <account-id>    an AWS account ID, alone, in an ARN or in a bucket name (not the documentation account)
    <aws-key-id>    an access key ID or another ID of the same form (AKIA..., ASIA..., AROA...)
    <aws-secret>    40 characters that look like a secret access key
    <token>         an AWS session token, a GitHub, Slack or API token, a JWT
    <secret>        the value of a key such as password, secret, token, authorization
    <signature>     the signature, the credential and the token in a presigned URL
    <private-key>   a private key block
    <requester>     the field requester of an S3 event
    <source-ip>     the field sourceIPAddress (CloudTrail) or source-ip-address (S3 event)
    <principal>     principalId, userName, the session name of an assumed role, the name of an IAM user
    <email>         an e-mail address
    <ip>            an IPv4 or IPv6 address, except loopback
    <user>          the user name in a Windows or Unix home path

Kept, because the evidence needs it: execution names, query IDs and other UUIDs, digests, batch IDs, snapshot
IDs, timestamps. Twelve digits inside a hex word of 16 or more characters are part of a digest or a batch ID.

A JSON file, or a line that is JSON, is read as JSON: strings are decoded, also JSON inside a string (the input
and output in a Step Functions history), and fields are found by name. The layout stays as it was. Everything
else is masked as text. When in doubt the tool masks: a lost value can be looked up again, a published one
cannot be taken back.

The input is never changed. The same input gives the same bytes, always with LF line ends. A file that is not
UTF-8 text is an error. Messages name the file, the line and the kind, never the value.

Exit codes: 0 done or clean, 1 --check found something, 2 a file or a folder cannot be used.
Standard library only.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import re
import sys
from collections import Counter
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import NamedTuple

DOCUMENTATION_ACCOUNT = "111122223333"  # the account ID of the AWS documentation, used in all tests

KINDS = ("account-id", "aws-key-id", "aws-secret", "email", "ip", "principal", "private-key", "requester",
         "secret", "signature", "source-ip", "token", "user")
PLACEHOLDER = re.compile("<(?:" + "|".join(KINDS) + ")>")


class RedactError(Exception):
    """The input or the target cannot be used. The message holds no value from a file."""


# --- patterns ------------------------------------------------------------------------------------
# A pattern masks its group v or w, or the whole match when it has neither.

_NOT_DONE = "(?!" + PLACEHOLDER.pattern + ")"
# The start of a word. Text that is not valid JSON can still hold \n escapes and URL-encoded characters.
_START = r"(?:(?<![0-9A-Za-z])|(?<=\\[nrt])|(?<=%[0-9A-Fa-f]{2}))"
# From the end of a key to its value: "key": "value", key=value, \"key\": \"value\".
_SEP = r"\\*[\"']?[ \t]*[:=][ \t]*"
_VALUE = (r"(?:(?P<q>\\*[\"'])" + _NOT_DONE + r"(?P<v>(?:(?!(?P=q))(?:\\.|[^\r\n]))+)"
          r"|" + _NOT_DONE + r"(?!\\|(?:true|false|null|none)\b)(?P<w>[^\s\"',;&{}\[\]()]+))")

# Only the end of the key counts: sessionToken is a secret, tokens_total and cost_per_token are measurements.
_SECRET_NAME = (r"(?:secret|secret[_-]?(?:string|value|binary)|password|passwd|passphrase|credentials?|signature"
                r"|(?<!per)(?<!per[_-])token|(?:secret|private|api|access|signing)[_-]?(?:access[_-]?)?key(?:[_-]?id)?)")
_WHOLE_LINE_NAME = r"(?:authorization|cookie)"  # the value has several words
SECRET_KEY = re.compile("(?i)(?:" + _SECRET_NAME + "|" + _WHOLE_LINE_NAME + r")\Z")

FIELDS = {  # lower case, without separators
    "requester": "requester",
    "sourceipaddress": "source-ip",
    "sourceip": "source-ip",
    "principalid": "principal",
    "username": "principal",
}

_PATH_SEP = r"(?:[\\/]+|%5[Cc]|%2[Ff])"
_COLON = r"(?::|%3[Aa])"
_SESSION = r"(?P<v>[\w+=,.@-]*[\w+=@-])"

PRIVATE_KEY = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S)
# Digests, UUIDs and long fractions are matched first and kept (no group v), so their digits are never looked at.
ACCOUNT = re.compile(
    _START + r"(?:[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}|(?=[0-9]*[A-Fa-f])[0-9A-Fa-f]{16,})(?![0-9A-Za-z])"
    r"|(?<![0-9A-Za-z.])[0-9]+\.[0-9]{12}(?:[eE][-+]?[0-9]+)?(?=Z?(?![0-9A-Za-z_-]|\.[0-9A-Za-z]))"
    r"|(?<![0-9])(?P<v>[0-9]{12}|[0-9]{4}-[0-9]{4}-[0-9]{4})(?![0-9])")


def _is_account(value: str) -> bool:
    return value.replace("-", "") != DOCUMENTATION_ACCOUNT


def _is_secret_access_key(value: str) -> bool:
    """Mixed case and digits. A Git commit has 40 characters too, but in one case."""
    return all(re.search(group, value) for group in ("[a-z]", "[A-Z]", "[0-9]")) and not re.fullmatch("[0-9A-Fa-f]+", value)


def _is_ipv4(value: str) -> bool:
    parts = [int(part) for part in re.split("[.-]", value)]
    return max(parts) <= 255 and parts[0] != 127 and any(parts)


def _is_ipv6(value: str) -> bool:
    try:
        address = ipaddress.IPv6Address(value)
    except ValueError:
        return False  # a time such as 10:15:00
    # "::add" starts a GitHub workflow command and "a::b" is code. A public address always holds a digit.
    groups = [group for group in value.split(":") if group]
    return not address.is_loopback and len(groups) >= 2 and any(c.isdigit() for c in value)


# The order matters: a whole value first (a presigned URL, a field), then the parts found in free text.
RULES: list[tuple[str, re.Pattern[str], Callable[[str], bool] | None]] = [
    ("private-key", PRIVATE_KEY, None),
    ("signature", re.compile(r"(?i)(?<![0-9A-Za-z])(?:X-Amz-(?:Signature|Credential|Security-Token)|Signature|AWSAccessKeyId)"
                             r"(?:=|%3D)" + _NOT_DONE + r"(?P<v>(?:(?!%26)[^&\s\"'<>\\])+)"), None),
    ("secret", re.compile("(?i)" + _WHOLE_LINE_NAME + _SEP + r"\\*[\"']?" + _NOT_DONE
                          + r"(?P<v>[^\"'\\\s][^\"'\\\r\n]*)"), None),
    ("secret", re.compile("(?i)" + _SECRET_NAME + _SEP + _VALUE), None),
    ("secret", re.compile(r"(?i)\bbearer[ \t]+(?P<v>[A-Za-z0-9._~+/=-]{16,})"), None),
    ("requester", re.compile(r"(?i)(?<![0-9A-Za-z])requester" + _SEP + _VALUE), None),
    ("source-ip", re.compile(r"(?i)source[_-]?ip(?:[_-]?address)?" + _SEP + _VALUE), None),
    ("principal", re.compile(r"(?i)(?:principal[_-]?id|user[_-]?name)" + _SEP + _VALUE), None),
    ("principal", re.compile("(?i)assumed-role" + _PATH_SEP + r"[\w+=,.@-]+?" + _PATH_SEP + _SESSION), None),
    ("principal", re.compile(_COLON + "iam" + _COLON + "{2}[^:%\\s]*" + _COLON + "user" + _PATH_SEP
                             + r"(?P<v>[\w+=,.@/-]*[\w+=@-])"), None),
    ("principal", re.compile("AROA[A-Z0-9]{12,}:" + _SESSION), None),
    ("token", re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|xox[abeprs]-[A-Za-z0-9-]{10,}"
                         r"|(?<![0-9A-Za-z])sk-[A-Za-z0-9_-]{20,}|eyJ[\w-]{10,}\.eyJ[\w-]{10,}\.[\w-]*"
                         r"|(?<![0-9A-Za-z])(?:IQoJ|FwoG|FQoG|AQoD)[A-Za-z0-9+/=%_-]{60,}"), None),
    ("aws-key-id", re.compile("(?<![A-Z0-9])(?:AKIA|ASIA|ABIA|ACCA|AGPA|AIDA|AIPA|ANPA|ANVA|AROA)[A-Z0-9]{12,}"), None),
    ("aws-secret", re.compile(r"(?<![0-9A-Za-z/+_%.-])[A-Za-z0-9/+]{40}(?![0-9A-Za-z/+=_%-]|\.[0-9A-Za-z])"),
     _is_secret_access_key),
    ("email", re.compile(r"(?<![\w.%+-])[\w.%+-]+(?:@|%40)(?:[\w-]+\.)+[^\W\d_]{2,}"), None),
    ("user", re.compile(r"(?i)(?<![\\/])" + _PATH_SEP + "(?:users|home)" + _PATH_SEP
                        # A name with spaces is only one when a separator follows it directly.
                        + r"(?P<v>[^\\/\s\"<>|:*?%]+(?: [^\\/\s\"<>|:*?%]+){0,3}(?=" + _PATH_SEP + r")|[^\\/\s\"'<>|:*?%]+)"), None),
    ("ip", re.compile(r"(?<![0-9])(?<![0-9]\.)(?:[0-9]{1,3}\.){3}[0-9]{1,3}(?![0-9]|\.[0-9])"), _is_ipv4),
    ("ip", re.compile(r"(?<![0-9A-Za-z])(?:ec2|ip)-(?P<v>[0-9]{1,3}(?:-[0-9]{1,3}){3})(?![0-9])"), _is_ipv4),
    ("ip", re.compile(r"(?:(?<![0-9A-Za-z:])|(?<=\\[nrt]))(?:[0-9A-Fa-f]{0,4}:){2,7}(?:[0-9A-Fa-f]{1,4}|(?<=::))"
                      r"(?![0-9A-Za-z]|:[0-9A-Fa-f])"), _is_ipv6),
    ("account-id", ACCOUNT, _is_account),
]


# --- masking -------------------------------------------------------------------------------------

_ESCAPED_ASCII = re.compile(r"(?<!\\)\\+u00([2-7][0-9A-Fa-f])")
_JSON_TOKEN = re.compile(r'"(?:[^"\\]|\\.)*"|[{}\[\]:,]|[^\s"{}\[\]:,]+|\s+')


def _apply(kind: str, pattern: re.Pattern[str], wanted: Callable[[str], bool] | None, text: str, found: list[str]) -> str:
    groups = [name for name in ("v", "w") if name in pattern.groupindex]

    def replace(match: re.Match[str]) -> str:
        group: str | int = next((name for name in groups if match.group(name) is not None), 0)
        if (groups and group == 0) or (wanted and not wanted(match.group(group))):
            return match.group()
        found.append(kind)
        start, end = match.span(group)
        return f"{text[match.start():start]}<{kind}>{text[end:match.end()]}"

    return pattern.sub(replace, text)


def _is_json(text: str) -> bool:
    if not text.lstrip().startswith(("{", "[", '"')):
        return False
    try:
        json.loads(text)
    except (ValueError, RecursionError):
        return False
    return True


def mask_text(text: str) -> tuple[str, list[str]]:
    """One line or one decoded string: the masked text and the kind of everything that was masked."""
    if _is_json(text):
        masked, findings = _mask_json(text)
        return masked, [kind for _, kind in findings]
    found: list[str] = []
    # JSON that was cut short can hide an @ or a digit behind \u00xx.
    masked = _ESCAPED_ASCII.sub(lambda m: m.group() if m.group(1).lower() in ("22", "5c") else chr(int(m.group(1), 16)), text)
    for kind, pattern, wanted in RULES:
        masked = _apply(kind, pattern, wanted, masked, found)
    return (masked, found) if found else (text, found)


def _field_kind(key: str) -> str | None:
    """What the value of this JSON key is, whatever it looks like."""
    plain = re.sub("[^a-z0-9]", "", key.lower())
    return FIELDS.get(plain) or ("secret" if SECRET_KEY.search(key) else None)


def _mask_json(text: str) -> tuple[str, list[tuple[int, str]]]:
    """Valid JSON. Works token by token, so layout, key order and number formats stay as they are."""
    out: list[str] = []
    findings: list[tuple[int, str]] = []
    line = 1
    containers: list[tuple[bool, str | None]] = []  # is it an object, and the kind of everything inside
    key_next = False
    kind: str | None = None  # of the next value

    for match in _JSON_TOKEN.finditer(text):
        token = match.group()
        if token.isspace():
            line += token.count("\n")
        elif token in "{[":
            containers.append((token == "{", kind))
            key_next = token == "{"
        elif token in "}]":
            containers.pop()
            key_next = False
        elif token == ",":
            key_next, kind = containers[-1]
        elif token == ":":
            key_next = False
        else:
            is_string = token.startswith('"')
            value = json.loads(token) if is_string else token
            if kind and not key_next:
                empty = not value or bool(PLACEHOLDER.fullmatch(value)) if is_string else value in ("null", "true", "false")
                masked, kinds = (value, []) if empty else (f"<{kind}>", [kind])
            else:
                masked, kinds = mask_text(value)
            if is_string and key_next:
                kind = _field_kind(value) or containers[-1][1]
            if kinds:
                findings += [(line, found) for found in kinds]
                token = json.dumps(masked)
        out.append(token)
    return "".join(out), findings


def mask(text: str) -> tuple[str, list[tuple[int, str]]]:
    """A whole file: the masked text with LF line ends, and (line, kind) of everything that was masked."""
    text = text.replace("\r\n", "\n")
    mark = "\ufeff" if text.startswith("\ufeff") else ""  # Windows PowerShell writes it
    text = text[len(mark):]
    if _is_json(text):
        masked, findings = _mask_json(text)
        return mark + masked, findings

    findings = []

    def key_block(match: re.Match[str]) -> str:
        findings.append((text.count("\n", 0, match.start()) + 1, "private-key"))
        return "<private-key>" + "\n" * match.group().count("\n")  # the lines after it keep their numbers

    lines = PRIVATE_KEY.sub(key_block, text).split("\n")
    for number, line in enumerate(lines, 1):
        lines[number - 1], kinds = mask_text(line)
        findings += [(number, kind) for kind in kinds]
    return mark + "\n".join(lines), sorted(findings)


# --- files ---------------------------------------------------------------------------------------

class Source(NamedTuple):
    path: Path
    name: str   # below the target folder, with /
    shown: str  # in messages: masked, because the output of a job can be public


def _shown(path: Path, name: str = "") -> str:
    """The path as seen from the working folder. Outside of it only the last part, without the way there."""
    try:
        shown = path.resolve().relative_to(Path.cwd().resolve()).as_posix()
    except ValueError:
        shown = path.resolve().name
    return mask_text(f"{shown}/{name}" if name else shown)[0]


def collect(paths: list[str]) -> list[Source]:
    """Every file of the input. Nothing is left out in silence."""
    out = []
    for given in map(Path, paths):
        if given.is_symlink():
            raise RedactError(f"{_shown(given)}: is a link, name the file or folder itself")
        if given.is_dir():
            inside = sorted((p.relative_to(given).as_posix(), p) for p in given.rglob("*"))
            files = [Source(path, name, _shown(given, name)) for name, path in inside if path.is_symlink() or not path.is_dir()]
            if not files:
                raise RedactError(f"{_shown(given)}: holds no file")
            out += files
        elif given.exists():
            out.append(Source(given, given.name, _shown(given)))
        else:
            raise RedactError(f"{_shown(given)}: does not exist")
    return out


def read(source: Source) -> str:
    if source.path.is_symlink():
        raise RedactError(f"{source.shown}: is a link, copy the file into the folder")
    try:
        text = source.path.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        raise RedactError(f"{source.shown}: is not valid UTF-8 text") from None
    except OSError as error:
        raise RedactError(f"{source.shown}: cannot be read ({type(error).__name__})") from None
    if "\0" in text:
        raise RedactError(f"{source.shown}: holds NUL characters, so it is not UTF-8 text")
    return text


def check(paths: list[str]) -> Iterator[tuple[str, bool]]:
    """(message, is it an error) for every line that would be masked and every file that cannot be read."""
    for source in collect(paths):
        if kinds := mask_text(source.name)[1]:
            yield f"{source.shown}: {', '.join(sorted(set(kinds)))} in the file name", False
        try:
            findings = mask(read(source))[1]
        except RedactError as error:
            yield str(error), True
            continue
        by_line: dict[int, set[str]] = {}
        for line, kind in findings:
            by_line.setdefault(line, set()).add(kind)
        for line, kinds_found in sorted(by_line.items()):
            yield f"{source.shown}:{line}: {', '.join(sorted(kinds_found))}", False


def redact(paths: list[str], out: Path) -> tuple[int, Counter, bool]:
    """Write the masked copies. Returns the number of files, what was masked, and whether anything was written."""
    target = out.resolve()
    for given in paths:
        source = Path(given).resolve()
        if target == source or source in target.parents or target in source.parents:
            raise RedactError("the target folder and the input must not lie inside each other")

    copies: dict[str, bytes] = {}
    counts: Counter = Counter()
    for source_file in collect(paths):
        if kinds := mask_text(source_file.name)[1]:
            raise RedactError(f"{source_file.shown}: {', '.join(sorted(set(kinds)))} in the file name, rename the file first")
        if source_file.name in copies:
            raise RedactError(f"{source_file.shown}: two input files have this name")
        masked, findings = mask(read(source_file))
        if mask(masked) != (masked, []):  # a mistake in the rules must not end in a commit
            raise RedactError(f"{source_file.shown}: the masked copy would not pass --check")
        copies[source_file.name] = masked.encode("utf-8")
        counts.update(kind for _, kind in findings)

    if target.exists():
        if not target.is_dir():
            raise RedactError("the target is not a folder")
        present = {p.relative_to(target).as_posix(): p.read_bytes() for p in target.rglob("*") if p.is_file()}
        if present == copies:
            return len(copies), counts, False
        if present:
            raise RedactError("the target folder is not empty and holds something else")
    for name, data in copies.items():
        path = target / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return len(copies), counts, True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("paths", nargs="+", metavar="path", help="evidence: files or folders")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--out", type=Path, help="folder for the masked copies; it must be new, empty or identical")
    mode.add_argument("--check", action="store_true", help="only name what would be masked")
    args = parser.parse_args(argv)
    try:
        if args.check:
            status = 0
            for message, is_error in check(args.paths):
                print(f"error: {message}" if is_error else message, file=sys.stderr if is_error else sys.stdout)
                status = 2 if is_error else max(status, 1)
            return status
        number, counts, written = redact(args.paths, args.out)
    except RedactError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    masked = ", ".join(f"{kind} {count}" for kind, count in sorted(counts.items())) or "nothing"
    print(f"{number} files {'written' if written else 'already there, unchanged'}. Masked: {masked}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
