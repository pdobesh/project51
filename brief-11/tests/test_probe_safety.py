"""What the probe may write into the public repository. No AWS, no network."""

from __future__ import annotations

import json

import pytest

from tools.probe_safety import Masker, UnsafeEvidence, error_facts, find_private, own_names, write_evidence

ACCOUNT = "111122223333"  # the example account of the AWS documentation
OTHER_ACCOUNT = "444455556666"  # the second example account of the AWS documentation
KEY_ID = "AKIAIOSFODNN7EXAMPLE"  # the example key ID of the AWS documentation
UUID = "0a1b2c3d-1111-2222-3333-444455556666"
BATCH_ID = "ab111122223333cd"  # 16 hex characters with twelve digits in a row


class FakeClientError(Exception):
    """Looks like botocore.exceptions.ClientError, which is not installed in CI."""

    def __init__(self, response):
        super().__init__("not used")
        self.response = response


@pytest.mark.parametrize(
    ("text", "masked"),
    [
        (f"bucket rl-data-raw-{ACCOUNT}-eu-north-1", "bucket rl-data-raw-<account>-eu-north-1"),
        (f"owner {OTHER_ACCOUNT}.", "owner <account>."),
        ("account 1111-2222-3333", "account <account>"),
        (
            f"User: arn:aws:sts::{ACCOUNT}:assumed-role/some-role/some.person is not authorized on "
            f"arn:aws:athena:eu-north-1:{ACCOUNT}:workgroup/primary, sorry",
            "User: <arn> is not authorized on <arn>, sorry",
        ),
        (f"cannot read s3://rl-data-raw-{ACCOUNT}-eu-north-1/incoming/x.ndjson.", "cannot read <s3 path>."),
        (f"key {KEY_ID} is not valid", "key <key id> is not valid"),
        ("ask someone.else@mail.example.com", "ask <e-mail>"),
        (f"Query {UUID} failed", "Query <id> failed"),
        (r"no file C:\Users\Some Person\.aws\ca.pem", r"no file C:/<home>\.aws\ca.pem"),
        ("no file /home/someone/ca.pem", "no file /<home>/ca.pem"),
        (
            "Access Denied (Request ID: 4442587FB7D0A2F9; S3 Extended Request ID: vlR7PnpV2Ce81l0PRw6j/aB+c=; Proxy: null)",
            "Access Denied (<request id>; S3 Extended <request id>; Proxy: null)",
        ),
    ],
)
def test_private_text_is_replaced(text, masked):
    assert Masker(ACCOUNT).text(text) == masked


def test_an_unknown_account_is_masked_by_its_form():
    assert Masker(None).text(f"in {ACCOUNT}") == "in <account>"


@pytest.mark.parametrize("text", [f"batch={BATCH_ID}", "2026-12-23T10:00:00Z", "1234567890123 bytes", "learn: a lot",
                                  "the request id is missing", "no request ID: none"])
def test_harmless_text_stays(text):
    assert Masker(OTHER_ACCOUNT).text(text) == text
    assert find_private(text, OTHER_ACCOUNT) == []


@pytest.mark.parametrize(
    ("text", "rules"),
    [
        (f"x{ACCOUNT}x", ["account", "12 digits"]),
        (f"batch={BATCH_ID}", ["account"]),
        (OTHER_ACCOUNT, ["12 digits"]),
        ("arn:aws:s3:::some-bucket", ["arn"]),
        (KEY_ID, ["access key"]),
        ("someone@example.com", ["e-mail"]),
        ("S3://some-bucket/key", ["s3 path"]),
        ("/home/someone", ["home folder"]),
        ("RequestId=4442587FB7D0A2F9", ["request id"]),
    ],
)
def test_the_scan_names_the_rules(text, rules):
    assert find_private(text, ACCOUNT) == rules


@pytest.mark.parametrize(
    "text",
    [
        f"Request ID: {UUID}", f'"HostId": "{ACCOUNT}"', f"request id: arn:aws:iam::{ACCOUNT}:role/x",
        "arn:", "Invalid arn: x", "s3://", f"{ACCOUNT}{OTHER_ACCOUNT}", f"{ACCOUNT}-{OTHER_ACCOUNT}",
        f"arn:aws:iam::{ACCOUNT}:role/x,arn:aws:iam::{OTHER_ACCOUNT}:role/y", "a@example.com@example.com",
        f"arn:aws:sts::{ACCOUNT}:assumed-role/r/someone@example.com", f"{UUID}{ACCOUNT}", f"{KEY_ID}{ACCOUNT}",
        rf"C:\\Users\\someone\\{ACCOUNT}", f"https://{ACCOUNT}.example.com/home/someone?mail=someone@example.com",
    ],
)
def test_masked_text_always_passes_the_scan(text):
    masked = Masker(ACCOUNT).text(text)
    assert find_private(masked, ACCOUNT) == []
    assert find_private(json.dumps({"message": masked}), ACCOUNT) == []
    assert Masker(ACCOUNT).text(masked) == masked


@pytest.mark.parametrize(
    "value",
    [
        ACCOUNT, int(ACCOUNT), {ACCOUNT: 1}, [f"rl-data-raw-{ACCOUNT}-eu-north-1"], OTHER_ACCOUNT, KEY_ID,
        "arn:aws:iam::aws:policy/ReadOnlyAccess", "someone@example.com", "s3://some-bucket/key", r"C:\Users\someone",
    ],
)
def test_evidence_with_private_text_is_refused(tmp_path, value):
    with pytest.raises(UnsafeEvidence) as refused:
        write_evidence(tmp_path, "probe", {"calls": [{"facts": {"x": value}}]}, ACCOUNT)
    for private in (ACCOUNT, OTHER_ACCOUNT, KEY_ID, "someone", "ReadOnlyAccess", "some-bucket"):
        assert private not in str(refused.value)
    assert list(tmp_path.iterdir()) == []


def test_evidence_is_readable_json_and_is_never_overwritten(tmp_path):
    folder = tmp_path / "docs" / "evidence"
    paths = [write_evidence(folder, "probe-2026-12-23", {"text": "žluť", "run": run}, ACCOUNT) for run in (1, 2, 3)]
    assert [p.name for p in paths] == ["probe-2026-12-23.json", "probe-2026-12-23-2.json", "probe-2026-12-23-3.json"]
    assert paths[0].read_bytes() == '{\n  "text": "žluť",\n  "run": 1\n}\n'.encode()
    assert json.loads(paths[2].read_text(encoding="utf-8"))["run"] == 3


def test_a_client_error_keeps_code_status_and_masked_message():
    error = FakeClientError({
        "Error": {"Code": "AccessDenied", "Message": f"User arn:aws:iam::{ACCOUNT}:user/someone may not"},
        "ResponseMetadata": {"RequestId": UUID, "HostId": "secret-host", "HTTPStatusCode": 403},
    })
    assert error_facts(error, Masker(ACCOUNT)) == {
        "code": "AccessDenied", "message": "User <arn> may not", "http_status": 403,
    }


def test_another_error_keeps_its_class_name():
    facts = error_facts(ConnectionError(f"no route to {ACCOUNT}.example.com"), Masker(None))
    assert facts == {"code": "ConnectionError", "message": "no route to <account>.example.com", "http_status": None}
    assert error_facts(FakeClientError({}), Masker(None))["code"] == "FakeClientError"


def test_only_names_of_this_project_are_kept():
    names = [
        "someone-elses-project", "rl_ops", "rl_operations", f"rl-data-raw-{ACCOUNT}-eu-north-1",
        "/rl/data/agent/enabled", "rl_pr_12", "rl_probe", "rl_data_tools", "my-rl-data-copy",
    ]
    assert own_names(iter(names), Masker(ACCOUNT)) == {
        "count": 9,
        "ours": [
            "/rl/data/agent/enabled", "rl-data-raw-<account>-eu-north-1", "rl_data_tools", "rl_ops", "rl_pr_12",
            "rl_probe",
        ],
    }
