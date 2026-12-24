"""The sender on a fake S3 client. No test here can reach AWS: boto3 is a fake or absent."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import sys
import time
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml

from ops.render_check import load_limits
from test_event_pattern import event, matches, pattern
from tools.send_batch import BatchError, SendError, check, main, send

ROOT = Path(__file__).resolve().parents[1]
CATALOGUE = yaml.safe_load((ROOT / "drills" / "data" / "catalogue.yaml").read_text(encoding="utf-8"))
RESULT_SCHEMA = json.loads((ROOT / "drills" / "data" / "result.schema.json").read_text(encoding="utf-8"))
LIMITS = load_limits()

BUCKET = "test-raw-111122223333-eu-north-1"
BODY = b'{"event_id":"a"}\n{"event_id":"b"}\n{"event_id":"c"}\n'
KEY = "incoming/source=synthetic_drills/dt=2026-12-23/batch=0123456789abcdef/events.ndjson"
CHECKSUM = base64.b64encode(hashlib.sha256(BODY).digest()).decode("ascii")
PUT = {"Bucket": BUCKET, "Key": KEY, "Body": BODY, "IfNoneMatch": "*", "ChecksumSHA256": CHECKSUM}
DRILL = {"class": "schema_drift", "variant": 3, "seed": 987654321}
MISSING = object()


def prepared(folder: Path, body: bytes = BODY, **changes) -> Path:
    """A folder as tools/make_batch.py writes it. ``changes`` replace fields of batch.json afterwards."""
    folder.mkdir(exist_ok=True)
    (folder / "events.ndjson").write_bytes(body)
    manifest = {"schema": 1, "source": "synthetic_drills", "dt": "2026-12-23", "batch_id": "0123456789abcdef", "key": KEY,
                "object_sha256": hashlib.sha256(body).hexdigest(), "row_count": len(body.splitlines()), "bytes": len(body), **changes}
    manifest = {name: value for name, value in manifest.items() if value is not MISSING}
    (folder / "batch.json").write_text(json.dumps(manifest), encoding="utf-8")
    return folder


def key_for(**parts) -> str:
    values = {"source": "synthetic_drills", "dt": "2026-12-23", "batch_id": "0123456789abcdef", **parts}
    return re.sub("<([a-z_]+)>", lambda m: values[m.group(1)], CATALOGUE["key_layout"])


def reasons(folder: Path, limits: dict = LIMITS) -> list[str]:
    with pytest.raises(BatchError) as caught:
        check(folder, limits)
    return caught.value.reasons


class FakeS3:
    def __init__(self, error: Exception | None = None, response: dict | None = None):
        self.puts: list[dict] = []
        self.error = error
        self.response = {"ETag": '"x"', "VersionId": "test-version"} if response is None else response

    def put_object(self, **arguments):
        self.puts.append(arguments)
        self.started = datetime.now(timezone.utc)
        time.sleep(0.02)
        if self.error:
            raise self.error
        return self.response


class FakeClientError(Exception):
    """Like botocore's ClientError: the facts are in ``response``."""

    def __init__(self, code: str, status: int, message: str):
        super().__init__(f"An error occurred ({code}) when calling the PutObject operation: {message}")
        self.response = {"Error": {"Code": code, "Message": message}, "ResponseMetadata": {"HTTPStatusCode": status}}


@pytest.fixture
def aws(monkeypatch):
    """A fake boto3 that records its sessions. AWS_PROFILE is set, as on a machine in daily use."""
    monkeypatch.setenv("AWS_PROFILE", "profile-from-the-environment")
    fake = types.SimpleNamespace(sessions=[], services=[], s3=FakeS3())

    class Session:
        def __init__(self, **arguments):
            fake.sessions.append(arguments)

        def client(self, *arguments):
            fake.services.append(arguments)
            return fake.s3

    module = types.ModuleType("boto3")
    module.Session = Session
    monkeypatch.setitem(sys.modules, "boto3", module)
    return fake


@pytest.fixture
def run(monkeypatch, capsys):
    def call(*arguments) -> tuple[int, str, str]:
        monkeypatch.setattr("sys.argv", ["send_batch.py", *map(str, arguments)])
        code = main()
        return code, *capsys.readouterr()
    return call


# --- the dry run ---------------------------------------------------------------------------------

def test_without_the_profile_nothing_is_sent_and_no_session_exists(tmp_path, aws, run):
    code, out, err = run(prepared(tmp_path / "b"), "--bucket", BUCKET)
    assert (code, err, aws.sessions, aws.s3.puts) == (0, "", [], [])
    assert out.startswith("dry run, nothing was sent")
    assert KEY in out and hashlib.sha256(BODY).hexdigest() in out
    assert "test-raw-<account>-eu-north-1" in out and "111122223333" not in out


def test_the_dry_run_does_not_need_boto3(tmp_path, monkeypatch, run):
    monkeypatch.setitem(sys.modules, "boto3", None)  # an import raises now
    assert run(prepared(tmp_path / "b"), "--bucket", BUCKET)[0] == 0


def test_the_dry_run_refuses_like_the_live_run(tmp_path, aws, run):
    code, out, err = run(prepared(tmp_path / "b", bytes=1, source="synthetic_volume"), "--bucket", BUCKET)
    assert (code, out) == (1, "")
    lines = err.splitlines()
    assert len(lines) == 3 and all(line.startswith("refused: ") for line in lines)


# --- the live run --------------------------------------------------------------------------------

def test_the_put_has_exactly_the_expected_arguments(tmp_path, aws, run):
    code, out, err = run(prepared(tmp_path / "b"), "--bucket", BUCKET, "--operator-profile", "test-operator")
    assert (code, err) == (0, "")
    assert aws.sessions == [{"profile_name": "test-operator", "region_name": "eu-north-1"}], "never AWS_PROFILE"
    assert aws.services == [("s3",)]
    assert aws.s3.puts == [PUT]
    assert out.startswith("sent:") and "test-version" in out and "111122223333" not in out


def test_the_drill_stays_on_this_machine(tmp_path, aws, run):
    """The folder name says the class as well, and it is not printed either."""
    folder = prepared(tmp_path / "schema_drift-3-987654321", drill=DRILL)
    code, out, err = run(folder, "--bucket", BUCKET, "--operator-profile", "test-operator")
    assert code == 0 and aws.s3.puts == [PUT], "the same put as without a drill"
    for secret in ("schema_drift", "987654321", "variant", "seed", "class"):
        assert secret not in out + err
    assert not hasattr(check(folder, LIMITS), "drill")
    assert "schema_drift" not in repr(check(folder, LIMITS))


def test_the_time_is_taken_before_the_put(tmp_path):
    client = FakeS3()
    before = datetime.now(timezone.utc)
    sent = send(client, BUCKET, check(prepared(tmp_path / "b"), LIMITS))
    assert re.fullmatch(RESULT_SCHEMA["$defs"]["time"]["pattern"], sent.t_sent)
    assert before - timedelta(milliseconds=1) <= datetime.fromisoformat(sent.t_sent) <= client.started
    assert sent.version_id == "test-version"


def test_the_checked_bytes_are_sent_not_the_file_as_it_is_now(tmp_path):
    folder = prepared(tmp_path / "b")
    batch = check(folder, LIMITS)
    (folder / "events.ndjson").write_bytes(b"changed\n")
    client = FakeS3()
    send(client, BUCKET, batch)
    assert client.puts == [PUT]


def test_an_existing_key_is_reported_and_not_tried_again(tmp_path, aws, run):
    aws.s3.error = FakeClientError("PreconditionFailed", 412, "At least one of the pre-conditions you specified did not hold")
    code, out, err = run(prepared(tmp_path / "b"), "--bucket", BUCKET, "--operator-profile", "test-operator")
    assert (code, out) == (1, "")
    assert err.startswith("not sent: the key exists already and was not overwritten") and len(err.splitlines()) == 1
    assert aws.s3.puts == [PUT], "one put, no other key"


def test_an_error_shows_no_account_and_no_arn(tmp_path, aws, run):
    aws.s3.error = FakeClientError("AccessDenied", 403, (
        "User: arn:aws:sts::111122223333:assumed-role/test-role/some.person is not authorized to perform: s3:PutObject on "
        f'resource: "arn:aws:s3:::{BUCKET}/{KEY}"\nin account 111122223333, bucket {BUCKET}'))
    code, out, err = run(prepared(tmp_path / "b"), "--bucket", BUCKET, "--operator-profile", "test-operator")
    assert (code, out) == (1, "") and len(err.splitlines()) == 1
    assert "AccessDenied" in err and "s3:PutObject" in err, "still useful"
    for secret in ("111122223333", "arn:", "some.person"):
        assert secret not in err


def test_the_original_error_is_not_shown_by_a_caller_either(tmp_path):
    """data_drill.py may let the exception through; its traceback must not hold the original text."""
    client = FakeS3(error=RuntimeError("account 111122223333"))
    with pytest.raises(SendError, match="RuntimeError: account <account>") as caught:
        send(client, BUCKET, check(prepared(tmp_path / "b"), LIMITS))
    assert caught.value.__suppress_context__ and caught.value.__cause__ is None


def test_a_live_run_without_boto3_fails_with_one_line(tmp_path, monkeypatch, run):
    monkeypatch.setitem(sys.modules, "boto3", None)
    code, out, err = run(prepared(tmp_path / "b"), "--bucket", BUCKET, "--operator-profile", "test-operator")
    assert (code, out) == (1, "") and "boto3" in err and len(err.splitlines()) == 1


def test_a_bucket_without_versions_is_pointed_out(tmp_path, aws, run):
    aws.s3.response = {"ETag": '"x"'}
    code, out, _ = run(prepared(tmp_path / "b"), "--bucket", BUCKET, "--operator-profile", "test-operator")
    assert code == 0 and "the raw bucket must be versioned" in out


# --- the command line ----------------------------------------------------------------------------

@pytest.mark.parametrize("arguments, message", [
    (["--operator-prof", "someone"], "unrecognized arguments: --operator-prof"),
    (["--operator-profil=someone"], "unrecognized arguments: --operator-profil"),
    (["--operator-profile", ""], "--operator-profile is empty"),
    (["--operator-profile", " "], "--operator-profile is empty"),
    (["--bucket", "arn:aws:s3:eu-north-1:111122223333:accesspoint/x"], "--bucket is not a bucket name"),
], ids=["a shortened flag", "a shortened flag with =", "an empty profile", "a blank profile", "an ARN as bucket"])
def test_a_wrong_command_line_stops_before_anything_else(tmp_path, aws, run, capsys, arguments, message):
    """A permission rule looks for the full flag, so an abbreviation must not work."""
    with pytest.raises(SystemExit) as stop:
        run(prepared(tmp_path / "b"), "--bucket", BUCKET, *arguments)
    err = capsys.readouterr().err
    assert stop.value.code == 2 and message in err and "111122223333" not in err
    assert aws.sessions == []


# --- what is refused -----------------------------------------------------------------------------

def test_a_batch_that_passes_starts_the_pipeline(tmp_path):
    """The key and the size against the filter of the EventBridge rule, for every accepted source."""
    for source in LIMITS["allowed_sources"]:
        batch = check(prepared(tmp_path / source, source=source, key=key_for(source=source)), LIMITS)
        assert matches(pattern(), event(key=batch.key, size=len(batch.body)))


@pytest.mark.parametrize("changes, reason", [
    ({"object_sha256": "0" * 64}, "object_sha256: batch.json says 0000"),
    ({"bytes": len(BODY) + 1}, "bytes: batch.json says"),
    ({"row_count": 2}, "row_count: batch.json says 2, events.ndjson has 3"),
    ({"key": "incoming/source=synthetic_drills/events.ndjson"}, "key: "),
    ({"key": KEY.replace("incoming/", "quarantine/")}, "key: "),
    ({"key": KEY + "\n"}, "key: "),
    ({"key": key_for(source="data_drill_results")}, "key: "),
    ({"key": key_for(dt="2026-12-22")}, "key: "),
    ({"key": key_for(batch_id="fedcba9876543210")}, "key: "),
    ({"source": "data_drill_results"}, "key: "),
    ({"dt": "2026-12-22"}, "key: "),
    ({"batch_id": "fedcba9876543210"}, "key: "),
    ({"source": "synthetic_volume", "key": key_for(source="synthetic_volume")}, 'source: "synthetic_volume" is not in allowed_sources'),
    ({"source": "Synthetic"}, 'source: "Synthetic" does not have the right form'),
    ({"dt": "2026-02-30", "key": key_for(dt="2026-02-30")}, 'dt: "2026-02-30" is not a day'),
    ({"dt": "20261223"}, 'dt: "20261223" does not have the right form'),
    ({"batch_id": "0123456789ABCDEF"}, "batch_id: "),
    ({"object_sha256": "abc"}, "object_sha256: "),
    ({"row_count": "3"}, 'row_count: "3" does not have the right form'),
    ({"row_count": MISSING}, "row_count: missing in batch.json"),
    ({"key": MISSING}, "key: missing in batch.json"),
    ({"schema": 2}, "schema: 2, this tool reads schema 1"),
    ({"schema": True}, "schema: true, this tool reads schema 1"),
    ({"schema": MISSING}, "schema: null, this tool reads schema 1"),
    ({"dril": DRILL}, '"dril": unknown field in batch.json'),
], ids=lambda value: ", ".join(value) if isinstance(value, dict) else "")
def test_a_batch_json_that_is_wrong_is_refused(tmp_path, changes, reason):
    found = reasons(prepared(tmp_path / "b", **changes))
    assert len(found) == 1 and found[0].startswith(reason), found


@pytest.mark.parametrize("body, expected", [
    (b"", ["events.ndjson: empty"]),
    (BODY.replace(b"\n", b"\r\n"), ["events.ndjson: has CR bytes"]),
    (BODY[:-1], ["events.ndjson: the last line does not end with LF"]),
    (BODY + b"\n", ["events.ndjson: has an empty line"]),
    (b"\n" + BODY, ["events.ndjson: has an empty line"]),
    (b"\xef\xbb\xbf" + BODY, ["events.ndjson: starts with a byte order mark"]),
], ids=["empty", "CRLF", "no final newline", "empty line at the end", "empty line at the start", "byte order mark"])
def test_an_object_in_the_wrong_form_is_refused(tmp_path, body, expected):
    found = reasons(prepared(tmp_path / "b", body=body))
    assert len(found) == len(expected) and all(map(str.startswith, found, expected)), found


def test_the_largest_object_passes_and_one_byte_more_does_not(tmp_path):
    folder = prepared(tmp_path / "b")
    assert check(folder, {**LIMITS, "max_object_bytes": len(BODY)}).body == BODY
    found = reasons(folder, {**LIMITS, "max_object_bytes": len(BODY) - 1})
    assert len(found) == 1 and "larger than max_object_bytes" in found[0]


@pytest.mark.parametrize("name", [*CATALOGUE["classes"], *CATALOGUE["foreign_classes"]])
def test_no_key_can_name_a_fault_class(tmp_path, name):
    """Also when somebody puts such a source into allowed_sources."""
    source = f"synthetic_{name}"
    folder = prepared(tmp_path / "b", source=source, key=key_for(source=source))
    assert reasons(folder, {**LIMITS, "allowed_sources": [source]}) == ["key: contains the name of a fault class"]


@pytest.mark.parametrize("name", ["events.ndjson", "batch.json"])
def test_a_missing_file_is_refused(tmp_path, name):
    folder = prepared(tmp_path / "b")
    (folder / name).unlink()
    assert reasons(folder) == [f"{name}: missing"]
    (folder / name).mkdir()
    assert reasons(folder) == [f"{name}: missing"], "a folder of that name is not the file"


def test_an_extra_file_is_refused(tmp_path):
    folder = prepared(tmp_path / "b")
    (folder / "events.ndjson.bak").write_bytes(BODY)
    assert reasons(folder) == ['"events.ndjson.bak": does not belong in the folder']


def test_a_folder_that_is_not_there_is_refused_without_its_path(tmp_path):
    assert reasons(tmp_path / "nothing") == ["the folder cannot be read (FileNotFoundError)"]


@pytest.mark.parametrize("text", [b"{", b"[]", b"\xff\xfe"], ids=["broken", "a list", "not UTF-8"])
def test_a_batch_json_that_is_no_object_is_refused(tmp_path, text):
    folder = prepared(tmp_path / "b")
    (folder / "batch.json").write_bytes(text)
    found = reasons(folder)
    assert len(found) == 1 and found[0].startswith("batch.json: ")


def test_every_reason_is_reported_at_once_on_its_own_line(tmp_path, aws, run):
    folder = prepared(tmp_path / "b", body=b"x\r\ny", source="a\nb", bytes=1)
    (folder / "notes.txt").write_text("x", encoding="utf-8")
    code, out, err = run(folder, "--bucket", BUCKET, "--operator-profile", "test-operator")
    assert (code, out) == (1, "") and aws.sessions == [], "refused before a session exists"
    assert [line.split(":")[1].strip() for line in err.splitlines()] == [
        '"notes.txt"', "source", "bytes", "events.ndjson", "events.ndjson"]
