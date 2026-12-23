"""The checks between an approval and the start. Every refusal test proves that StartExecution was not called."""

from __future__ import annotations

import datetime as dt
import io
import json
import subprocess
import sys

import pytest

from triage_ops import proposal_store, start_action
from triage_ops.policy import decide
from triage_ops.tests.builders import BATCH, facts, make
from triage_ops.tests.test_proposal_store import BUCKET, NOW, AwsError

ARN = "arn:aws:states:eu-north-1:111122223333:stateMachine:rl-data-action"
ENV = {"LAKE_BUCKET": BUCKET, "STATE_MACHINE_ARN": ARN, "GITHUB_RUN_ID": "123456", "GITHUB_ACTOR": "owner-1"}
LATER = NOW + dt.timedelta(seconds=90)


class Aws:
    """The three clients in one, with the calls in their order."""

    def __init__(self, data: bytes, switch="true"):
        self.data, self.switch, self.calls, self.started = data, switch, [], {}
        self.start_error: Exception | None = None

    def client(self, name: str) -> Aws:
        assert name in ("s3", "ssm", "stepfunctions")
        return self

    def get_object(self, **arguments):
        self.calls.append("get_object")
        assert arguments == {"Bucket": BUCKET, "Key": f"ops/proposals/brief-15/{ID}.json"}
        if isinstance(self.data, Exception):
            raise self.data
        return {"Body": io.BytesIO(self.data), "ContentLength": 1}

    def get_parameters(self, Names):  # noqa: N803 - the name of boto3
        self.calls.append("get_parameters")
        assert Names == ["/rl/data/agent/enabled"]
        if isinstance(self.switch, Exception):
            raise self.switch
        return {"Parameters": [] if self.switch is None else [{"Name": Names[0], "Value": self.switch}]}

    def start_execution(self, *, stateMachineArn, name, input):  # noqa: N803, A002 - the names of boto3
        self.calls.append("start_execution")
        assert stateMachineArn == ARN
        if self.start_error:
            raise self.start_error
        if name in self.started:
            raise AwsError("ExecutionAlreadyExists")
        self.started[name] = json.loads(input)


def stored(violations=(), **changes) -> bytes:
    final = make(**{"action": "escalate", "diagnosis": "poisoned_record", **changes})
    return proposal_store.to_bytes(proposal_store.document(final, list(violations), NOW))


DATA = stored()
ID = proposal_store.parse(DATA)["proposal_id"]


@pytest.fixture
def job(monkeypatch, capsys):
    """job(aws, ...) runs the command like the workflow and returns (exit code, stdout, stderr)."""

    def run(aws: Aws, *, proposal_id=ID, sha256=None, action="unpublish_batch", env=ENV, argv=None):
        for name in ENV:
            monkeypatch.delenv(name, raising=False)
        for name, value in env.items():
            monkeypatch.setenv(name, value)
        monkeypatch.setattr(start_action, "_client", aws.client)
        digest = sha256 or (proposal_store.sha256(aws.data) if isinstance(aws.data, bytes) else "0" * 64)
        code = start_action.main(argv if argv is not None else ["--proposal-id", proposal_id, "--sha256", digest, "--action", action])
        return code, *capsys.readouterr()

    return run


def refused(result, code: str) -> bool:
    """One line with the code and nothing else, so nothing private can be in it."""
    return result == (1, "", f"refused: {code}\n")


def test_an_approved_proposal_starts_its_action(job, monkeypatch):
    aws = Aws(DATA)
    name = f"{ID}-unpublish_batch"
    assert job(aws) == (0, f"started {name}\n", "")
    assert aws.calls == ["get_object", "get_parameters", "start_execution"]
    payload = aws.started[name]
    requested_at = payload.pop("requested_at")
    assert dt.datetime.fromisoformat(requested_at).tzinfo is not None
    assert payload == {"proposal_id": ID, "proposal_sha256": proposal_store.sha256(DATA), "batch_id": BATCH, "action": "unpublish_batch",
                       "proposed_at": "2026-12-23T10:00:00Z", "approved_run": "123456", "requested_by": "owner-1"}


def test_every_field_of_the_input_is_a_text():
    aws = Aws(DATA)
    start_action.start(ID, proposal_store.sha256(DATA), "unpublish_batch", env=ENV, client=aws.client, now=lambda: LATER)
    (payload,) = aws.started.values()
    assert payload["requested_at"] == "2026-12-23T10:01:30Z" and all(isinstance(value, str) for value in payload.values())


def test_a_changed_proposal_with_the_old_hash_is_refused(job):
    """The first negative test of the brief."""
    aws = Aws(stored(summary="Unpublish it, all is well."))
    assert refused(job(aws, sha256=proposal_store.sha256(DATA)), "hash_mismatch")
    assert aws.calls == ["get_object"] and aws.started == {}


@pytest.mark.parametrize("switch", ["false", "True", "true ", "", None, AwsError("AccessDenied")], ids=repr)
def test_a_start_with_the_switch_off_is_refused(job, switch):
    """The second negative test of the brief. Only exactly "true" is on."""
    aws = Aws(DATA, switch=switch)
    assert refused(job(aws), "switch_off")
    assert aws.calls == ["get_object", "get_parameters"] and aws.started == {}


def test_one_changed_byte_is_enough(job):
    aws = Aws(DATA + b"\n")  # the same JSON value
    assert refused(job(aws, sha256=proposal_store.sha256(DATA)), "hash_mismatch")


def test_a_second_start_is_reported_as_such(job):
    aws = Aws(DATA)
    assert job(aws)[0] == 0
    assert refused(job(aws), "already_started")
    assert len(aws.started) == 1


def test_a_start_without_an_answer_is_not_called_a_start(job):
    for error in (AwsError("AccessDeniedException"), ConnectionError(ARN)):
        aws = Aws(DATA)
        aws.start_error = error
        assert refused(job(aws), "start_not_confirmed")


@pytest.mark.parametrize("data", [
    DATA.replace(b'{"created_at"', b'{"violations":[],"created_at"'),  # a repeated key
    DATA.replace(b'"action":"escalate"', b'"action":"backfill_marts","action":"escalate"'),
    DATA.replace(b'"action":"escalate"', b'"action":"delete_batch"'),
    DATA.replace(b'"confidence":0.8', b'"confidence":NaN'),
    DATA.replace(b"T10:00:00Z-", b"T10:00:01Z-").replace(b"100000Z", b"100001Z"),  # stored under another ID
    stored(batch_id="f" * 16),
    b"", b"[]", b"\xff\xfe",
], ids=range(9))
def test_an_approved_hash_does_not_excuse_a_wrong_form(job, data):
    """The hash fits here: the owner approved bytes that are no valid proposal."""
    aws = Aws(data)
    assert refused(job(aws), "invalid_proposal")
    assert aws.calls == ["get_object"]


def test_a_proposal_that_the_policy_replaced_starts_nothing(job):
    """Also when such an object is in the bucket and its hash was approved."""
    replaced = decide(None, facts(run_error="no_proposal"))
    for data in (stored(["run_error:no_proposal"]), stored(replaced.violations, **replaced.final)):
        aws = Aws(data)
        assert refused(job(aws), "proposal_replaced_by_policy")
        assert aws.calls == ["get_object"] and aws.started == {}


@pytest.mark.parametrize(("proposed", "diagnosis", "action"), [
    ("escalate", "upstream_outage", "unpublish_batch"),  # the batch of an outage is the last good one
    ("escalate", "poisoned_record", "rebuild_marts"), ("backfill_marts", "late_data", "unpublish_batch"),
    ("keep_quarantined", "poisoned_record", "unpublish_batch"), ("release_batch", "nothing_wrong", "rebuild_marts")])
def test_the_table_decides_before_the_switch_is_read(job, proposed, diagnosis, action):
    aws = Aws(stored(action=proposed, diagnosis=diagnosis))
    assert refused(job(aws, action=action), "action_not_allowed_for_proposal")
    assert aws.calls == ["get_object"] and aws.started == {}


def test_late_data_starts_the_rebuild(job):
    aws = Aws(stored(action="backfill_marts", diagnosis="late_data"))
    assert job(aws, action="rebuild_marts") == (0, f"started {ID}-rebuild_marts\n", "")


def test_a_large_object_is_not_read_to_its_end(job):
    class Endless(io.RawIOBase):
        def read(self, size=-1):
            assert 0 < size <= proposal_store.MAX_BYTES + 1
            return b" " * size

    aws = Aws(DATA)
    aws.get_object = lambda **_: {"Body": Endless(), "ContentLength": 1}
    assert refused(job(aws), "proposal_too_large") and aws.calls == []


@pytest.mark.parametrize("error", [AwsError("NoSuchKey"), AwsError("AccessDenied"), ConnectionError(BUCKET)], ids=repr)
def test_a_proposal_that_cannot_be_read_is_refused(job, error):
    aws = Aws(error)
    assert refused(job(aws), "proposal_not_read") and aws.calls == ["get_object"]


@pytest.mark.parametrize(("change", "code"), [
    ({"proposal_id": f"../{ID}"}, "invalid_arguments"), ({"proposal_id": f"{ID}\n"}, "invalid_arguments"),
    ({"proposal_id": ID.replace("20261223", "20261399")}, "invalid_arguments"),
    ({"sha256": "0" * 63}, "invalid_arguments"), ({"sha256": proposal_store.sha256(DATA).upper()}, "invalid_arguments"),
    ({"action": "release_batch"}, "unknown_action"), ({"action": "escalate"}, "unknown_action"),
    ({"argv": []}, "invalid_arguments"), ({"argv": ["--proposal-id", ID, "--sha256", "--action", "111122223333"]}, "invalid_arguments"),
    ({"env": {**ENV, "STATE_MACHINE_ARN": ARN.replace("rl-data-action", "rl-data-ingest")}}, "invalid_environment"),
    ({"env": {**ENV, "GITHUB_ACTOR": "a b"}}, "invalid_environment"),
    *(({"env": {name: value for name, value in ENV.items() if name != missing}}, "invalid_environment") for missing in ENV),
], ids=str)
def test_wrong_arguments_stop_before_the_first_call(job, change, code):
    aws = Aws(DATA)
    assert refused(job(aws, **change), code) and aws.calls == []


def test_an_unexpected_error_prints_no_traceback(job, monkeypatch):
    def broken(*_):
        raise RuntimeError(ARN)

    monkeypatch.setattr(start_action.actions, "refusal", broken)
    aws = Aws(DATA)
    assert refused(job(aws), "internal_error") and aws.started == {}


def test_the_job_needs_only_jsonschema_and_the_sdk():
    """The job holds an AWS role, so it installs as little as possible."""
    code = "import sys, triage_ops.start_action; print({'yaml', 'boto3', 'triage_agent', 'triage_tools'} & set(sys.modules))"
    done = subprocess.run([sys.executable, "-c", code], cwd=proposal_store.contract.SCHEMA_PATH.parents[1], capture_output=True, text=True, timeout=120)
    assert (done.returncode, done.stdout.strip(), done.stderr) == (0, "set()", "")
