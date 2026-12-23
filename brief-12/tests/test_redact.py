"""tools/redact.py: every mask, what must stay intact, and messages that never show a value.

The inputs that look like secrets are put together at run time, so that a secret scanner and the masking scan of
the lab find nothing in this file.
"""

from __future__ import annotations

import json
import random
import sys

import pytest

from tools import redact

ACCOUNT = "4321" + "8765" + "2109"
DASHED = "-".join((ACCOUNT[:4], ACCOUNT[4:8], ACCOUNT[8:]))
DOCUMENTATION = "1111" + "2222" + "3333"
KEY_ID = "AK" + "IA" + "QZ7RTM2LXW4HYB3N"
SESSION_KEY_ID = "AS" + "IA" + "QZ7RTM2LXW4HYB3N"
ROLE_ID = "AR" + "OA" + "QZ7RTM2LXW4HYB3N"
SECRET_KEY = "wJal" + "rXUtnFEMI/K7MDENG+bPxRfiCYzzz9KEYabc"
SESSION_TOKEN = "IQo" + "Jb3JpZ2luX2VjE" + "aB3dE5fG7hJ9" * 9
HEX64 = "9f" * 32
EMAIL = "jana.novak" + "@" + "example.com"
IPV4 = ".".join(("203", "0", "113", "7"))
IPV6 = ":".join(("2001", "db8", "", "8a2e", "7334"))
WINDOWS_HOME = "\\".join(("C:", "Users", "jnovak", "repo"))
UNIX_HOME = "/".join(("", "home", "jnovak", "repo"))
URL = f"https://b.s3.amazonaws.com/k?X-Amz-Credential={KEY_ID}%2F20261223%2Feu-north-1&X-Amz-Date=20261223T101112Z"

DIGITS = "123456" + "789012"
BATCH_ID = "ab" + DIGITS + "cd"  # 16 hex characters with twelve digits in a row
DIGEST = "e3b0" + DIGITS + "c" * 48
QUERY_ID = "0a1b2c3d-1111-4222-8333-" + DIGITS
EXECUTION = f"{QUERY_ID}_5d6c7b8a-0000-4111-9222-abcdef012345"


def masked(text: str) -> str:
    return redact.mask(text)[0]


def kinds(text: str) -> set[str]:
    return {kind for _, kind in redact.mask(text)[1]}


# --- the masks -----------------------------------------------------------------------------------

CASES = [
    # AWS account IDs
    (f"account {ACCOUNT}.", "account <account-id>.", "account-id"),
    (f"arn:aws:states:eu-north-1:{ACCOUNT}:execution:rl-data-ingest:{EXECUTION}",
     f"arn:aws:states:eu-north-1:<account-id>:execution:rl-data-ingest:{EXECUTION}", "account-id"),
    (f"s3://rl-data-raw-{ACCOUNT}-eu-north-1/incoming/", "s3://rl-data-raw-<account-id>-eu-north-1/incoming/", "account-id"),
    (f"tfstate{ACCOUNT} b_{ACCOUNT}_x", "tfstate<account-id> b_<account-id>_x", "account-id"),
    (f"arn%3Aaws%3As3%3A%3A{ACCOUNT}%3Ax", "arn%3Aaws%3As3%3A%3A<account-id>%3Ax", "account-id"),
    (f"console {DASHED}", "console <account-id>", "account-id"),
    (f"logs.1.{ACCOUNT}-eu", "logs.1.<account-id>-eu", "account-id"),
    # keys and tokens
    (f"key {KEY_ID} used", "key <aws-key-id> used", "aws-key-id"),
    (f"x_{SESSION_KEY_ID}", "x_<aws-key-id>", "aws-key-id"),
    (f"found {SECRET_KEY} here", "found <aws-secret> here", "aws-secret"),
    (f"aws_secret_access_key = {SECRET_KEY}", "aws_secret_access_key = <secret>", "secret"),
    (f"export X={SECRET_KEY}", "export X=<aws-secret>", "aws-secret"),
    (f"got {SESSION_TOKEN}", "got <token>", "token"),
    ("ghp_" + "a1" * 18, "<token>", "token"),
    ("github_pat_" + "B2" * 15, "<token>", "token"),
    ("xoxb-" + "1a" * 10, "<token>", "token"),
    ("eyJ" + "hbGciOiJIUzI1" + ".eyJ" + "zdWIiOiIxMjM0" + ".c2ln", "<token>", "token"),
    ("password=" + "hunter2", "password=<secret>", "secret"),
    ("password: '" + "two words' next", "password: '<secret>' next", "secret"),
    ("clientSecret=" + "xyz, sessionToken: q", "clientSecret=<secret>, sessionToken: <secret>", "secret"),
    ("Authorization: AWS4-HMAC-SHA256 " + f"Credential={KEY_ID}/20261223, Signature={HEX64}", "Authorization: <secret>", "secret"),
    ("-H 'Authorization: Basic " + "dXNlcjpwYXNz' -v", "-H 'Authorization: <secret>' -v", "secret"),
    ("sent bearer " + "abcdef.ghijkl.mnopqr", "sent bearer <secret>", "secret"),
    # a presigned URL
    (f"{URL}&X-Amz-Signature={HEX64}&x=1",
     "https://b.s3.amazonaws.com/k?X-Amz-Credential=<signature>&X-Amz-Date=20261223T101112Z&X-Amz-Signature=<signature>&x=1",
     "signature"),
    (f"X-Amz-Security-Token={SESSION_TOKEN}&a=b", "X-Amz-Security-Token=<signature>&a=b", "signature"),
    (f"u%3FX-Amz-Signature%3D{HEX64}%26x%3D1", "u%3FX-Amz-Signature%3D<signature>%26x%3D1", "signature"),
    ("k?AWSAccessKeyId=" + "abc&Signature=" + "d%2Be%3D&Expires=1", "k?AWSAccessKeyId=<signature>&Signature=<signature>&Expires=1", "signature"),
    # people
    (f"mail {EMAIL}, now", "mail <email>, now", "email"),
    (EMAIL.replace("@", "%40"), "<email>", "email"),
    (f"arn:aws:sts::{DOCUMENTATION}:assumed-role/rl-data-operator/jnovak is not authorized",
     f"arn:aws:sts::{DOCUMENTATION}:assumed-role/rl-data-operator/<principal> is not authorized", "principal"),
    (f"arn:aws:iam::{DOCUMENTATION}:user/team/jnovak.", f"arn:aws:iam::{DOCUMENTATION}:user/<principal>.", "principal"),
    (f"{ROLE_ID}:jnovak", "<aws-key-id>:<principal>", "principal"),
    (f"at {WINDOWS_HOME}", "at C:\\Users\\<user>\\repo", "user"),
    (f"at {WINDOWS_HOME.replace('jnovak', 'Jana Novak')}", "at C:\\Users\\<user>\\repo", "user"),
    (WINDOWS_HOME.replace("\\", "/"), "C:/Users/<user>/repo", "user"),
    (f"open('{UNIX_HOME}')", "open('/home/<user>/repo')", "user"),
    ("/mnt/c/Users/" + "jnovak", "/mnt/c/Users/<user>", "user"),
    ("file%2Fhome%2F" + "jnovak%2Fx", "file%2Fhome%2F<user>%2Fx", "user"),
    # addresses
    (f"from {IPV4}:443.", "from <ip>:443.", "ip"),
    (f"from {IPV4}.", "from <ip>.", "ip"),
    ("ec2-" + IPV4.replace(".", "-") + ".compute", "ec2-<ip>.compute", "ip"),
    (f"from {IPV6}: refused", "from <ip>: refused", "ip"),
    (f"[{IPV6}]:443", "[<ip>]:443", "ip"),
    # fields in text
    ("requester: s3.amazonaws.com", "requester: <requester>", "requester"),
    ("sourceIPAddress=AWS Internal", "sourceIPAddress=<source-ip> Internal", "source-ip"),
    ("-----BEGIN RSA PRIVATE" + " KEY-----\nMIIE\n-----END RSA PRIVATE" + " KEY-----\nnext", "<private-key>\n\n\nnext", "private-key"),
    ("-----BEGIN PRIVATE" + " KEY-----\nMIIE cut", "<private-key>\n", "private-key"),
]


@pytest.mark.parametrize(("text", "want", "kind"), CASES, ids=range(len(CASES)))
def test_each_mask(text, want, kind):
    assert masked(text) == want
    assert kind in kinds(text)


@pytest.mark.parametrize(("text", "want", "kind"), CASES, ids=range(len(CASES)))
def test_each_mask_inside_json_and_inside_json_in_a_string(text, want, kind):
    """Step Functions keeps the input and output of a state as JSON in a string."""
    plain = json.dumps({"cause": f"a\n{text}"})
    nested = json.dumps({"input": plain})
    for document, unwrap in ((plain, lambda d: d), (nested, lambda d: json.loads(d["input"]))):
        got = unwrap(json.loads(masked(document)))["cause"]
        assert got.rstrip("\n") == f"a\n{want}".rstrip("\n").replace("\n\n\n", "\n") or "PRIVATE" in text
        assert "MIIE" not in got
        assert kind in kinds(document)


@pytest.mark.parametrize("text", [
    f"rl-data-raw-{DOCUMENTATION}-eu-north-1",
    "-".join((DOCUMENTATION[:4], DOCUMENTATION[4:8], DOCUMENTATION[8:])),
    f"batch={BATCH_ID}/events.ndjson",
    f"ing-{BATCH_ID}",
    f"sha256:{DIGEST} {DIGEST.upper()}",
    f"etag {'a' * 20 + DIGITS}-2",
    f"commit {'b' * 28 + DIGITS}",
    QUERY_ID,
    f"execution {EXECUTION}",
    "1766484672123 1766484672 1766484672123456 ms",
    "2026-12-23T10:11:12.123Z 2026-12-23 10:11:12." + DIGITS + " 20261223T101112Z",
    "z = -0." + DIGITS + " and 3." + DIGITS + "E-5",
    "snapshot 8412345678901234567",
    "SYNTAX_ERROR: line 1:8: Column 'requester' cannot be resolved",
    "tokens_total: 812, cost_per_token=0.0003",
    "ev:dq:schema@" + BATCH_ID,
    "127.0.0.1 0.0.0.0 ::1 999.1.1.1 version 1.2.3 and 1.2.3.4.5",
    "::add-mask::x 10:11:12 a::b",
    "arn:aws:iam::aws:policy/ReadOnlyAccess",
    "arn:aws:secretsmanager:eu-north-1::secret",
    "/var/task/lambdas/validate/handler.py",
    "incoming/source=synthetic_drills/dt=2026-12-23/",
    "password: null, token: true",
])
def test_what_the_evidence_needs_is_kept(text):
    assert redact.mask(text) == (text, [])
    document = json.dumps({"x": text, "nested": json.dumps({"y": [text]})}, indent=2)
    assert redact.mask(document) == (document, [])


# --- real shapes ---------------------------------------------------------------------------------

def s3_event() -> dict:
    """The EventBridge event that starts rl-data-ingest."""
    return {
        "version": "0", "id": QUERY_ID, "detail-type": "Object Created", "source": "aws.s3", "account": ACCOUNT,
        "time": "2026-12-23T10:11:12Z", "resources": [f"arn:aws:s3:::rl-data-raw-{ACCOUNT}-eu-north-1"],
        "detail": {
            "bucket": {"name": f"rl-data-raw-{ACCOUNT}-eu-north-1"},
            "object": {"key": f"incoming/source=synthetic_drills/dt=2026-12-23/batch={BATCH_ID}/events.ndjson", "size": 1200,
                       "etag": "a" * 20 + DIGITS, "version-id": "3HL4kqtJvjVBH40Nrjfkd1b2c3d4e5f6", "sequencer": "00" + DIGITS + "AB"},
            "requester": ACCOUNT, "source-ip-address": IPV4, "reason": "PutObject",
        },
    }


def test_a_step_functions_history_with_the_s3_event():
    event = s3_event()
    history = {"events": [{"id": 1, "timestamp": 1766484672.123, "type": "ExecutionStarted",
                           "executionStartedEventDetails": {"input": json.dumps(event),
                                                            "roleArn": f"arn:aws:iam::{ACCOUNT}:role/rl/data/rl-data-sfn-ingest"}}]}
    got = json.loads(masked(json.dumps(history, indent=4)))
    details = got["events"][0]["executionStartedEventDetails"]
    assert details["roleArn"] == "arn:aws:iam::<account-id>:role/rl/data/rl-data-sfn-ingest"
    assert got["events"][0]["timestamp"] == 1766484672.123

    want = event | {"account": "<account-id>", "resources": ["arn:aws:s3:::rl-data-raw-<account-id>-eu-north-1"]}
    want["detail"] = event["detail"] | {"bucket": {"name": "rl-data-raw-<account-id>-eu-north-1"},
                                        "requester": "<requester>", "source-ip-address": "<source-ip>"}
    assert json.loads(details["input"]) == want


def test_a_cloudtrail_event():
    event = {
        "userIdentity": {"type": "AssumedRole", "principalId": f"{ROLE_ID}:jnovak", "accountId": ACCOUNT, "accessKeyId": SESSION_KEY_ID,
                         "arn": f"arn:aws:sts::{ACCOUNT}:assumed-role/rl-data-operator/jnovak",
                         "sessionContext": {"sessionIssuer": {"userName": "jnovak"}, "attributes": {"mfaAuthenticated": "true"}}},
        "eventTime": "2026-12-23T10:11:12Z", "sourceIPAddress": "athena.amazonaws.com", "eventID": QUERY_ID,
        "responseElements": {"credentials": {"accessKeyId": "x", "sessionToken": "y", "expiration": "Dec 23, 2026"}},
        "requestParameters": None,
    }
    got = json.loads(masked(json.dumps(event)))
    assert got["userIdentity"] == {
        "type": "AssumedRole", "principalId": "<principal>", "accountId": "<account-id>", "accessKeyId": "<secret>",
        "arn": "arn:aws:sts::<account-id>:assumed-role/rl-data-operator/<principal>",
        "sessionContext": {"sessionIssuer": {"userName": "<principal>"}, "attributes": {"mfaAuthenticated": "true"}}}
    assert got["sourceIPAddress"] == "<source-ip>"
    assert set(got["responseElements"]["credentials"].values()) == {"<secret>"}
    assert (got["eventTime"], got["eventID"], got["requestParameters"]) == (event["eventTime"], QUERY_ID, None)


def test_an_athena_answer_keeps_its_ids_and_its_layout():
    text = ('{\n  "QueryExecutionId": "%s",\n  "Location":"s3://rl-data-athena-%s-eu-north-1/r/%s.csv",\n'
            '  "Scanned" : 10485760, "Rate": 1.50, "Account": %s, "Empty": {}, "Name": "\\u017dofie"\n}\n')
    assert masked(text % (QUERY_ID, ACCOUNT, QUERY_ID, ACCOUNT)) == (
        text % (QUERY_ID, "<account-id>", QUERY_ID, '"<account-id>"'))


def test_a_secret_field_hides_everything_in_it_but_keeps_the_layout():
    text = '{"password": {"a": ["x", 1, null, true, ""]}, "b": "x", "tokens_total": 5, "token": 7}'
    assert masked(text) == '{"password": {"a": ["<secret>", "<secret>", null, true, ""]}, "b": "x", "tokens_total": 5, "token": "<secret>"}'


def test_json_that_was_cut_short_is_masked_too():
    whole = json.dumps({"input": json.dumps({"requester": "someone", "password": "hunt er2", "mail": EMAIL, "id": ACCOUNT})})
    cut = whole[:-3]
    with pytest.raises(json.JSONDecodeError):
        json.loads(cut)
    got = masked(cut)
    assert not [value for value in ("someone", "hunt", "er2", EMAIL, ACCOUNT) if value in got]
    escaped = '{"mail": "' + EMAIL.replace("@", "\\u0040") + " " + "".join(f"\\u{ord(c):04x}" for c in ACCOUNT)
    assert masked(escaped) == '{"mail": "<email> <account-id>'


def test_json_lines_and_text_lines_in_one_file():
    text = f'$ aws x\r\n{{"requester":"a"}}\r\n{ACCOUNT}\r\n{{"ok": 1}}'
    assert redact.mask(text) == ('$ aws x\n{"requester":"<requester>"}\n<account-id>\n{"ok": 1}', [(2, "requester"), (3, "account-id")])


def test_a_byte_order_mark_does_not_hide_json():
    assert masked('\ufeff{"requester": "a"}') == '\ufeff{"requester": "<requester>"}'


def test_masking_twice_changes_nothing():
    """Random mixtures: the masks must not feed each other."""
    draw = random.Random(12)
    parts = [text for text, _, _ in CASES if "\n" not in text] + [QUERY_ID, DIGEST, "x", "password", "token:", "requester ="]
    values = (ACCOUNT, DASHED, KEY_ID, SESSION_KEY_ID, ROLE_ID, SESSION_TOKEN, EMAIL)
    for _ in range(400):
        text = draw.choice((" ", ", ", "; ", "\n", " = ", ": ", "\t")).join(draw.sample(parts, 4))
        for document in (text, json.dumps({"a": text}), json.dumps({"a": json.dumps([text])}), json.dumps(text)[:-1]):
            once = masked(document)
            assert redact.mask(once) == (once, [])
            assert not [value for value in values if value in once]


def test_a_long_line_is_masked_in_reasonable_time():
    for filler in ("a", "a.", "0", "/", "\\", "a:", '"', "%40"):
        assert masked(filler * 50_000 + " " + EMAIL).endswith("<email>")


# --- the command line ----------------------------------------------------------------------------

def run(capsys, *argv) -> tuple[int, str, str]:
    status = redact.main([str(part) for part in argv])
    captured = capsys.readouterr()
    return status, captured.out, captured.err


@pytest.fixture
def evidence(tmp_path):
    folder = tmp_path / "raw"
    (folder / "sub").mkdir(parents=True)
    (folder / "history.json").write_bytes(json.dumps(s3_event(), indent=2).encode())
    (folder / "sub" / "note.txt").write_bytes(f"clean\r\nfrom {IPV4} {EMAIL}\r\n".encode())
    return folder


def test_the_copies_are_masked_complete_and_repeatable(evidence, tmp_path, capsys):
    before = {p: p.read_bytes() for p in evidence.rglob("*") if p.is_file()}
    out = tmp_path / "masked"
    status, printed, _ = run(capsys, evidence, "--out", out)
    assert status == 0
    assert printed.startswith("2 files written. Masked: account-id 3, email 1, ip 1, requester 1, source-ip 1")
    assert (out / "sub" / "note.txt").read_bytes() == b"clean\nfrom <ip> <email>\n"
    assert {p: p.read_bytes() for p in evidence.rglob("*") if p.is_file()} == before, "the input was changed"

    assert run(capsys, "--check", out)[0] == 0
    assert "2 files already there, unchanged" in run(capsys, evidence, "--out", out)[1]
    assert run(capsys, evidence, "--out", tmp_path / "again")[0] == 0
    assert (tmp_path / "again" / "history.json").read_bytes() == (out / "history.json").read_bytes()
    # Copies of copies are the same files.
    assert run(capsys, out, "--out", tmp_path / "twice")[0] == 0
    assert (tmp_path / "twice" / "history.json").read_bytes() == (out / "history.json").read_bytes()


def test_a_target_with_something_else_is_refused(evidence, tmp_path, capsys):
    out = tmp_path / "masked"
    assert run(capsys, evidence, "--out", out)[0] == 0
    (out / "extra.txt").write_text("x", encoding="utf-8")
    status, _, error = run(capsys, evidence, "--out", out)
    assert (status, "holds something else" in error) == (2, True)
    assert (out / "extra.txt").read_text(encoding="utf-8") == "x"


@pytest.mark.parametrize("target", [".", "sub", "new/deeper", ".."])
def test_a_target_in_or_around_the_input_is_refused(evidence, capsys, target):
    before = sorted(evidence.rglob("*"))
    status, _, error = run(capsys, evidence, "--out", evidence / target)
    assert (status, "must not lie inside each other" in error) == (2, True)
    assert sorted(evidence.rglob("*")) == before


def test_a_single_file_is_never_masked_in_place(evidence, capsys):
    before = (evidence / "history.json").read_bytes()
    assert run(capsys, evidence / "history.json", "--out", evidence)[0] == 2
    assert (evidence / "history.json").read_bytes() == before


def test_two_inputs_with_one_name_are_refused(evidence, tmp_path, capsys):
    status, _, error = run(capsys, evidence / "sub" / "note.txt", evidence / "sub", "--out", tmp_path / "masked")
    assert (status, "two input files have this name" in error) == (2, True)
    assert not (tmp_path / "masked").exists()


def test_check_names_file_line_and_kind(evidence, capsys):
    status, printed, _ = run(capsys, "--check", evidence)
    assert status == 1
    lines = printed.splitlines()
    assert "raw/sub/note.txt:2: email, ip" in lines
    text = (evidence / "history.json").read_text(encoding="utf-8").splitlines()
    expected = next(number for number, line in enumerate(text, 1) if '"requester"' in line)
    assert f"raw/history.json:{expected}: requester" in lines


def test_the_line_after_a_key_block_keeps_its_number(tmp_path, capsys):
    (tmp_path / "k.txt").write_text("a\n-----BEGIN PRIVATE" + f" KEY-----\nMIIE\n-----END PRIVATE" + f" KEY-----\n{ACCOUNT}\n", encoding="utf-8")
    assert run(capsys, "--check", tmp_path / "k.txt")[1].splitlines() == ["k.txt:2: private-key", "k.txt:5: account-id"]


@pytest.mark.parametrize("data", [b"caf\xe9 " + ACCOUNT.encode(), ("x " + ACCOUNT).encode("utf-16"), ("x " + ACCOUNT).encode("utf-16-le"),
                                  b"\x1f\x8b\x08\x00"], ids=["latin-1", "utf-16", "utf-16 without mark", "gzip"])
def test_a_file_that_is_not_utf8_text_is_an_error(evidence, tmp_path, capsys, data):
    (evidence / "bad.txt").write_bytes(data)
    status, printed, error = run(capsys, "--check", evidence)
    assert status == 2
    assert "raw/bad.txt: " in error and "UTF-8" in error
    assert "raw/sub/note.txt:2: email, ip" in printed, "the other files are still checked"
    status, _, error = run(capsys, evidence, "--out", tmp_path / "masked")
    assert (status, "raw/bad.txt: " in error) == (2, True)
    assert not (tmp_path / "masked").exists()


def test_an_empty_or_missing_input_is_an_error(tmp_path, capsys):
    (tmp_path / "empty").mkdir()
    for path in (tmp_path / "empty", tmp_path / "missing"):
        assert run(capsys, "--check", path)[0] == 2
        assert run(capsys, path, "--out", tmp_path / "out")[0] == 2


def test_a_value_in_a_file_name_is_found_and_not_shown(tmp_path, capsys):
    folder = tmp_path / "raw"
    folder.mkdir()
    (folder / f"trail-{ACCOUNT}.json").write_text("{}", encoding="utf-8")
    status, printed, _ = run(capsys, "--check", folder)
    assert (status, printed.strip()) == (1, "raw/trail-<account-id>.json: account-id in the file name")
    status, _, error = run(capsys, folder, "--out", tmp_path / "masked")
    assert (status, "rename the file" in error, ACCOUNT in error) == (2, True, False)


def test_no_message_prints_a_found_value(tmp_path, capsys):
    folder = tmp_path / "raw"
    folder.mkdir()
    values = {ACCOUNT, DASHED, KEY_ID, SESSION_KEY_ID, ROLE_ID, SECRET_KEY, SESSION_TOKEN, HEX64, EMAIL, IPV4, IPV6, "jnovak", "hunter2", "MIIE"}
    for number, (text, _, _) in enumerate(CASES):
        (folder / f"{number}.txt").write_text(text, encoding="utf-8")
        (folder / f"{number}.json").write_text(json.dumps({"a": text}), encoding="utf-8")
    printed = "".join(run(capsys, "--check", folder)[1:]) + "".join(run(capsys, folder, "--out", tmp_path / "masked")[1:])
    assert printed.count("\n") > len(CASES)
    assert not [value for value in values if value in printed]
    assert str(tmp_path) not in printed
    copies = "".join(p.read_text(encoding="utf-8") for p in (tmp_path / "masked").iterdir())
    assert not [value for value in values if value in copies]


def test_the_tool_needs_the_standard_library_only():
    source = (redact.Path(redact.__file__)).read_text(encoding="utf-8")
    imported = {line.split()[1].split(".")[0] for line in source.splitlines() if line.startswith(("import ", "from "))}
    assert imported <= set(sys.stdlib_module_names) | {"__future__"}
