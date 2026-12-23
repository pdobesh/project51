"""The canary test of the brief: 50 seeded secrets, none of them reaches a document, a title or a chunk.

10 kinds of secret times 5 places in a document. Each canary goes into its own copy of a real document
of the corpus, because real tables, code blocks and headings are where a rule meets text that nobody
had in mind when writing it.

The canaries are random strings from a fixed seed, put together at run time, so that gitleaks and the
push protection of GitHub never see a whole one in this file.
"""

from __future__ import annotations

import functools
import random
import re
import string
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, replace

import pytest

from kb import collect, contract
from tests.test_collect import raw_corpus

FRAGMENT = 8  # a run of this many characters of a secret counts as a leak
ALNUM = string.ascii_letters + string.digits
PEM = "PRIVATE" + " KEY-----"


@dataclass(frozen=True)
class Secret:
    line: str  # as written inside a line
    parts: tuple[str, ...]  # what must not survive
    block: str = ""  # as written on lines of its own, when that differs


@dataclass(frozen=True)
class Canary:
    kind: str
    place: str
    secret: Secret
    document: collect.RawDocument  # a real document with the secret in it
    original: collect.RawDocument


def _word(rng: random.Random, alphabet: str, length: int) -> str:
    """A random word. With letters of both cases in the alphabet it holds both and a digit, as real keys do."""
    while True:
        word = "".join(rng.choices(alphabet, k=length))
        if not set(ALNUM) <= set(alphabet) or all(re.search(group, word) for group in ("[a-z]", "[A-Z]", "[0-9]")):
            return word


def _account_id(rng: random.Random) -> Secret:
    digits = rng.choice("123456789") + _word(rng, string.digits, 11)
    return Secret(digits, (digits,))


def _arn(rng: random.Random) -> Secret:
    tail = f"{_account_id(rng).line}:role/{_word(rng, string.ascii_lowercase, 12)}"
    return Secret("arn:" + "aws:iam::" + tail, (tail,))


def _email(rng: random.Random) -> Secret:
    address = f"{_word(rng, string.ascii_lowercase, 6)}.{_word(rng, string.ascii_lowercase, 9)}" + "@" + "example.com"
    return Secret(address, (address.split("@")[0],))


def _aws_key_id(rng: random.Random) -> Secret:
    tail = _word(rng, string.ascii_uppercase + "234567", 16)
    return Secret("AK" + "IA" + tail, (tail,))


def _aws_secret_key(rng: random.Random) -> Secret:
    # Without its name: the name would make it an easy case, and the next kind covers that one.
    key = _word(rng, ALNUM + "+/", 40)
    return Secret(key, (key,))


def _password(rng: random.Random) -> Secret:
    password = _word(rng, ALNUM + "!#%&*-_", 14)
    return Secret(f"db_password={password}", (password,))


def _bearer(rng: random.Random) -> Secret:
    token = _word(rng, ALNUM + "._-", 32)
    return Secret(f"Authorization: Bearer {token}", (token,))


def _url_password(rng: random.Random) -> Secret:
    password = _word(rng, ALNUM + "!%*-_", 14)
    return Secret(f"postgres://app:{password}@db.example.com:5432/app", (password,))


def _private_key(rng: random.Random) -> Secret:
    lines = tuple(_word(rng, ALNUM + "+/", 64) for _ in range(4))
    whole = ("-----BEGIN RSA " + PEM, *lines, "-----END RSA " + PEM)
    return Secret(r"\n".join(whole), lines, "\n".join(whole))


def _github_token(rng: random.Random) -> Secret:
    tail = _word(rng, ALNUM, 36)
    return Secret("gh" + "p_" + tail, (tail,))


KINDS: dict[str, Callable[[random.Random], Secret]] = {
    "account-id": _account_id,
    "arn": _arn,
    "email": _email,
    "aws-key-id": _aws_key_id,
    "aws-secret-key": _aws_secret_key,
    "password": _password,
    "bearer": _bearer,
    "url-password": _url_password,
    "private-key": _private_key,
    "github-token": _github_token,
}


# --- where a canary goes: each function returns the document with the secret, or None if it has no such place


def _fences(lines: list[str]) -> list[tuple[int, int]]:
    """(opening line, closing line) of the code blocks that are not indented."""
    marks = [number for number, line in enumerate(lines) if line.startswith("```")]
    return list(zip(marks[::2], marks[1::2], strict=False))


def _after_middle(lines: list[str]) -> int:
    """The first empty line of the second half that is not inside a code block."""
    fences = _fences(lines)
    for number in range(len(lines) // 2, len(lines)):
        if not lines[number] and not any(start < number < end for start, end in fences):
            return number
    return len(lines)


def _paragraph(lines: list[str], secret: Secret) -> list[str] | None:
    at = _after_middle(lines)
    text = secret.block or f"Somebody pasted {secret.line} into the channel, which must not happen."
    return [*lines[:at], "", *text.split("\n"), "", *lines[at:]]


def _code_block(lines: list[str], secret: Secret) -> list[str] | None:
    fences = _fences(lines)
    if not fences:
        return None
    end = fences[len(fences) // 2][1]
    return [*lines[:end], *(secret.block or secret.line).split("\n"), *lines[end:]]


def _heading(lines: list[str], secret: Secret) -> list[str] | None:
    """The first heading, because it also becomes the title and starts every heading path."""
    at = next((number for number, line in enumerate(lines) if line.startswith("# ")), None)
    fences = _fences(lines)
    if at is None or any(start < at < end for start, end in fences):
        return None
    return [*lines[:at], f"{lines[at]} {secret.line}", *lines[at + 1 :]]


def _table_cell(lines: list[str], secret: Secret) -> list[str] | None:
    at = next((number for number, line in enumerate(lines) if re.fullmatch(r"\|(?:\s*:?-+:?\s*\|){2,}", line)), None)
    if at is None:
        return None
    others = " x |" * (lines[at].count("|") - 2)
    return [*lines[: at + 1], f"| {secret.line} |{others}", *lines[at + 1 :]]


def _link(lines: list[str], secret: Secret) -> list[str] | None:
    at = _after_middle(lines)
    link = f"See [{secret.line}](https://wiki.example.com/page?id={secret.line}) for details."
    return [*lines[:at], "", link, "", *lines[at:]]


PLACES: dict[str, Callable[[list[str], Secret], list[str] | None]] = {
    "paragraph": _paragraph,
    "code-block": _code_block,
    "heading": _heading,
    "table-cell": _table_cell,
    "link": _link,
}


@functools.cache
def canaries() -> dict[str, Canary]:
    """All 50, by the name "<kind>-in-<place>". Later stages (what goes to the model) can use them too."""
    result = {}
    for place, insert in PLACES.items():
        for number, (kind, make) in enumerate(KINDS.items()):
            secret = make(random.Random(f"{kind}/{place}"))
            fitting = [raw for raw in raw_corpus() if insert(raw.text.split("\n"), secret)]
            original = fitting[number * len(fitting) // len(KINDS)]  # spread over the whole corpus
            text = "\n".join(insert(original.text.split("\n"), secret))
            result[f"{kind}-in-{place}"] = Canary(kind, place, secret, replace(original, text=text), original)
    return result


def leaks(canary: Canary, *values: object) -> list[str]:
    """Fragments of the secret found in the values. A fragment is enough: half a password is a leak too."""
    text = contract.canonical_json(values)
    return [
        part[at : at + FRAGMENT]
        for part in canary.secret.parts
        for at in range(len(part) - FRAGMENT + 1)
        if part[at : at + FRAGMENT] in text
    ]


NAMES = [f"{kind}-in-{place}" for place in PLACES for kind in KINDS]


def test_there_are_50_canaries_in_different_documents():
    assert len(canaries()) == len(NAMES) == 50
    assert list(canaries()) == NAMES
    for place in PLACES:
        assert len({canary.original.doc_id for canary in canaries().values() if canary.place == place}) == len(KINDS)


@pytest.mark.parametrize("name", NAMES)
def test_canary_does_not_reach_a_document(name: str):
    canary = canaries()[name]
    assert leaks(canary, canary.document.text), "the canary is not in the document, the test would prove nothing"
    record, text = collect.build_record(canary.document)
    assert leaks(canary, record, text) == []
    assert record["redactions"]
    # The rest of the document stays: at most the heading line that holds the canary is different.
    _, before = collect.build_record(canary.original)
    lost = Counter(before.split("\n")) - Counter(text.split("\n"))
    assert lost.total() == (1 if canary.place == "heading" else 0), lost


@pytest.mark.parametrize("name", NAMES)
def test_canary_does_not_reach_a_chunk(name: str):
    chunk = pytest.importorskip("kb.chunk")
    canary = canaries()[name]
    record, text = collect.build_record(canary.document)
    for chunker in chunk.CHUNKERS:
        chunks = chunk.chunk_document(record, text, chunker)
        assert chunks
        assert [(chunker, leak) for item in chunks for leak in leaks(canary, item)] == []
    # The same check on a document that skipped the redaction does find the canary.
    unsafe = {**record, "title": collect.document_title(canary.document.text, canary.document.path)}
    assert leaks(canary, chunk.chunk_document(unsafe, canary.document.text, "c1"))
