"""The redaction rules one by one: what must disappear and what must stay readable.

Secrets are put together at run time, so that no scanner finds a whole one in this file.
"""

from __future__ import annotations

import hashlib
import re

import pytest

from kb import contract, rl_redact
from kb.redact import redact_document

# project50/rl_common/redact.py at 37c8ed5. A change there must be copied here on purpose.
RL_REDACT_SHA256 = "4338cb7852aaebf6e61a842871a1d50c3ef9905b44dda9e6c433f51287e47247"

ACCOUNT = "4071" + "8829" + "3315"
ARN = "arn:" + f"aws:iam::{ACCOUNT}:role/night-shift"
GITHUB = "gh" + "p_" + "Zk3vQ8sLw1Xy7RtB5nMc2HdF9gJa4PuE6oTi"
PASSWORD = "hunter" + "2Zebra"
MARK = r"\[REDACTED:[a-z0-9-]+\]"


def test_log_rules_are_an_unchanged_copy():
    content = (contract.ROOT / "kb" / "rl_redact.py").read_bytes().replace(b"\r\n", b"\n")
    assert hashlib.sha256(content).hexdigest() == RL_REDACT_SHA256


@pytest.mark.parametrize(
    ("kind", "text", "expected"),
    [
        ("account-id", f"account {ACCOUNT}.", "account [REDACTED:account-id]."),
        ("account-id", f"tfstate-{ACCOUNT}-eu-north-1", "tfstate-[REDACTED:account-id]-eu-north-1"),
        ("account-id", f"acct_{ACCOUNT}", "acct_[REDACTED:account-id]"),
        ("account-id", f"aws{ACCOUNT}", "aws[REDACTED:account-id]"),
        ("account-id", "ID 4071-8829-3315,", "ID [REDACTED:account-id],"),
        ("arn", f"role `{ARN}`.", "role `[REDACTED:arn]`."),
        ("arn", f"[role]({ARN}) and more", "[role]([REDACTED:arn]) and more"),
        ("arn", "arn:" + "aws:iam::<ACCOUNT_ID>:role/x, then", "[REDACTED:arn], then"),
        ("arn", "arn:" + "aws-cn:s3:::bucket/key.", "[REDACTED:arn]."),
        ("github-token", f"git clone with {GITHUB}.", "git clone with [REDACTED:github-token]."),
        ("github-token", "github" + "_pat_" + "11ABCDEFG0aBcDeFgHiJ_kLmNoPqRs", "[REDACTED:github-token]"),
        ("jwt", "eyJ" + "hbGciOiJub25l.eyJ" + "zdWIiOiJ4In0.c2lnbmF0dXJl", "[REDACTED:jwt]"),
        ("api-key", "sk-" + "ant-api03-abcdefghij0123456789", "[REDACTED:api-key]"),
        ("api-key", "xox" + "b-1234567890-abcdefghij", "[REDACTED:api-key]"),
        ("aws-unique-id", "ARO" + "A2J4KEXAMPLE7QRSTU" + ":session", "[REDACTED:aws-unique-id]:session"),
        ("credential", f"**Password**: {PASSWORD}", "**Password**: [REDACTED:credential]"),
        ("credential", f"`db_password`: `{PASSWORD}`", "`db_password`: `[REDACTED:credential]`"),
        ("credential", f"| password | {PASSWORD} |", "| password | [REDACTED:credential] |"),
        ("credential", f"| `API_KEY` | `{PASSWORD}` |", "| `API_KEY` | `[REDACTED:credential]` |"),
    ],
)
def test_removed(kind: str, text: str, expected: str):
    assert redact_document(text) == (expected, {kind: 1})


@pytest.mark.parametrize(
    "text",
    [
        "commit 37c8ed54bdf00daa29014959b408d231b9b365f8",
        "commit a123456789012bcd",  # 12 digits in a row inside a short SHA
        "image sha256:" + "0f1e2d3c" * 8,
        "node 00000000-0000-0000-0000-" + "4" * 12,
        "id 12345678-1234-5678-9012-abcdefabcdef",
        "2026-12-23T15:30:00Z, 20261223153000 and 1798039800000",
        "I1223 15:30:00.123456       1 main.go:42]",
        "port 8080, 1234-5678, 1 000 000 000 000",
        "tokens start with `ghp_` or `github_pat_`, ARNs with `arn:aws:`",
        "| Token | what it is for |\n| secret_name | the name only |",
        "The password is stored in SSM.",
        "<ACCOUNT_ID> and ${account_id}",
        "`[REDACTED:<kind>]`",
    ],
)
def test_kept(text: str):
    assert redact_document(text) == (text, {})


@pytest.mark.parametrize(
    "text",
    [
        f"https://{GITHUB}:x-oauth-basic@github.com/pdobesh/x.git",  # a marker completes another rule
        f"secret: `{ARN}` token={GITHUB} **Token:** {PASSWORD}",
        "arn:" + f"aws:secretsmanager:eu-north-1:{ACCOUNT}:secret:db-{PASSWORD}",
        "arn:" + f"aws:iam::{ACCOUNT}:user/jane.roe@example.com",
        f"[{ACCOUNT}](https://{ACCOUNT}.signin.aws.amazon.com/console?token={PASSWORD})",
    ],
)
def test_overlapping_rules_leave_nothing_and_settle(text: str):
    once, counts = redact_document(text)
    assert counts
    assert not re.search(rf"{ACCOUNT}|{PASSWORD}|{GITHUB[4:]}|jane|night-shift", once)
    assert redact_document(once) == (once, {})


def test_password_after_a_bold_name():
    """The log rules alone take the closing ** for the value and leave the password behind."""
    text = f"**Password:** {PASSWORD}"
    assert PASSWORD in rl_redact.redact_text(text)
    assert PASSWORD not in redact_document(text)[0]


def test_log_rules_still_apply():
    """The wrapper must not weaken the copied rules."""
    text = "Authorization: Bearer " + "abcdefgh12345678" + "\nmail jane.roe@example.com\n"
    expected, counts = rl_redact.redact(text)
    assert redact_document(text) == (expected, counts)


# Invented values, put together here so that no scanner takes the file itself for a leak.
_WORD = "hunter" + "fake"
_ID = "1111" + "2222" + "3333"
_GAPS = [
    "arn%3Aaws%3Asqs%3Aeu-north-1%3A" + _ID + "%3Aqueue",
    "account 1111 2222 3333 here",
    "ARN:AWS:sqs:eu-north-1:" + _ID + ":queue",
    "write to someone%40example.org today",
    "write to someone [at] example.org today",
    "tool --password " + _WORD,
    "PGPASSWORD " + _WORD,
    "**Password:** " + _WORD,
    "passphrase: " + _WORD + "42",
    "Authorization: Basic " + "ZmFrZTpmYWtl",
    "curl -u " + "admin:" + _WORD + " http://localhost/",
    "redis://:" + _WORD + "@cache.internal/0",
    "-----BEGIN PGP PRIVATE KEY " + "BLOCK-----\n" + _WORD + "\n-----END PGP PRIVATE KEY BLOCK-----",
    "KEY_" + "AKIA" + "ABCDEFGHIJKLMNOP",
    "token hf_" + "a1B2" * 9,
    "?X-Amz-Signature=" + "0a" * 32,
]
_SECRETS = [_WORD, _ID, "1111 2222 3333", "someone", "ZmFrZTpmYWtl", "ABCDEFGHIJKLMNOP", "a1B2a1B2", "0a0a0a0a"]


@pytest.mark.parametrize("text", _GAPS)
def test_forms_that_once_passed_are_removed_and_the_result_is_settled(text):
    cleaned, counts = redact_document(text)
    assert counts and not [secret for secret in _SECRETS if secret in cleaned], cleaned
    assert redact_document(cleaned) == (cleaned, {})


# A secret access key has 40 characters of base64. Few keys hold no digit, and the base64 rule wants one, so the
# command that stores a key has to be known by its form.
_KEY_WITH_DIGITS = "Invented0/" + "NotARealKey1+" + "OnlyForTheTest2xy"
_KEY_NO_DIGITS = "Invented/" + "NotARealKeyAtAll+" + "OnlyForTheTest"
_SET = "aws configure " + "set "


@pytest.mark.parametrize("key", [_KEY_WITH_DIGITS, _KEY_NO_DIGITS])
@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("aws_secret_access_key ", ""),
        ("aws_secret_access_key ", " --profile lab"),
        ('aws_secret_access_key "', '"'),
        ("profile.lab.aws_secret_access_key '", "'"),
        ("default.aws_session_token ", ""),
    ],
)
def test_a_key_stored_with_the_cli_is_removed(before, after, key):
    assert len(key) == 40
    cleaned, counts = redact_document(f"run `{_SET}{before}{key}{after}` once")
    assert sum(counts.values()) == 1
    assert key not in cleaned and cleaned.startswith(f"run `{_SET}{before}[REDACTED:")
    assert cleaned.endswith(f"]{after}` once")


@pytest.mark.parametrize(
    "text",
    [
        _SET + 'aws_secret_access_key "$SECRET_KEY"',
        _SET + "aws_secret_access_key <your key>",
        "The aws_secret_access_key belongs to one user.",
        _SET + "region eu-north-1",
    ],
)
def test_the_cli_form_without_a_value_stays(text):
    assert redact_document(text) == (text, {})


@pytest.mark.parametrize(
    "text",
    ["gh secret set --repo owner/name", "tool --token $TOKEN", "redis://cache.internal:6379/0", "2024 2025 2026 2027 2028"],
)
def test_the_new_rules_leave_ordinary_text(text):
    assert redact_document(text) == (text, {})
