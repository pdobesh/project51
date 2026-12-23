"""The create-and-delete tests of the probe: whatever fails, nothing of ours stays and nothing else is deleted."""

from __future__ import annotations

import importlib.util
import itertools
import json
import sys
from datetime import date, datetime, timezone

import pytest

from tests.fake_aws import FakeAws, FakeError
from tools import probe_safety, probe_tables

ACCOUNT = "111122223333"  # the example account of the AWS documentation
OTHER = "444455556666"
TODAY = date(2026, 12, 23)
BUCKET = f"rl-data-probe-{ACCOUNT}-eu-north-1"
MARK = {"ManagedBy": "probe"}
NOT_OURS = {"ManagedBy": "terraform"}
READS = ("Get", "Head", "List", "BatchGet")
ALL_TESTS = ["C0", "C1", "C2", "C3", "C4", "C5", "C6", "C7", "C8", "C9", "C10", "C11", "C12", "C13", "C14",
             "C15"]
ALL_STEPS = ["stop", "D7", "D4", "D1", "D2", "D3", "D5", "D6", "check"]


@pytest.fixture(autouse=True)
def small_file(monkeypatch):
    monkeypatch.setattr(probe_tables, "BIG_BYTES", 10_100_000)  # just over the scan limit; the real one is 30 MB


@pytest.fixture
def fake():
    return FakeAws(ACCOUNT)


class Probe(probe_tables.TableProbe):
    """The real probe with a clock that does not wait, and with the lines and the waiting time recorded."""

    def __init__(self, fake):
        self.lines, self.waited = [], 0
        ticks = itertools.count()
        super().__init__(fake.client_for, ACCOUNT, probe_safety.Masker(ACCOUNT), TODAY, self.lines.append,
                         sleep=self._pass, now=lambda: datetime(2026, 12, 23, 10, tzinfo=timezone.utc),
                         timer=lambda: next(ticks) / 7)

    def _pass(self, seconds):
        self.waited += seconds


def run(fake):
    return Probe(fake).run()


def entry_of(result, test_id):
    [found] = [test for test in result["tests"] if test["id"] == test_id]
    return found


def not_ok(entries):
    return [entry["id"] for entry in entries if not entry["ok"]]


def writes(fake):
    return [operation for operation in fake.operations() if not operation.startswith(READS)]


def statements(fake):
    return [parameters["QueryString"] for _, name, parameters in fake.calls if name == "StartQueryExecution"]


def add_leftovers(fake):
    """What a run leaves when the computer is switched off in the middle of it."""
    fake.add_bucket(BUCKET, MARK, ["results/a.csv", "tables/rl_probe/iceberg_events/data/x.parquet"])
    config = {"ResultConfiguration": {"OutputLocation": f"s3://{BUCKET}/results/"}}
    fake.workgroups["rl-data-probe"] = {"config": config, "tags": dict(MARK)}
    fake.workgroups["rl-data-probe-managed"] = {"config": {}, "tags": dict(MARK)}
    fake.add_database("rl_probe", dict(MARK), ["events_openx", "events_big", "iceberg_events"])
    fake.add_group("rl-data-probe", dict(MARK))


# --- the happy path ---


def test_the_happy_path_passes_and_leaves_nothing(fake):
    result = run(fake)
    assert not_ok(result["tests"]) == []
    assert [test["id"] for test in result["tests"]] == ALL_TESTS
    assert [step["id"] for step in result["clean_up"]] == ALL_STEPS
    assert not_ok(result["clean_up"]) == []
    assert (result["left_behind"], result["stopped_by"], fake.what_is_left()) == ([], None, [])


def test_the_facts_of_the_happy_path(fake):
    result = run(fake)
    first = entry_of(result, "C2")
    assert (first["started_at"], first["seconds"]) == ("2026-12-23T10:00:00Z", 0.1)
    assert first["facts"] == {"enforced": True, "scan_limit_bytes": 10_000_000, "engine": "Athena engine version 3",
                              "result_location_kept": True}
    assert entry_of(result, "C4")["facts"] == {"second_write": {"code": "PreconditionFailed", "http_status": 412}}
    merge = entry_of(result, "C9")["facts"]
    assert (merge["rows_changed_first"], merge["rows_changed_second"]) == (2, 0)
    assert (merge["snapshots_before"], merge["snapshots_after_first"], merge["snapshots_after_second"]) == (1, 2, 2)
    old = entry_of(result, "C10")["facts"]
    assert (old["rows_now"], old["rows_in_first_snapshot"], old["rows_with_parameter"]) == (6, 4, 1)
    cancelled = entry_of(result, "C12")["facts"]["queries"][-1]
    assert cancelled == {"query": "SELECT over the scan limit", "state": "CANCELLED", "scanned_bytes": 10_000_001,
                         "reason": "Bytes scanned limit was exceeded"}


def test_everything_that_takes_tags_gets_them(fake):
    run(fake)
    given = {name: parameters for _, name, parameters in fake.calls}
    tags = {"Project": "aws-reliability-lab", "Repo": "project51", "ManagedBy": "probe"}
    as_list = [{"Key": key, "Value": value} for key, value in tags.items()]
    assert given["PutBucketTagging"]["Tagging"]["TagSet"] == as_list
    assert given["CreateScheduleGroup"]["Tags"] == as_list
    assert given["CreateDatabase"]["DatabaseInput"]["Parameters"] == tags
    groups = [parameters for _, name, parameters in fake.calls if name == "CreateWorkGroup"]
    assert [group["Tags"] for group in groups] == [as_list, as_list]


def test_s3_calls_name_the_expected_owner(fake):
    add_leftovers(fake)
    run(fake)
    for service, operation, parameters in fake.calls:
        if service == "s3" and operation != "CreateBucket":  # the only one that does not take it
            assert parameters["ExpectedBucketOwner"] == ACCOUNT, operation


def test_each_athena_call_has_one_statement_without_a_semicolon(fake):
    run(fake)
    assert len(statements(fake)) > 15
    assert not [sql for sql in statements(fake) if ";" in sql]


# --- something fails ---


def all_calls():
    """How often each operation is called on the happy path: [("HeadBucket", 1), ...]."""
    fake = FakeAws(ACCOUNT)
    run(fake)
    seen: dict[str, int] = {}
    for operation in fake.operations():
        seen[operation] = seen.get(operation, 0) + 1
    return [(operation, nth) for operation, count in seen.items() for nth in range(1, count + 1)]


CREATES = ("CreateBucket", "PutPublicAccessBlock", "PutBucketTagging", "CreateWorkGroup", "CreateDatabase", "PutObject",
           "StartQueryExecution", "CreateScheduleGroup")


@pytest.mark.parametrize("after", [False, True], ids=["before", "after"])
def test_every_failing_create_call_leaves_nothing(after):
    creates = [(operation, nth) for operation, nth in all_calls() if operation in CREATES]
    assert {operation for operation, _ in creates} == set(CREATES)
    for operation, nth in creates:
        fake = FakeAws(ACCOUNT)
        fake.fail(operation, nth, after)
        result = run(fake)
        assert (fake.what_is_left(), result["left_behind"]) == ([], []), (operation, nth)
        assert not_ok(result["clean_up"]) == [], (operation, nth)


@pytest.mark.parametrize("after", [False, True], ids=["before", "after"])
def test_any_single_failing_call_leaves_nothing(after):
    for operation, nth in all_calls():
        if operation not in CREATES:
            fake = FakeAws(ACCOUNT)
            fake.fail(operation, nth, after)
            result = run(fake)
            assert (fake.what_is_left(), result["left_behind"]) == ([], []), (operation, nth)


@pytest.mark.parametrize("after", [False, True], ids=["before", "after"])
def test_ctrl_c_at_any_call_still_cleans_up(after):
    for operation, nth in all_calls():
        fake = FakeAws(ACCOUNT)
        fake.fail(operation, nth, after, error=KeyboardInterrupt())
        with pytest.raises(KeyboardInterrupt):
            run(fake)
        assert fake.what_is_left() == [], (operation, nth)


def test_what_is_left_after_the_sign_in_expired_is_reported():
    """From some call on nothing works any more, so the clean-up cannot either. The report must say so."""
    for nth in range(1, len(all_calls()) + 1, 7):
        fake = FakeAws(ACCOUNT)
        fake.fail("*", nth, times=None, code="ExpiredTokenException")
        result = run(fake)
        assert result["left_behind"] or not fake.what_is_left(), nth
        fake.faults.clear()
        Probe(fake).clean_up_only()
        assert fake.what_is_left() == [], nth


def test_ctrl_c_again_and_again_during_the_clean_up(fake):
    fake.fail("StartQueryExecution", nth=5, error=KeyboardInterrupt())
    fake.fail("DeleteDatabase", times=2, error=KeyboardInterrupt())
    fake.fail("DeleteBucket", times=2, error=KeyboardInterrupt())
    probe = Probe(fake)
    with pytest.raises(KeyboardInterrupt):
        probe.run()
    assert (fake.what_is_left(), probe.result["left_behind"]) == ([], [])


def test_an_interrupted_run_says_what_is_left(fake):
    fake.fail("CreateDatabase", error=KeyboardInterrupt())
    fake.fail("DeleteBucket", times=None)
    probe = Probe(fake)
    with pytest.raises(KeyboardInterrupt):
        probe.run()
    assert "STILL IN THE ACCOUNT: bucket" in probe.lines


@pytest.mark.parametrize("operation, stopped_by", [("CreateWorkGroup", "C2"), ("CreateDatabase", "C3")])
def test_a_failed_workgroup_or_database_stops_the_tests(fake, operation, stopped_by):
    fake.fail(operation, code="AccessDeniedException", message=f"not allowed for {ACCOUNT}")
    result = run(fake)
    assert (result["stopped_by"], result["tests"][-1]["id"]) == (stopped_by, stopped_by)
    assert result["tests"][-1]["error"] == {"code": "AccessDeniedException", "message": "not allowed for <account>",
                                            "http_status": 400}
    assert fake.what_is_left() == []


@pytest.mark.parametrize("start, stopped_by", [("CREATE EXTERNAL TABLE", "C5"), ("CREATE TABLE", "C8")])
def test_a_failed_table_stops_the_tests(fake, start, stopped_by):
    fake.broken[start] = "HIVE_METASTORE_ERROR: refused"
    result = run(fake)
    assert (result["stopped_by"], result["tests"][-1]["id"]) == (stopped_by, stopped_by)
    assert "HIVE_METASTORE_ERROR: refused" in result["tests"][-1]["error"]["message"]
    assert entry_of(result, stopped_by)["facts"]["queries"][0]["state"] == "FAILED"
    assert fake.what_is_left() == []


@pytest.mark.parametrize("start, failed", [("MERGE", "C9"), ("OPTIMIZE", "C11"), ("VACUUM", "C11")])
def test_other_failures_are_recorded_and_the_tests_go_on(fake, start, failed):
    fake.broken[start] = "refused"
    result = run(fake)
    assert (result["stopped_by"], not_ok(result["tests"])) == (None, [failed])
    assert [test["id"] for test in result["tests"]] == ALL_TESTS


def test_a_scan_limit_that_does_not_cancel_is_a_failure(fake):
    fake.scan_limit_works = False
    result = run(fake)
    assert not_ok(result["tests"]) == ["C12"]
    assert entry_of(result, "C12")["facts"]["queries"][-1]["state"] == "SUCCEEDED"


def test_a_broken_line_is_answered_for_both_settings(fake):
    facts = entry_of(run(fake), "C15")["facts"]
    assert facts["default"] == "the query failed"
    assert "HIVE_CURSOR_ERROR" in facts["queries"][1]["reason"]
    assert facts["default_only_the_good_batch"] == {"rows": 1, "rows_with_id": 1}
    assert facts["ignore_malformed"] == {"rows": 3, "rows_with_id": 2}


def test_a_broken_line_that_nothing_can_ignore_is_a_failure(fake):
    fake.strict_serde = True
    result = run(fake)
    assert (not_ok(result["tests"]), fake.what_is_left()) == (["C15"], [])


def test_an_accepted_second_write_is_a_failure(fake, monkeypatch):
    put = fake._s3_PutObject
    monkeypatch.setattr(fake, "_s3_PutObject", lambda IfNoneMatch=None, **parameters: put(**parameters))
    result = run(fake)
    assert not_ok(result["tests"]) == ["C4"]
    assert entry_of(result, "C6")["ok"]  # the object is there


def test_a_test_without_its_input_is_skipped(fake):
    fake.fail("PutBucketTagging")
    result = run(fake)
    skipped = {test["id"]: test["skipped"] for test in result["tests"] if "skipped" in test}
    assert list(skipped) == ["C2", "C4", "C5", "C6", "C7", "C8", "C9", "C10", "C11", "C12", "C15"]
    assert skipped["C5"] == "missing: workgroup"
    assert [test["id"] for test in result["tests"] if test["ok"]] == ["C0", "C3", "C13", "C14"]
    assert result["stopped_by"] is None
    assert "PutObject" not in fake.operations()  # an unmarked bucket stays empty


# --- queries that do not end ---


def test_a_query_without_an_end_is_stopped(fake):
    fake.endless.add("OPTIMIZE")
    probe = Probe(fake)
    result = probe.run()
    assert not_ok(result["tests"]) == ["C11"]
    assert "no end after 300 seconds" in entry_of(result, "C11")["error"]["message"]
    assert [entry["query"] for entry in entry_of(result, "C11")["facts"]["queries"]] == ["OPTIMIZE", "VACUUM"]
    assert (fake.what_is_left(), 300 <= probe.waited < 500) == ([], True)


@pytest.mark.parametrize("endless", [False, True], ids=["ends by itself", "runs on"])
def test_a_query_whose_start_call_failed_is_found_and_stopped(fake, endless):
    if endless:
        fake.endless.add("CREATE TABLE")
    fake.fail("StartQueryExecution", after=True, when=lambda call: call["QueryString"].startswith("CREATE TABLE"))
    result = run(fake)
    assert (result["stopped_by"], fake.what_is_left()) == ("C8", [])
    assert ("StopQueryExecution" in fake.operations()) == endless


def test_running_queries_of_an_earlier_run_are_stopped_on_every_page(fake):
    add_leftovers(fake)
    fake.endless.add("SELECT 1")
    for _ in range(120):
        fake._athena_StartQueryExecution("SELECT 1 AS one", "rl-data-probe")
    result = Probe(fake).clean_up_only()
    assert (result["left_behind"], fake.what_is_left()) == ([], [])


# --- things that are not ours ---


def foreign_bucket(fake):
    fake.add_bucket(BUCKET, NOT_OURS)


def untagged_bucket_with_a_file(fake):
    fake.add_bucket(BUCKET, keys=["someone.txt"])


def untagged_bucket_with_an_open_upload(fake):
    fake.add_bucket(BUCKET)["uploads"]["u1"] = "big.bin"


def bucket_of_another_account(fake):
    fake.add_bucket(BUCKET, MARK, owner=OTHER)


def foreign_workgroup(fake):
    fake.workgroups["rl-data-probe"] = {"config": {}, "tags": {}}


def foreign_managed_workgroup(fake):
    fake.workgroups["rl-data-probe-managed"] = {"config": {}, "tags": dict(NOT_OURS)}


def foreign_database(fake):
    fake.add_database("rl_probe", tables=["events_openx"])


def foreign_group(fake):
    fake.add_group("rl-data-probe", NOT_OURS)


@pytest.mark.parametrize("method", ["run", "clean_up_only"])
@pytest.mark.parametrize("add, kind", [
    (foreign_bucket, "bucket"),
    (untagged_bucket_with_a_file, "bucket"),
    (untagged_bucket_with_an_open_upload, "bucket"),
    (bucket_of_another_account, "bucket"),
    (foreign_workgroup, "workgroup"),
    (foreign_managed_workgroup, "managed workgroup"),
    (foreign_database, "database"),
    (foreign_group, "schedule group"),
])
def test_something_without_the_mark_stops_the_probe(fake, add, kind, method):
    add(fake)
    before = fake.what_is_left()
    result = getattr(Probe(fake), method)()
    assert result["stopped_by"] == f"C0: not ours: {kind}"
    assert ([test["id"] for test in result["tests"]], result["clean_up"], result["left_behind"]) == (["C0"], [], [])
    assert (writes(fake), fake.what_is_left()) == ([], before)


def test_a_foreign_thing_also_protects_our_leftovers_but_they_are_reported(fake):
    add_leftovers(fake)
    fake.workgroups["rl-data-probe"]["tags"] = {}
    before = fake.what_is_left()
    result = run(fake)
    assert result["stopped_by"] == "C0: not ours: workgroup"
    assert result["left_behind"] == ["bucket", "managed workgroup", "database", "schedule group"]
    assert (writes(fake), fake.what_is_left()) == ([], before)


@pytest.mark.parametrize("operation, add, code, kind", [
    ("CreateBucket", untagged_bucket_with_a_file, "BucketAlreadyOwnedByYou", "bucket"),
    ("CreateWorkGroup", foreign_workgroup, "InvalidRequestException", "workgroup"),
    ("CreateDatabase", foreign_database, "AlreadyExistsException", "database"),
    ("CreateScheduleGroup", foreign_group, "ConflictException", "schedule group"),
])
def test_what_somebody_else_creates_after_c0_is_not_deleted(fake, operation, add, code, kind):
    def appears(_):
        add(fake)
        return True

    fake.fail(operation, when=appears, code=code)
    result = run(fake)
    left = fake.what_is_left()
    assert len(left) == (2 if kind == "database" else 1), left  # the database holds a table
    assert result["left_behind"][0] == kind
    refused = [step["error"]["code"] for step in result["clean_up"] if not step["ok"]]
    assert set(refused) == {"NotOurs", "StillThere"}


def test_only_the_fixed_names_are_ever_deleted(fake):
    fake.add_bucket(f"rl-data-raw-{ACCOUNT}-eu-north-1", MARK, ["incoming/x"])
    fake.add_bucket(f"{BUCKET}-2", MARK, ["x"])
    fake.workgroups["rl-data-agent"] = {"config": {}, "tags": dict(MARK)}
    fake.add_database("rl_raw", dict(MARK), ["events"])
    fake.add_group("default", dict(MARK))
    before = fake.what_is_left()
    add_leftovers(fake)
    assert run(fake)["left_behind"] == []
    assert fake.what_is_left() == before
    assert [len(bucket["versions"]) for bucket in fake.buckets.values()] == [1, 1]


# --- what an earlier run left ---


def test_leftovers_are_removed_before_the_tests(fake):
    add_leftovers(fake)
    fake.name_blocked = 3  # S3 needs a moment before the name is free again
    result = run(fake)
    assert not_ok(result["tests"] + result["clean_up"]) == []
    assert entry_of(result, "C0")["facts"] == {"from_an_earlier_run": list(probe_tables.KINDS)}
    assert fake.operations().index("DeleteBucket") < fake.operations().index("CreateBucket")
    assert (fake.what_is_left(), result["left_behind"]) == ([], [])


def test_clean_up_only_creates_nothing(fake):
    add_leftovers(fake)
    result = Probe(fake).clean_up_only()
    assert ([test["id"] for test in result["tests"]], result["stopped_by"]) == (["C0"], None)
    assert (fake.what_is_left(), result["left_behind"]) == ([], [])
    assert not [name for name in fake.operations() if name in CREATES and name != "StartQueryExecution"]
    assert [sql.split()[0] for sql in statements(fake)] == ["DROP"]


def test_clean_up_only_in_an_empty_account(fake):
    result = Probe(fake).clean_up_only()
    assert (result["left_behind"], result["stopped_by"], result["clean_up"], writes(fake)) == ([], None, [], [])


def test_an_empty_bucket_without_a_tag_is_ours(fake):
    fake.add_bucket(BUCKET)
    result = Probe(fake).clean_up_only()
    assert (result["stopped_by"], fake.what_is_left()) == (None, [])
    assert "DeleteObjects" not in fake.operations()


def test_leftovers_that_cannot_be_removed_stop_the_probe(fake):
    add_leftovers(fake)
    fake.fail("DeleteWorkGroup", times=None)
    result = run(fake)
    assert result["stopped_by"].startswith("C0")
    assert result["left_behind"] == ["workgroup", "managed workgroup"]
    assert "CreateBucket" not in fake.operations()
    fake.faults.clear()
    result = Probe(fake).clean_up_only()
    assert (result["left_behind"], fake.what_is_left()) == ([], [])


def test_a_group_that_is_being_deleted_is_only_waited_for(fake):
    fake.add_group("rl-data-probe", NOT_OURS, state="DELETING")
    result = Probe(fake).clean_up_only()
    assert (result["left_behind"], writes(fake)) == ([], [])


def test_versions_markers_and_open_uploads_are_removed(fake):
    bucket = fake.add_bucket(BUCKET, MARK)
    for number in range(25):
        fake.add_version(BUCKET, "a", b"x", version=f"v{number}")
    fake.add_version(BUCKET, "a", b"", version="m1", marker=True)
    bucket["uploads"].update({"u1": "big.bin", "u2": "big.bin"})
    fake.page = 10
    result = Probe(fake).clean_up_only()
    assert (result["left_behind"], fake.what_is_left()) == ([], [])


# --- a clean-up step that fails ---


@pytest.mark.parametrize("operation, name, step, left", [
    ("DeleteScheduleGroup", "rl-data-probe", "D7", ["schedule group"]),
    ("DeleteWorkGroup", "rl-data-probe-managed", "D4", ["managed workgroup"]),
    ("DeleteDatabase", "rl_probe", "D3", ["database"]),
    ("DeleteWorkGroup", "rl-data-probe", "D5", ["workgroup"]),
    ("DeleteBucket", BUCKET, "D6", ["bucket"]),
    ("DeleteTable", "events_big", "D2", []),  # the database takes it along
])
def test_a_failing_step_is_reported_and_the_others_run(fake, operation, name, step, left):
    fake.fail(operation, times=None, when=lambda call: name in call.values(), message=f"no right to {BUCKET}")
    result = run(fake)
    assert result["left_behind"] == left
    assert not_ok(result["clean_up"]) == [step] + (["check"] if left else [])
    assert [entry["id"] for entry in result["clean_up"]] == ALL_STEPS
    assert len(fake.what_is_left()) == len(left)
    [failed] = [entry for entry in result["clean_up"] if entry["id"] == step]
    assert failed["error"]["message"] == "no right to rl-data-probe-<account>-eu-north-1"


def test_an_object_that_cannot_be_deleted_keeps_the_bucket(fake):
    fake.locked_keys.add("big/events.ndjson")
    result = run(fake)
    assert result["left_behind"] == ["bucket"]
    [failed] = [entry for entry in result["clean_up"] if entry["id"] == "D6"]
    assert failed["error"]["message"] == "1 objects were not deleted: AccessDenied"


def test_glue_removes_the_iceberg_table_when_athena_cannot(fake):
    fake.broken["DROP TABLE"] = "refused"
    result = run(fake)
    assert not_ok(result["clean_up"]) == []
    assert {"DatabaseName": "rl_probe", "Name": "iceberg_events"} in [
        parameters for _, name, parameters in fake.calls if name == "DeleteTable"]
    assert fake.what_is_left() == []


def test_a_group_that_stays_in_deleting_is_left_behind_after_a_limit(fake):
    fake.deleting_polls = 10**9
    probe = Probe(fake)
    result = probe.run()
    assert (result["left_behind"], not_ok(result["clean_up"])) == (["schedule group"], ["D7", "check"])
    assert probe.waited < 500


def test_a_name_that_cannot_be_looked_up_counts_as_left(fake):
    fake.fail("GetDatabase", nth=3, times=None)  # from the clean-up on
    result = run(fake)
    assert (result["left_behind"], not_ok(result["clean_up"])) == (["database"], ["D3", "check"])


def test_a_broken_console_does_not_end_the_clean_up(fake):
    def closed(line):
        raise BrokenPipeError

    probe = Probe(fake)
    probe.say = closed
    assert probe.run()["left_behind"] == []
    assert fake.what_is_left() == []


# --- the nested payload ---


def java_map(text):
    return "{b_key=1, a_key=x}"


@pytest.mark.parametrize("broken", [lambda text: None, java_map])
def test_the_hive_serde_is_tried_when_openx_fails(fake, broken):
    fake.payload_text["openx"] = broken
    result = run(fake)
    assert [test["id"] for test in result["tests"]][6:9] == ["C6", "C6-hive", "C7"]
    assert (not_ok(result["tests"]), result["stopped_by"]) == (["C6"], None)
    assert entry_of(result, "C6")["facts"]["object_equals_input"] is False
    assert entry_of(result, "C6-hive")["facts"]["object_equals_input"] is True
    [ctas] = [sql for sql in statements(fake) if sql.startswith("CREATE TABLE")]
    assert "rl_probe.events_hive" in ctas
    assert fake.what_is_left() == []


def test_iceberg_is_tested_even_if_no_serde_works(fake):
    fake.payload_text = {"openx": lambda text: None, "hcatalog": lambda text: None}
    result = run(fake)
    assert not_ok(result["tests"]) == ["C6", "C6-hive"]
    assert entry_of(result, "C10")["facts"]["rows_in_first_snapshot"] == 2


def test_the_yes_and_no_answers_about_the_text(fake):
    facts = entry_of(run(fake), "C6")["facts"]
    names = ("object_equals_input", "array_equals_input", "key_order_kept", "spaces_kept", "number_1.50_kept",
             "upper_case_kept", "null_gives_null", "missing_gives_null")
    assert [facts[name] for name in names] == [True] * 8

    def rewritten(text):
        value = json.loads(text)
        if isinstance(value, dict):
            value = {key.lower(): value[key] for key in sorted(value)}
        return json.dumps(value, separators=(",", ":"), ensure_ascii=False)

    fake.payload_text["openx"] = rewritten
    facts = entry_of(run(fake), "C6")["facts"]
    assert [facts[name] for name in names] == [False, True, False, False, False, False, True, True]


def test_the_input_line_is_what_the_questions_need():
    payload = probe_tables.PAYLOAD_P1
    assert '"nested": {"k": [1, 2, {"z": null}]}' in payload and '"price":1.50' in payload
    keys = list(json.loads(payload))
    assert keys != sorted(keys)
    lines = [json.loads(line) for line in probe_tables.event_lines("2026-12-23").splitlines()]
    assert [line["event_id"] for line in lines] == ["p1", "p2", "p3", "p4"]
    assert [line.get("payload", "missing") for line in lines[2:]] == [None, "missing"]


# --- what is recorded ---


def test_no_fact_and_no_line_holds_private_text(fake):
    query_id = "01234567-89ab-4cde-8f01-234567890123"
    fake.broken["MERGE"] = (f"cannot write s3://{BUCKET}/tables/x for arn:aws:iam::{ACCOUNT}:user/owner, "
                            f"snapshot 4000000000000000017, query {query_id}")
    fake.fail("DeleteBucket", times=None, message=f"{BUCKET} is not empty")
    probe = Probe(fake)
    result = probe.run()
    for text in (json.dumps(result, ensure_ascii=False), "\n".join(probe.lines)):
        assert probe_safety.find_private(text, ACCOUNT) == []
        for private in (ACCOUNT, BUCKET, "s3://", "arn:", "4000000000000000", query_id, "00000000-0000-4000"):
            assert private not in text
    assert "cannot write <s3 path>" in entry_of(result, "C9")["error"]["message"]


def test_the_evidence_of_a_run_can_be_written(fake, tmp_path):
    add_leftovers(fake)
    path = probe_safety.write_evidence(tmp_path, "probe", run(fake), ACCOUNT)
    assert json.loads(path.read_text(encoding="utf-8"))["left_behind"] == []


def test_describe_names_everything_and_no_account():
    text = "\n".join(probe_tables.describe())
    names = [*probe_tables.WORKGROUP_NAMES.values(), *probe_tables.TABLES, "rl_probe", "<account>"]
    assert not [name for name in names if name not in text]
    assert probe_safety.find_private(text, ACCOUNT) == []


@pytest.mark.parametrize("account", [None, "", "<account>", "1111222233334"])
def test_a_wrong_account_id_is_refused(fake, account):
    with pytest.raises(ValueError):
        probe_tables.TableProbe(fake.client_for, account, None, TODAY, print)
    assert fake.calls == []


# --- against the real definitions of the services ---


def test_the_module_works_without_the_sdk(monkeypatch):
    for name in ("boto3", "botocore"):
        monkeypatch.setitem(sys.modules, name, None)  # an import of it now fails
    spec = importlib.util.spec_from_file_location("probe_tables_again", probe_tables.__file__)
    spec.loader.exec_module(importlib.util.module_from_spec(spec))


def test_the_calls_match_the_service_models():
    pytest.importorskip("botocore")
    from botocore.loaders import Loader
    from botocore.model import ServiceModel
    from botocore.validate import ParamValidator

    # Not through a botocore session: that one opens the AWS config and credentials files of the user.
    loader = Loader([Loader.BUILTIN_DATA_PATH], include_default_search_paths=False)

    def service_model(service):  # load_service_model would first list the folders of all 400 services
        version = loader.determine_latest_version(service, "service-2")
        return ServiceModel(loader.load_data(f"{service}/{version}/service-2"), service)

    happy, more = FakeAws(ACCOUNT), FakeAws(ACCOUNT)
    run(happy)
    add_leftovers(more)
    more.buckets[BUCKET]["uploads"]["u1"] = "big.bin"
    more.payload_text["openx"] = lambda text: None
    more.fail("StartQueryExecution", after=True, when=lambda call: call["QueryString"].startswith("VACUUM"))
    more.endless.add("VACUUM")
    run(more)

    models = {service: service_model(service) for service in {service for service, _, _ in happy.calls}}
    checked = set()
    for service, operation, parameters in happy.calls + more.calls:
        assert operation in models[service].operation_names, (service, operation)
        shape = models[service].operation_model(operation).input_shape
        report = ParamValidator().validate(parameters, shape)
        assert not report.has_errors(), (service, operation, report.generate_report())
        checked.add(operation)
    for service, operation, answer in happy.answers + more.answers:  # the fake invents no fields either
        if answer:
            report = ParamValidator().validate(answer, models[service].operation_model(operation).output_shape)
            assert not report.has_errors(), (service, operation, report.generate_report())
    assert {"AbortMultipartUpload", "StopQueryExecution", "DeleteObjects", "ListTagsForResource"} <= checked


def test_the_error_of_the_fake_looks_like_a_client_error():
    exceptions = pytest.importorskip("botocore.exceptions")
    ours = FakeError("404", "Not Found", "HeadBucket")
    real = exceptions.ClientError(ours.response, "HeadBucket")
    assert (str(ours), ours.response, ours.operation_name) == (str(real), real.response, real.operation_name)
