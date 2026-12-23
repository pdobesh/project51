"""tools/load_raw.py: what it refuses, and that it never overwrites. Fakes only: no AWS, no network."""

from __future__ import annotations

import json
import shutil
from datetime import date

import pytest

from collectors.common import batch_id, canonical_json, content_sha256, load_sources
from tests.fake_lake import ACCOUNT, FakeLake, assert_calls_exist, bucket_name
from tools import load_raw

TODAY = date(2026, 12, 23)
COMMIT, OLD_COMMIT = "a" * 40, "b" * 40
# not_applied is in the file but not yet in the table; volume and seeded are written by something else.
SOURCES = "sources:" + "".join(
    f"\n  {name}: {{commit: {commit}, revision: {revision}, collector: {collector}}}"
    for name, commit, revision, collector in (
        ("drills_b03", COMMIT, 1, "drills"), ("drills_b04", COMMIT, 1, "drills"),
        ("not_applied", COMMIT, 1, "drills"), ("revised", COMMIT, 2, "drills"),
        ("volume", COMMIT, 1, "null"), ("seeded", "null", 1, "null")))


def batch_of(source="drills_b03", day="2026-12-16", commit=COMMIT) -> str:
    return batch_id(source, day, commit, 1)


def event(source="drills_b03", day="2026-12-16", **changes) -> dict:
    """A good event. A change to None removes the field."""
    found = {"source": source, "occurred_at": f"{day}T10:00:00.000Z", "batch_id": batch_of(source, day),
             "source_commit": COMMIT, "synthetic": False, "payload": {"n": 1}} | changes
    found = {name: value for name, value in found.items() if value is not None}
    return {"content_sha256": content_sha256(found)} | found


def lines(*events) -> bytes:
    return b"".join(canonical_json(e).encode("ascii") + b"\n" for e in events)


class Case:
    def __init__(self, folder):
        self.raw, self.sources = folder / "raw", folder / "sources.yaml"
        self.raw.mkdir()
        self.sources.write_text(SOURCES, encoding="utf-8")
        self.fake = FakeLake(sources="drills_b03,drills_b04,revised,seeded,volume")
        self.said, self.asked = [], []

    def add(self, *events, source="drills_b03", day="2026-12-16", batch=None, name="events.ndjson", body=None):
        path = self.raw / f"source={source}" / f"dt={day}" / f"batch={batch or batch_of(source, day)}" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(lines(*(events or [event(source, day)])) if body is None else body)
        return path

    def run(self, answer="yes", mode=("--profile", "owner")) -> int:
        def ask(question):
            self.asked.append(question)
            return answer() if callable(answer) else answer

        self.said.clear()
        return load_raw.main([*mode, "--folder", str(self.raw), "--sources", str(self.sources)],
                             client_for=self.fake.client_for, ask=ask, say=self.said.append, today=TODAY)

    @property
    def text(self) -> str:
        return "\n".join(self.said)


@pytest.fixture
def case(tmp_path):
    return Case(tmp_path)


def key(source="drills_b03", day="2026-12-16") -> str:
    return f"incoming/source={source}/dt={day}/batch={batch_of(source, day)}/events.ndjson"


def test_uploads_once_and_a_second_run_finds_the_same_bytes(case):
    path = case.add()
    case.add(source="drills_b04")
    assert case.run() == 0
    assert sorted(case.fake.keys("raw")) == [key(), key("drills_b04")]
    assert case.fake.buckets[bucket_name("raw")]["versions"][0]["Body"] == path.read_bytes()
    puts = [call[2] for call in case.fake.calls if call[1] == "PutObject"]
    assert all(put["IfNoneMatch"] == "*" and put["ExpectedBucketOwner"] == ACCOUNT for put in puts)
    assert_calls_exist(case.fake.calls)

    assert case.run() == 0
    assert "existing: 2" in case.text and "Nothing to upload" in case.text
    assert case.fake.operations().count("PutObject") == 2 and len(case.asked) == 1


def test_another_content_under_the_same_key_stops_everything(case):
    case.add()
    case.fake.add_version(bucket_name("raw"), key(), b"other")
    case.add(source="drills_b04")
    assert case.run() == 1
    assert "different: 1" in case.text and "revision" in case.text
    assert "PutObject" not in case.fake.operations() and not case.asked


@pytest.mark.parametrize("same", [True, False])
def test_an_object_without_a_checksum_is_read(case, same):
    body = case.add().read_bytes()
    case.fake.add_version(bucket_name("raw"), key(), body if same else body.replace(b"1", b"2"))
    assert case.run() == (0 if same else 1)
    assert "GetObject" in case.fake.operations()
    assert_calls_exist(case.fake.calls)


@pytest.mark.parametrize("same", [True, False])
def test_a_key_that_appears_during_the_question_is_not_overwritten(case, same):
    body = case.add().read_bytes() if same else b"other"
    case.add()

    def appear():
        case.fake.add_version(bucket_name("raw"), key(), body)
        return "yes"

    assert case.run(appear) == (0 if same else 1)
    assert [item["Body"] for item in case.fake.buckets[bucket_name("raw")]["versions"]] == [body]
    assert "Uploaded 0 of 1" in case.text


@pytest.mark.parametrize("answer", ["", "y", "no"])
def test_only_yes_uploads(case, answer):
    case.add()
    assert case.run(answer) == 1
    assert case.fake.keys("raw") == []


def test_a_file_that_changes_during_the_question_is_not_uploaded(case):
    path = case.add()

    def change():
        path.write_bytes(b"{}\n")
        return "yes"

    assert case.run(change) == 1
    assert "changed after the check" in case.text and case.fake.keys("raw") == []


@pytest.mark.parametrize("events, arguments, reason", [
    ([], {"source": "unknown"}, "is not in sources.yaml"),
    ([], {"name": "events.json"}, "the path is not"),
    ([], {"batch": "0123"}, "the path is not"),
    ([event()], {"day": "2026-02-30"}, "is not a date"),
    ([event(), event("drills_b04")], {}, "line 2: the source, day or batch"),
    ([event(day="2026-12-17")], {}, "line 1: the source, day or batch"),
    ([event(batch_id="f" * 16)], {}, "line 1: the source, day or batch"),
    ([event(occurred_at="2026-12-16 10:00")], {}, "has the wrong form"),
    ([event(synthetic="no")], {}, "has the wrong form"),
    ([event(occurred_at=None)], {}, "is missing"),
    ([event(occurred_at=7)], {}, "wrong type"),
    ([event() | {"payload": {"n": 2}}], {}, "content_sha256 is not the hash"),
    ([event(source_commit=OLD_COMMIT)], {}, "is not the pin"),
    ([], {"source": "revised"}, "does not fit the commit and the revision"),
    ([], {"body": b""}, "the file is empty"),
    ([], {"body": lines(event())[:-1]}, "ends with LF"),
    ([], {"body": lines(event())[:-1] + b"\r\n"}, "ends with LF"),
    ([], {"body": json.dumps(event()).encode() + b"\n"}, "not canonical JSON"),
    ([], {"body": lines(event()) + b"\n"}, "line 2: not JSON"),
    ([], {"body": b"\xff\n"}, "line 1: not JSON"),
    ([], {"body": b"[]\n"}, "wrong type"),
])
def test_a_bad_file_stops_the_run_before_aws(case, events, arguments, reason):
    case.add(source="drills_b04")
    case.add(*events, **arguments)
    assert case.run() == 1
    assert reason in case.text
    assert case.fake.calls == []


def test_other_writers_have_their_own_commit_or_batch(case):
    batch = batch_of("volume", commit=OLD_COMMIT)
    case.add(event("volume", source_commit=OLD_COMMIT, batch_id=batch), source="volume", batch=batch)
    case.add(event("seeded", batch_id="f" * 16), source="seeded", batch="f" * 16)
    assert case.run() == 0


def test_synthetic_events_are_counted_before_the_question(case):
    case.add(event(), event(synthetic=True))
    case.add(source="drills_b04")
    seen = []
    assert case.run(lambda: seen.append(case.text) or "no") == 1
    assert "drills_b03: 1 files, 2 events, 1 of them synthetic" in seen[0]
    assert "drills_b04: 1 files, 1 events, 0 of them synthetic" in seen[0]


def test_the_committed_fixtures_pass(case):
    fixtures = load_raw.ROOT / "fixtures" / "raw"
    paths = list(fixtures.rglob("events.ndjson"))
    for path in paths:
        target = case.raw / path.relative_to(fixtures)
        target.parent.mkdir(parents=True)
        shutil.copyfile(path, target)
    case.sources = load_raw.SOURCES_FILE
    case.fake = FakeLake(sources=",".join(load_sources()))
    assert case.run() == 0, case.text
    assert len(case.fake.keys("raw")) == len(paths) > 0


def test_a_file_beside_the_batches_is_refused(case):
    case.add()
    (case.raw / "notes.txt").write_text("x", encoding="utf-8")
    assert case.run() == 1
    assert "notes.txt: the path is not" in case.text


@pytest.mark.parametrize("arguments, reason", [
    ({"source": "not_applied"}, "apply 11-lake first"),
    ({"day": "2026-09-30"}, "shows only 2026-10-01 to 2026-12-24"),
    ({"day": "2026-12-25"}, "shows only 2026-10-01 to 2026-12-24"),
])
def test_what_the_table_would_hide_is_refused(case, arguments, reason):
    case.add(**arguments)
    assert case.run() == 1
    assert reason in case.text and case.fake.keys("raw") == []


def test_the_first_and_the_last_day_are_accepted(case):
    case.add(day="2026-10-01")
    case.add(day="2026-12-24")
    assert case.run() == 0


def test_check_needs_no_aws(case):
    case.add()
    assert case.run(mode=("--check",)) == 0
    assert case.fake.calls == [] and "1 files with 1 events are good" in case.text


def test_no_file_is_not_a_success(case):
    assert case.run() == 1


def test_the_read_only_identity_is_refused(case):
    case.add()
    case.fake.arn = f"arn:aws:iam::{ACCOUNT}:user/claude-ro"
    assert case.run() == 1
    assert case.fake.operations() == ["GetCallerIdentity"]


def test_an_error_is_masked_and_the_count_is_shown(case):
    case.add()
    case.add(source="drills_b04")
    case.fake.fail("PutObject", nth=2, message=f"denied for arn:aws:iam::{ACCOUNT}:user/owner")
    assert case.run() == 1
    assert "Uploaded 1 of 2" in case.text and "Failed:" in case.text and ACCOUNT not in case.text


@pytest.mark.parametrize("arguments", [[], ["--prof", "x"], ["--check", "--profile", "x"]])
def test_the_mode_is_explicit(arguments):
    with pytest.raises(SystemExit):
        load_raw.main(arguments)
