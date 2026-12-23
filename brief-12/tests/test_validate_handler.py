"""The Lambda rl-data-fn-validate, called with the payloads the state machines really send.

Two kinds of test: single calls with a fake S3 client, and whole executions of the ingest machine in which
this handler answers instead of the stand-in of asl_run.py.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
from urllib.parse import unquote

import pytest

from asl_run import Aws, Execution, definition
from lambdas.validate import handler as module
from lambdas.validate.handler import InputError, ObjectReadError, handler, parse_key
from ops.diagnose_rules import LABELS
from ops.events import ndjson_line
from ops.render_check import CHECK_NAMES, load_limits
from ops.render_sql import KINDS, LOCK_SECONDS, SETS, render, render_set
from test_pipeline_sql import PAYLOADS, Lake
from test_validator import FAULTS, GOOD, KEY, NOTES, changed, contracts_dir  # noqa: F401  (a fixture)

BUCKET, VERSION = "rl-data-raw-111122223333-eu-north-1", "3sL4kqtJlcpXroDTDmJ+rmSpXd3dIbrHY"
SUFFIX = f"source={KEY['source']}/dt={KEY['dt']}/batch={KEY['batch_id']}/events.ndjson"
KEY_NAME = f"incoming/{SUFFIX}"
DATA = "".join(map(ndjson_line, GOOD)).encode()
NOW = 1_798_018_200
LANDED = "2026-12-23T10:00:00Z"
MACHINES = {name: definition(name) for name in ("statemachine.asl.json", "unpublish.asl.json")}


class FakeS3:
    """One version of one object. Every read is counted."""

    def __init__(self, data: bytes = DATA, error: Exception | None = None):
        self.data, self.error, self.calls = data, error, []

    def get_object(self, **address):
        self.calls.append(address)
        if self.error:
            raise self.error
        return {"Body": io.BytesIO(self.data)}


@pytest.fixture(autouse=True)
def s3(monkeypatch, contracts_dir) -> FakeS3:  # noqa: F811
    fake = FakeS3()
    monkeypatch.setattr(module, "_s3", lambda: fake)
    monkeypatch.setattr(module, "_now", lambda: NOW)
    monkeypatch.setattr(module, "CONTRACTS_DIR", contracts_dir)
    monkeypatch.setattr(module, "CHUNK_BYTES", 100)  # smaller than a line
    return fake


def register_event(data: bytes = DATA, **overrides) -> dict:
    return {"action": "register", "bucket": BUCKET, "key": KEY_NAME, "version_id": VERSION, "size": len(data),
            "event_time": LANDED, "execution_name": "run-1", **overrides}


def validate_event(**overrides) -> dict:
    return {"action": "validate", "batch": {**handler(register_event())["batch"], **overrides}}


# --- register -------------------------------------------------------------------------------------

def test_register_answers_the_raw_values_of_the_batch(s3):
    assert handler(register_event()) == {"batch": {
        **KEY, "bucket": BUCKET, "s3_key": KEY_NAME, "version_id": VERSION,
        "object_sha256": hashlib.sha256(DATA).hexdigest(), "bytes": len(DATA), "row_count": 12,
        "execution_name": "run-1", "landed_at": LANDED,
        "occurred_min": GOOD[0]["occurred_at"], "occurred_max": GOOD[-1]["occurred_at"],
        "quarantine_key": f"quarantine/{SUFFIX}",
        "copy_source": f"{BUCKET}/{KEY_NAME}?versionId=3sL4kqtJlcpXroDTDmJ%2BrmSpXd3dIbrHY",
        "now_epoch": str(NOW), "lock_expires_at": str(NOW + LOCK_SECONDS)}}
    assert s3.calls == [{"Bucket": BUCKET, "Key": KEY_NAME, "VersionId": VERSION}], "the exact version, once"
    assert all(re.fullmatch(r"[0-9]+", handler(register_event())["batch"][k]) for k in ("now_epoch", "lock_expires_at"))


def test_the_copy_source_keeps_a_plus_sign():
    source = handler(register_event())["batch"]["copy_source"]
    assert "+" not in source and unquote(source) == f"{BUCKET}/{KEY_NAME}?versionId={VERSION}"


def test_an_object_without_a_readable_time_is_registered(s3):
    s3.data = b"no json\n\n{}\n"
    batch = handler(register_event(s3.data))["batch"]
    assert (batch["row_count"], batch["occurred_min"], batch["occurred_max"]) == (3, None, None)
    sql = handler({"action": "render", "set": "intake", "batch": batch})["sql"]
    assert sql["checks"] == [] and sql["received"].startswith("INSERT")


def test_an_empty_object_is_registered_and_refused(s3):
    s3.data = b""
    batch = handler(register_event(b""))["batch"]
    assert (batch["row_count"], batch["bytes"]) == (0, 0)
    assert handler({"action": "validate", "batch": batch})["validation"]["ok"] is False


def test_an_object_above_the_limit_is_hashed_but_not_read_for_times(s3, monkeypatch):
    monkeypatch.setattr(module, "_limits", lambda: {**load_limits(), "max_object_bytes": len(DATA) - 1})
    batch = handler(register_event())["batch"]
    assert (batch["row_count"], batch["occurred_min"]) == (12, None) and batch["object_sha256"] == hashlib.sha256(DATA).hexdigest()
    s3.calls.clear()
    validation = handler({"action": "validate", "batch": batch})["validation"]
    assert [f["rule"] for f in validation["failures"]] == ["size_limit"] and s3.calls == []


BAD_KEYS = {
    "other prefix": f"quarantine/{SUFFIX}", "no prefix": SUFFIX, "other file": KEY_NAME.replace("events.ndjson", "s3cret.ndjson"),
    "one part more": f"{KEY_NAME}/x", "other order": f"incoming/dt={KEY['dt']}/source=synthetic_drills/batch={KEY['batch_id']}/events.ndjson",
    "empty source": KEY_NAME.replace("source=synthetic_drills", "source="), "source in capitals": KEY_NAME.replace("synthetic", "S3cret"),
    "impossible day": KEY_NAME.replace("12-23", "02-30"), "short batch": KEY_NAME.replace("a1b2c3d4", "s3cret"),
    "encoded": KEY_NAME.replace("=", "%3D"), "line end": f"{KEY_NAME}\n", "no text": None, "empty": "",
}


@pytest.mark.parametrize("name", BAD_KEYS)
def test_a_key_of_another_layout_is_refused_before_the_object_is_read(name, s3):
    with pytest.raises(InputError, match=r"^key[.:]"):
        handler(register_event(key=BAD_KEYS[name]))
    assert s3.calls == []


def test_the_layout_comes_from_the_limits():
    layout = load_limits()["landing_key_pattern"]
    assert parse_key(KEY_NAME, layout) == KEY
    assert parse_key(f"landing/v2/{SUFFIX}", layout.replace("incoming/", "landing/v2/")) == KEY


@pytest.mark.parametrize("field, bad", [("bucket", "S3cret_bucket"), ("bucket", None), ("version_id", ""), ("version_id", "s3cret id"), ("size", "12"),
                                        ("size", -1), ("size", True), ("event_time", "s3cret"), ("event_time", "2026-12-23T10:00:00+01:00"),
                                        ("execution_name", "s3cret name"), ("execution_name", None)])
def test_a_malformed_event_names_the_field(field, bad, s3):
    with pytest.raises(InputError, match=rf"^{field}: ") as caught:
        handler(register_event(**{field: bad}))
    assert "s3cret" not in str(caught.value).lower() and s3.calls == []


def test_a_short_read_is_an_error():
    with pytest.raises(ObjectReadError, match="^size: "):
        handler(register_event(size=len(DATA) + 1))


def test_an_error_of_the_sdk_keeps_only_its_code(s3):
    s3.error = RuntimeError(f"arn:aws:sts::111122223333:assumed-role/x is not authorized on {KEY_NAME}")
    with pytest.raises(ObjectReadError) as caught:
        handler(register_event())
    assert str(caught.value) == "object: not readable (RuntimeError)" and caught.value.__suppress_context__
    s3.error.response = {"Error": {"Code": "NoSuchVersion"}}
    with pytest.raises(ObjectReadError, match=r"^object: not readable \(NoSuchVersion\)$"):
        handler(register_event())


# --- validate -------------------------------------------------------------------------------------

def test_validate_reads_the_registered_version(s3):
    event = validate_event()
    s3.calls.clear()
    assert handler(event) == {"validation": {"ok": True, "failure_count": 0, "failures": []}}
    assert s3.calls == [{"Bucket": BUCKET, "Key": KEY_NAME, "VersionId": VERSION}]


def test_validate_judges_the_events(s3):
    s3.data = "".join(map(ndjson_line, FAULTS["payload field renamed"][0])).encode()
    batch = handler(register_event(s3.data))["batch"]
    validation = handler({"action": "validate", "batch": batch})["validation"]
    assert (validation["ok"], validation["failure_count"]) == (False, 16)


def test_other_bytes_than_the_registered_ones_are_an_error(s3):
    event = validate_event()
    s3.data = DATA[:-1]
    with pytest.raises(ObjectReadError, match="^batch.object_sha256: "):
        handler(event)


@pytest.mark.parametrize("field, bad", [("source", "data_drill_results"), ("dt", "2026-12-22"), ("batch_id", "0" * 16), ("s3_key", "s3cret"),
                                        ("bucket", "S3cret"), ("version_id", None), ("bytes", "7"), ("object_sha256", "s3cret")])
def test_a_batch_that_does_not_fit_together_is_refused(field, bad, s3):
    event = validate_event(**{field: bad})
    s3.calls.clear()
    with pytest.raises(InputError, match=rf"^batch\.{field}\b") as caught:
        handler(event)
    assert "s3cret" not in str(caught.value).lower() and s3.calls == []


def test_a_package_without_contracts_judges_nothing(monkeypatch, tmp_path):
    """An error, not a quarantine: the data was not judged."""
    event = validate_event()
    monkeypatch.setattr(module, "CONTRACTS_DIR", tmp_path)
    with pytest.raises(ValueError, match="envelope-v1.schema.json: missing"):
        handler(event)


# --- render ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("name", PAYLOADS)
def test_render_answers_the_statement_of_the_renderer(name):
    kind = name.split(":")[0]
    sql = handler({"action": "render", "kind": kind, **PAYLOADS[name]})["sql"]
    whole = render(kind, PAYLOADS[name])
    assert sql == "".join(line for line in whole.splitlines(keepends=True) if not line.lstrip().startswith("--"))


@pytest.mark.parametrize("name", SETS)
def test_render_answers_a_set(name):
    payload = PAYLOADS["merge"]
    sql = handler({"action": "render", "set": name, **payload})["sql"]
    whole = render_set(name, payload)
    assert set(sql) == set(whole)
    if name == "intake":
        assert [c["check"] for c in sql["checks"]] == list(CHECK_NAMES) and all(c["sql"].startswith("INSERT") for c in sql["checks"])


def test_no_statement_names_a_fault_class_before_the_diagnoser():
    """Every statement is in the execution history."""
    for payload in (*({"set": s, **PAYLOADS["merge"]} for s in SETS),
                    *({"kind": n.split(":")[0], **p} for n, p in PAYLOADS.items() if n != "status:quarantined")):
        text = json.dumps(handler({"action": "render", **payload}))
        assert not [label for label in LABELS if label != "unknown" and label in text], payload.get("set", payload.get("kind"))


def test_a_text_that_looks_like_a_comment_stays():
    sql = handler({"action": "render", "kind": "status", **PAYLOADS["status:error"], "error_reason": "x\n-- late\n'--"})["sql"]
    assert "'x -- late ''--' AS reason" in sql


@pytest.mark.parametrize("event, message", [
    ({"kind": "s3cret"}, "kind: unknown"), ({"set": "s3cret"}, "set: unknown"), ({"kind": ["merge"]}, "kind: unknown"),
    ({}, "event: exactly one of kind and set is expected"), ({"kind": "merge", "set": "publish"}, "event: exactly one of kind and set is expected"),
    ({"kind": "merge"}, "kind merge: payload has no batch"),
    ({"kind": "status", **PAYLOADS["status:published"], "publish": {"existing": "77", "after": "12"}}, "kind status: a value cannot be used"),
    ({"kind": "status", "status": "s3cret", "batch": {"x": 1}}, "kind status: status is not one of received, validated, audited, published, quarantined, duplicate_object, error"),
    ({"set": "publish", "batch": {**PAYLOADS["merge"]["batch"], "batch_id": "s3cret is not a valid x"}}, "set publish: value is not a valid batch_id"),
    ({"kind": "count_after", "batch": {**PAYLOADS["merge"]["batch"], "row_count": "s3cret"}}, "kind count_after: row_count is not a non-negative integer"),
    ({"kind": "status", "status": "received", "batch": {**PAYLOADS["merge"]["batch"], "s3_key": "s3cret\nkey"}}, "kind status: s3_key is not the key of this batch"),
])
def test_a_render_error_names_the_field_and_never_the_value(event, message):
    with pytest.raises(InputError) as caught:
        handler({"action": "render", **event})
    assert str(caught.value) == message and (caught.value.__context__ is None or caught.value.__suppress_context__)


@pytest.mark.parametrize("event", [None, [], "register", {}, {"action": None}, {"action": "s3cret"}, {"action": ["render"]}], ids=repr)
def test_an_unknown_action_is_refused(event):
    with pytest.raises(InputError) as caught:
        handler(event)
    assert "s3cret" not in str(caught.value)


def test_the_log_has_ids_and_numbers_only(s3, capsys):
    s3.data = "".join(map(ndjson_line, FAULTS["payload field renamed"][0])).encode()
    batch = handler(register_event(s3.data))["batch"]
    handler({"action": "validate", "batch": batch})
    handler({"action": "render", "set": "intake", "batch": batch})
    logged = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    ids = {"batch_id": KEY["batch_id"], "source": KEY["source"]}
    assert logged == [{"action": "register", **ids, "bytes": len(s3.data), "row_count": 12},
                      {"action": "validate", **ids, "ok": False, "failure_count": 16, "rules": ["event_schema"]},
                      {"action": "render", "set": "intake"}]


# --- the state machines ---------------------------------------------------------------------------

def lambda_states(graph: dict):
    for name, state in graph["States"].items():
        if state["Type"] == "Task" and state["Parameters"].get("FunctionName") == "validate":
            yield name, state
        for inner in (*state.get("Branches", []), *([state["ItemProcessor"]] if "ItemProcessor" in state else [])):
            yield from lambda_states(inner)


STATES = [(file, name, state) for file, asl in MACHINES.items() for name, state in lambda_states(asl)]


@pytest.mark.parametrize("file, name, state", STATES, ids=[f"{f.split('.')[0]}-{n}" for f, n, _ in STATES])
def test_the_answer_has_every_field_the_state_reads(file, name, state):
    """The constant fields of the payload come from the definition, the values from the test batch."""
    sent = {k: v for k, v in state["Parameters"]["Payload"].items() if not k.endswith(".$")}
    batch = handler(register_event())["batch"]
    if sent["action"] == "register":
        assert {k.removesuffix(".$") for k in state["Parameters"]["Payload"]} == set(register_event())
        answer = handler({**register_event(), **sent})
    elif sent["action"] == "validate":
        answer = handler({**sent, "batch": batch})
    else:
        sample = PAYLOADS["merge" if "set" in sent else sent["kind"] + (f":{sent['status']}" if "status" in sent else "")]
        assert {k.removesuffix(".$") for k in state["Parameters"]["Payload"]} <= {"action", "kind", "set", "status", *sample, "summary"}
        answer = handler({**sample, **sent, "batch": batch})
    for path in state["ResultSelector"].values():
        value = {"Payload": answer}
        for part in path.removeprefix("$.").split("."):
            value = value[part]
        assert value is not None
    used = {path.split(".")[2] for path in state["ResultSelector"].values()}
    assert set(answer) == used, "nothing the machine does not read"


def test_the_batch_has_every_field_the_machine_reads():
    text = json.dumps(MACHINES["statemachine.asl.json"])
    read = set(re.findall(r"\$\.register\.batch\.(\w+)", text))
    assert read == {"batch_id", "copy_source", "quarantine_key", "now_epoch", "lock_expires_at"}
    batch = handler(register_event())["batch"]
    assert all(isinstance(batch[field], str) for field in read), "DynamoDB and S3 take text"


class WithLambda(Aws):
    """The machines' AWS, with this handler in place of the stand-in."""

    def lambda_invoke(self, params: dict) -> dict:
        if params["FunctionName"] != "validate":
            return super().lambda_invoke(params)
        return {"Payload": json.loads(json.dumps(handler(json.loads(json.dumps(params["Payload"])))))}


def run(s3: FakeS3, lake: Lake, events: list[dict], batch_id: str = KEY["batch_id"], name: str = "run-1") -> Execution:
    s3.data = "".join(map(ndjson_line, events)).encode()
    lake.harness.load_batch(events, KEY["source"], KEY["dt"], batch_id)
    event = {"time": LANDED, "detail": {"bucket": {"name": BUCKET}, "object": {
        "key": KEY_NAME.replace(KEY["batch_id"], batch_id), "version-id": VERSION, "size": len(s3.data)}}}
    return Execution(MACHINES["statemachine.asl.json"], WithLambda(lake), event, name)


def test_a_good_object_is_published_end_to_end(s3):
    lake = Lake()
    done = run(s3, lake, GOOD)
    assert (done.status, done.end) == ("Succeed", "Published"), done.error
    row, = lake.rows("rl_ops.v_batch_status")
    assert (row["status"], row["row_count"], row["rows_inserted"], row["object_sha256"]) == ("published", 12, 12, hashlib.sha256(s3.data).hexdigest())
    assert run(s3, lake, GOOD, name="run-2").end == "AlreadyRegistered"
    assert run(s3, lake, GOOD, batch_id="c000000000000002", name="run-3").end == "DuplicateObject"


def test_a_renamed_field_ends_in_quarantine_end_to_end(s3):
    lake = Lake()
    done = run(s3, lake, FAULTS["payload field renamed"][0])
    assert (done.status, done.end) == ("Succeed", "Quarantined"), done.error
    row, = lake.rows("rl_ops.v_batch_status")
    assert (row["status"], row["stage"], row["label"], row["label_column"]) == ("quarantined", "validate", "schema_drift", "duration_seconds")
    kept, = lake.rows("rl_ops.ops_quarantine")
    assert json.loads(kept["failed_checks"])[0]["rule"] == "event_schema" and done.aws.copies == [f"quarantine/{SUFFIX}"]
    assert lake.con.execute("SELECT count(*) FROM rl_stg.stg_events").fetchone()[0] == 0


def test_blank_values_reach_the_check_that_counts_them_end_to_end(s3):
    """The contract forbids the null, and the brief wants the completeness check to stop it."""
    def blank(event):
        event["payload"]["note_text"] = None
    lake = Lake()
    done = run(s3, lake, changed(blank, NOTES))
    assert (done.status, done.end) == ("Succeed", "Quarantined"), done.error
    row, = lake.rows("rl_ops.v_batch_status")
    assert (row["stage"], row["label"], row["label_column"]) == ("audit", "null_explosion", "note_text")


def test_an_object_of_garbage_ends_in_quarantine_and_not_in_an_error(s3):
    """No row has a readable time, so no check can be rendered. The object must still be kept."""
    lake = Lake()
    s3.data = b"\x00\xff not an event\n\n"
    event = {"time": LANDED, "detail": {"bucket": {"name": BUCKET}, "object": {"key": KEY_NAME, "version-id": VERSION, "size": len(s3.data)}}}
    done = Execution(MACHINES["statemachine.asl.json"], WithLambda(lake), event)
    assert (done.status, done.end) == ("Succeed", "Quarantined"), done.error
    assert lake.rows("rl_ops.v_batch_status")[0]["label"] == "unknown"


def test_every_kind_the_machines_ask_for_exists():
    kinds = {s["Parameters"]["Payload"].get("kind") for *_, s in STATES} - {None}
    sets = {s["Parameters"]["Payload"].get("set") for *_, s in STATES} - {None}
    assert kinds <= set(KINDS) and sets == set(SETS)
