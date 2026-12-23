"""The stored proposal: its bytes, its hash, and which records are refused. The bucket is a fake."""

from __future__ import annotations

import datetime as dt
import hashlib
import json

import pytest

from triage_agent.ask import trial_record
from triage_ops import proposal_store as store
from triage_ops.policy import decide
from triage_ops.proposal import SCHEMA_PATH
from triage_ops.tests.builders import BATCH, facts, make

NOW = dt.datetime(2026, 12, 23, 10, 0, 0, 123456, tzinfo=dt.UTC)
ID = f"20261223T100000Z-{BATCH}"
BUCKET = "rl-lake-111122223333-eu-north-1"
PROPERTIES = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))["properties"]


def record(final: dict | None = None, **changes) -> dict:
    """What `ask --out` writes: the real function masks it."""
    run = {"route": "agent", "raw": {}, "final": final or make(), "violations": [], "tool_calls": [], "model_calls": 1,
           "usage": {"input_tokens": 1, "output_tokens": 1}, "cost_usd": "0"}
    return {**trial_record(run), **changes}


class AwsError(Exception):
    def __init__(self, code: str):
        super().__init__(f"{code}: arn:aws:s3:::{BUCKET}")
        self.response = {"Error": {"Code": code}}


class Bucket:
    def __init__(self, error: Exception | None = None):
        self.objects, self.error = {}, error

    def put_object(self, *, Bucket, Key, Body, ContentType, IfNoneMatch):  # noqa: N803 - the names of boto3
        assert (Bucket, ContentType, IfNoneMatch) == (BUCKET, "application/json", "*")
        if self.error or Key in self.objects:
            raise self.error or AwsError("PreconditionFailed")
        self.objects[Key] = Body


@pytest.fixture
def run(monkeypatch, tmp_path):
    """run(record or bytes, *arguments, bucket=...) calls the command with a file of that content."""
    monkeypatch.setenv(store.BUCKET_ENV, BUCKET)

    def start(content, *arguments, bucket=None):
        def client(profile):
            assert bucket is not None and profile == "owner", "a call"
            return bucket

        monkeypatch.setattr(store, "_client", client)
        file = tmp_path / "record.json"
        file.write_bytes(content if isinstance(content, bytes) else json.dumps(content).encode())
        return store.main(["--record", str(file), *(arguments or ("--profile", "owner"))])

    return start


def test_the_bytes_are_those_of_the_interfaces():
    value = store.document(make(), [], NOW)
    data = store.to_bytes(value)
    assert value["proposal_id"] == ID and value["created_at"] == "2026-12-23T10:00:00Z"
    assert data.startswith(b'{"created_at":"2026-12-23T10:00:00Z","proposal":{"action":') and data.endswith(b"}\n") and data.count(b"\n") == 1
    assert store.parse(data) == value and store.problems(value, ID) == []
    assert store.sha256(data) == hashlib.sha256(data).hexdigest()
    assert store.key(ID) == f"ops/proposals/brief-15/{ID}.json"


def test_the_order_of_the_fields_does_not_change_the_hash_and_a_value_does():
    first = store.to_bytes(store.document(make(), [], NOW))
    assert store.to_bytes(store.document(dict(reversed(make().items())), [], NOW)) == first
    assert store.to_bytes(store.document(make(confidence=0.81), [], NOW)) != first


def test_the_time_of_an_id_is_utc_whatever_the_zone():
    assert store.document(make(), [], NOW.astimezone(dt.timezone(dt.timedelta(hours=2))))["proposal_id"] == ID


@pytest.mark.parametrize("bad", ["", "../x", f"{ID}\n", f"{ID}/..", ID.upper(), f"20261323T100000Z-{BATCH}", ID[:-1]])
def test_only_an_id_becomes_a_key(bad):
    with pytest.raises(ValueError):
        store.key(bad)


@pytest.mark.parametrize("data", [b'{"a":1,"a":2}', b'{"a":{"b":1,"b":1}}', b'{"a":NaN}', b"\xff", b"", b"{} {}", b"[" * 100_000])
def test_only_strict_json_is_parsed(data):
    with pytest.raises(ValueError, match="^not strict JSON$"):
        store.parse(data)


@pytest.mark.parametrize("change", [
    {"schema_version": 2}, {"schema_version": True}, {"proposal_id": f"20261223T100001Z-{BATCH}"}, {"created_at": "2026-12-23T10:00:01Z"},
    {"violations": None}, {"violations": ["a free text"]}, {"proposal": make(action="delete")}, {"proposal": None},
    {"proposal": make(batch_id="f" * 16)}, {"extra": 1},
], ids=str)
def test_a_document_of_another_form_has_a_problem(change):
    assert store.problems({**store.document(make(), [], NOW), **change}, ID)


def test_the_command_stores_once_and_prints_what_the_owner_enters(run, capsys):
    bucket = Bucket()
    assert run(record(make(action="escalate", diagnosis="poisoned_record")), bucket=bucket) == 0
    ((key, data),) = bucket.objects.items()
    printed = capsys.readouterr().out
    assert key == store.key(store.parse(data)["proposal_id"])
    assert f"proposal_id  {store.parse(data)['proposal_id']}\n" in printed and f"sha256       {hashlib.sha256(data).hexdigest()}\n" in printed
    assert "action       unpublish_batch" in printed and '"summary": "The median' in printed
    assert "111122223333" not in printed and "rl-lake" not in printed


def test_a_proposal_without_an_action_to_start_says_so(run, capsys):
    assert run(record(), bucket=Bucket()) == 0
    printed = capsys.readouterr().out
    assert "No action can be started" in printed and "Enter in the workflow" not in printed


def test_a_proposal_that_the_policy_replaced_is_not_stored(run, capsys):
    """The escalation as the policy really writes it, for a run that ended without a proposal."""
    decision = decide(None, facts(run_error="no_proposal"))
    assert run(record(decision.final, violations=list(decision.violations))) == 1
    assert capsys.readouterr() == ("", "refused: proposal_replaced_by_policy\n")


@pytest.mark.parametrize("error", [AwsError("PreconditionFailed"), AwsError("AccessDenied"), RuntimeError(BUCKET)], ids=lambda e: type(e).__name__)
def test_a_failed_write_prints_no_hash_and_no_name_of_the_bucket(run, capsys, error):
    assert run(record(), bucket=Bucket(error)) == 1
    said = capsys.readouterr()
    assert said.out == "" and said.err.startswith("not stored: ") and "111122223333" not in said.err and "rl-lake" not in said.err


def test_an_object_is_never_replaced(monkeypatch):
    bucket, value = Bucket(), store.document(make(), [], NOW)
    store.store(bucket, BUCKET, value)
    with pytest.raises(AwsError):
        store.store(bucket, BUCKET, value)


@pytest.mark.parametrize(("content", "code"), [
    (record(task_id="t001"), "not_a_live_record"),
    ({k: v for k, v in record().items() if k != "task_id"}, "not_a_trial_record"),
    ([], "not_a_trial_record"),
    (record(make(action="delete_batch")), "invalid_proposal"),
    (record(violations=["text from the model"]), "invalid_document"),
    (record(violations=None), "invalid_document"),
    (record() | {"final": make(summary="account 111122223333")}, "private_data"),
    (record() | {"final": make(culprit_table="jan@example.com")}, "private_data"),
    (record() | {"final": make(summary="assumed-role/rl-data-agent/jan")}, "private_data"),
    (record(make(evidence_ids=[f"ev:{n:070d}x" for n in range(1000)])), "too_large"),
    (b'{"task_id":"t001","task_id":null}', "record_not_read"),
    (b"no json", "record_not_read"),
], ids=lambda value: value if isinstance(value, str) else "")
def test_a_record_that_must_not_be_stored_is_refused_before_any_call(run, capsys, content, code):
    assert run(content) == 1
    said = capsys.readouterr()
    assert said.out == "" and said.err.startswith(f"refused: {code}")
    assert not any(text in said.err for text in ("111122223333", "jan", "delete_batch", "from the model"))


def test_a_dry_run_calls_nothing_and_gives_no_hash(run, capsys):
    assert run(record(), "--dry-run") == 0
    printed = capsys.readouterr().out
    assert "nothing was written" in printed and "sha256" not in printed


def test_a_live_run_needs_a_profile_and_a_bucket(run, monkeypatch):
    with pytest.raises(SystemExit, match="2"):
        run(record(), "--bucket", BUCKET)
    monkeypatch.delenv(store.BUCKET_ENV)
    with pytest.raises(SystemExit, match="2"):
        run(record(), "--profile", "owner")


# --- masking and the hash ----------------------------------------------------------------------------------


@pytest.mark.parametrize("change", [
    *({"action": word} for word in PROPERTIES["action"]["enum"]), *({"diagnosis": word} for word in PROPERTIES["diagnosis"]["enum"]),
    {"batch_id": "1" * 16}, {"batch_id": "111122223333abcd"}, {"batch_id": "abcd111122223333"}, {"batch_id": "a11112222333312b"},
    {"confidence": 0.111122223333}, {"confidence": 1e-12}, {"confidence": 1.11122223333e-05},
], ids=str)
def test_masking_never_changes_what_decides_about_an_action(change):
    assert record(make(**change))["final"] == make(**change)


def test_a_masked_text_is_stored_as_the_owner_reads_it(run, capsys):
    bucket = Bucket()
    assert run(record(make(action="escalate", summary="Seen in 111122223333 by jan@example.com, assumed-role/rl-data-agent/jan")), bucket=bucket) == 0
    summary = store.parse(*bucket.objects.values())["proposal"]["summary"]
    assert summary == "Seen in [REDACTED:account-id] by [REDACTED:email], assumed-role/rl-data-agent/<session>"
    assert summary in capsys.readouterr().out


@pytest.mark.parametrize("change", [
    {"summary": "x" * 587 + " 111122223333"},  # the marker is longer than the number
    {"evidence_ids": ["ev:111122223333", "ev:444455556666"]},  # two IDs become one
], ids=["longer", "equal"])
def test_a_proposal_that_masking_made_invalid_is_refused_and_not_cut(run, capsys, change):
    assert store.contract.problems(make(**change)) == []
    assert run(record(make(**change))) == 1
    assert capsys.readouterr().err.startswith("refused: invalid_proposal")
