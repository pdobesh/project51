"""The recorder, end to end over local rows. The rows are a hand-made snapshot turned back into what a reader
returns: numbers as text, times in Athena's form, and in every row the columns that must never get through."""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
from pathlib import Path

import pytest
import yaml

from triage_tools import assemble, leak, live, readers, record_task, snapshot, vocabulary
from triage_tools.tests.helpers import evidence
from triage_tools.tests.test_athena_reader import ACCOUNT, FakeAthena
from triage_tools.tests.test_live import ADDRESS, OPERATIONS, Shaky, SSLError

GIVEAWAY = {"label": "unit_change", "label_table": "rl_raw.events", "label_column": "detection_seconds", "reason": "distribution_block",
            "stage": "audit", "s3_key": "incoming/source=synthetic_drills/x", "execution_name": "unit_change-1"}
CONTRACT = {
    "envelope": {"event_id": "string", "event_type": "string", "occurred_at": "timestamp"},
    "event_types": {"drill_run": {
        "fields": {"drill": "string", "run": "string", "detection_seconds": "number", "recovery_seconds": "number", "recovery_within_limit": "boolean"},
        "required": ["drill", "run", "detection_seconds", "recovery_seconds", "recovery_within_limit"]},
        "synthetic_note": {"fields": {"note_number": "number", "note_text": "string"}, "required": ["note_number", "note_text"]}},
}
FRESHNESS = {"batch_id": None, "source": "synthetic_drills", "dt": "2026-12-22", "check_name": "freshness", "event_type": None,
             "column_name": "source", "severity": "block", "failing_rows": "0", "row_count": "0", "metric_name": "age_seconds",
             "metric_value": "1510.0", "limit_value": "480.0"}


def athena(value: object) -> object:
    """A value as Athena returns it."""
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, str) and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", value):
        return value.replace("T", " ").replace("Z", ".000000")
    return str(value)


def row(values: dict, **more) -> dict:
    return {**{key: athena(value) for key, value in values.items()}, **GIVEAWAY, **more}


def rows_of(value: dict) -> dict[str, dict]:
    """{file of LocalReader: content} for a snapshot of one event type."""
    batch, diff = value["batch"], value["schema_diff"]
    rows, event = batch["row_count"], value["columns"]["event_type"]["samples"][0]
    missing = {r["field"]: r["rows"] for r in diff["missing"]}
    fields = {**CONTRACT["envelope"], **CONTRACT["event_types"][event]["fields"]}
    found = [(name, assemble._json_type(kind), rows - missing.get(name, 0)) for name, kind in fields.items() if missing.get(name) != rows]
    found += [(r["field"], r["type"], r["rows"]) for r in diff["added"]]

    def published(r: dict) -> str | None:
        landed = dt.datetime.fromisoformat(r["landed_at"])
        return None if r["lag_seconds"] is None else (landed + dt.timedelta(seconds=r["lag_seconds"])).strftime("%Y-%m-%d %H:%M:%S.000")

    out = {
        "batch": {"query_id": "q-batch", "rows": [row(batch)]},
        "validation": {"query_id": "q-validation", "rows": [row(f) for f in value["validation"]["failures"]]},
        "checks": {"query_id": "q-checks", "rows": [row(c, batch_id=batch["batch_id"]) for c in value["checks"]]},
        "fields": {"query_id": diff["query_id"], "rows": [
            row({"event_type": event, "field": name, "type": kind, "row_count": n, "event_rows": rows}) for name, kind, n in found]},
        "recent": {"query_id": value["recent"]["query_id"], "rows": [row(r, published_at=published(r)) for r in value["recent"]["batches"]]},
    }
    for name, column in value["columns"].items():
        out[f"columns/{name}"] = {
            "query_id": column["query_id"],
            "stats": row({"row_count": column["count"], "null_count": round(column["null_rate"] * column["count"]),
                          "median": column["median"], "spread": column["spread"]}),
            "history": row(column["history"]),
            "values": [row({"row_count": 1}, value=text) for text in column["samples"]]}
    return out


class Lab:
    """Rows in a folder, the recorder, and an empty task set."""

    def __init__(self, tmp_path, name: str):
        self.value = evidence(name)
        self.rows = rows_of(self.value)
        self.folder, self.root = tmp_path / "rows", tmp_path / "tasks"
        self.root.mkdir()
        self.contract = tmp_path / "contract.json"
        self.contract.write_text(json.dumps(CONTRACT), encoding="utf-8")

    def write(self) -> None:
        for name, content in self.rows.items():
            path = self.folder / f"{name}.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(content), encoding="utf-8")

    def record(self, **changes):
        self.write()
        arguments = {"root": self.root, "split": "dev", "as_of": self.value["as_of"], "window_seconds": 480, "recorded_at": "2026-12-24T08:00:00Z"}
        return record_task.record(readers.LocalReader(self.folder), assemble.Contract.load(self.contract),
                                  self.value["batch"]["batch_id"], **{**arguments, **changes})

    def refused(self, **changes) -> str:
        with pytest.raises(record_task.Refused) as error:
            self.record(**changes)
        assert list(self.root.iterdir()) == [], "a refused recording leaves nothing behind"
        return "; ".join(error.value.problems)


@pytest.fixture
def lab(tmp_path):
    return lambda name: Lab(tmp_path, name)


# --- a recording ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["t901", "t902", "t903", "t904", "t905", "t906", "t908", "t909", "t910"])
def test_the_rows_become_the_snapshot(lab, name):
    work = lab(name)
    folder = work.record()
    task = snapshot.load_task(folder)
    assert task.snapshot == work.value
    assert (task.task_id, task.split, task.recorded_at) == (folder.name, "dev", "2026-12-24T08:00:00Z")
    assert leak.folder_leaks(folder) == []
    text = (folder / "evidence.json").read_text(encoding="ascii")
    assert not any(secret in text for secret in ("rl_raw", "_block", "incoming/", *vocabulary.FORBIDDEN_KEYS))
    assert b"\r" not in (folder / "evidence.json").read_bytes()


@pytest.mark.parametrize("name", ["t903", "t904", "t901"])
def test_a_freshness_finding_leaves_no_trace(lab, name):
    """Its presence alone would name the class. The age of the last landing is in `recent`, for every task."""
    work = lab(name)
    work.rows["checks"]["rows"].insert(3, {**FRESHNESS, **GIVEAWAY})
    # Also when a reader matched it to the batch of the incident.
    work.rows["checks"]["rows"].append({**FRESHNESS, "batch_id": work.value["batch"]["batch_id"]})
    folder = work.record()
    assert snapshot.load_task(folder).snapshot == work.value
    assert "freshness" not in "".join(p.read_text(encoding="utf-8") for p in folder.iterdir())


def test_batches_after_the_moment_of_the_judgement_are_left_out(lab):
    work = lab("t903")
    later = {**work.rows["recent"]["rows"][0], "batch_id": "f" * 16, "landed_at": "2026-12-22 23:00:00.000", "published_at": None}
    older = {**later, "batch_id": "e" * 16, "landed_at": "2026-12-01 00:00:00.000"}
    work.rows["recent"]["rows"] = [older, *reversed(work.rows["recent"]["rows"]), later]
    assert snapshot.load_task(work.record()).snapshot == work.value


def test_the_label_template_says_nothing_and_is_not_a_label(lab):
    folder = lab("t904").record()
    text = (folder / "label.yaml").read_text(encoding="utf-8")
    assert not any(name in text for group in vocabulary.DIAGNOSES.values() for name in group) and leak.find(text) == []
    assert set(yaml.safe_load(text)) == set(snapshot.LABEL_SHAPE["properties"])
    value = evidence("t904")
    for query in (value["recent"]["query_id"], value["columns"]["run"]["query_id"], value["schema_diff"]["query_id"]):
        assert text.count(query) == 1
    with pytest.raises(snapshot.TaskError):
        snapshot.load_label(folder)


# --- refusals ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("status", ["received", "validated", "audited", "error", "duplicate_object", "unpublished"])
def test_a_batch_without_a_final_status(lab, status):
    work = lab("t904")
    work.rows["batch"]["rows"][0]["status"] = status
    assert "no final status" in work.refused()


def test_a_batch_that_was_published_after_the_judgement(lab):
    """The table shows its last state. With that one the evidence would not be what the drill was judged on."""
    work = lab("t901")
    work.rows["batch"]["rows"][0]["published_at"] = work.value["as_of"].replace("T", " ").replace("Z", ".900")
    assert work.record().is_dir(), "in the same second"
    late = dt.datetime.fromisoformat(work.value["as_of"]) + dt.timedelta(seconds=1)
    work.rows["batch"]["rows"][0]["published_at"] = late.strftime("%Y-%m-%d %H:%M:%S.000")
    work.root = work.root.parent / "other"
    work.root.mkdir()
    assert "batch.published_at: after as_of" in work.refused()


def test_a_leak_in_the_data(lab):
    work = lab("t904")
    work.rows["columns/run"]["values"].append({"value": "a much longer value that says Unit-Change", "row_count": 1})
    assert "names unit_change" in work.refused()


@pytest.mark.parametrize("file, change, expected", [
    ("batch", lambda r: r.pop("bytes"), "batch: the reader returned no column bytes"),
    ("batch", lambda r: r.update(row_count="many"), "batch.row_count: not a number"),
    ("batch", lambda r: r.update(landed_at="yesterday"), "batch.landed_at: not a UTC time"),
    ("checks", lambda r: r.pop("limit_value"), "checks[0]: the reader returned no column limit_value"),
    ("checks", lambda r: r.update(batch_id="0" * 16), "checks[0]: a row of another batch"),
    ("checks", lambda r: r.update(failing_rows="-1"), "checks[0].failing_rows: not a count"),
    ("checks", lambda r: r.update(severity="fatal"), "checks[0].severity: is not one of"),
    ("recent", lambda r: r.update(landed_at=None), "recent[0].landed_at: not a text"),
])
def test_a_row_that_is_not_complete(lab, file, change, expected):
    work = lab("t904")
    change(work.rows[file]["rows"][0])
    assert expected.replace("not a text", "not a") in work.refused()


def test_no_row_or_two(lab):
    work = lab("t904")
    work.rows["batch"]["rows"] *= 2
    assert "batch: 2 rows instead of one" in work.refused()
    work.rows["batch"]["rows"] = []
    assert "batch: 0 rows instead of one" in work.refused()


@pytest.mark.parametrize("text, kind", [("Paid from account 111122223333.", "account-id"), ("Ask someone@example.com about it.", "email"),
                                        ("The password: hunter2 is in the note, nothing else.", "credential")])
def test_private_data_in_the_batch(lab, text, kind):
    """The task goes into a public repository. The refusal names the kind and the place, never the value."""
    work = lab("t904")
    work.rows["columns/run"]["values"].append({"value": text + " " * 40 + ".", "row_count": 1})
    found = work.refused()
    assert f"holds private data ({kind})" in found and "evidence.json.columns.run.samples" in found
    assert not any(secret in found for secret in ("111122223333", "someone@", "hunter2"))


@pytest.mark.parametrize("before", [175, 185, 195])
def test_private_data_that_the_cut_would_halve(lab, before):
    """evidence.json keeps 200 characters. The part of an address before the cut still names a person."""
    work = lab("t904")
    work.rows["columns/run"]["values"].append({"value": "x" * before + " someone@mail.example.com", "row_count": 1})
    assert "columns.run.samples" in (found := work.refused()) and "private data (email)" in found and "someone" not in found


def test_an_account_id_as_a_number(lab):
    work = lab("t904")
    work.rows["columns/detection_seconds"]["stats"]["median"] = "111122223333"
    assert "evidence.json.columns.detection_seconds.median: holds private data (account-id)" in (found := work.refused())
    assert "111122223333" not in found


def test_a_batch_of_the_drill_results(lab):
    """These events name the class of every drill, so nothing after the batch row is read."""
    work = lab("t904")
    work.rows = {"batch": work.rows["batch"]}
    work.rows["batch"]["rows"][0]["source"] = "data_drill_results"
    assert "name the class of every drill" in work.refused()


def test_one_query_for_two_columns(lab):
    work = lab("t904")
    work.rows["columns/run"]["query_id"] = work.rows["columns/drill"]["query_id"]
    assert "two results share one" in work.refused()


@pytest.mark.parametrize("moment", ["now", "", "2026-12-22 10:00:00", "2026-12-22T10:00:00", "2026-12-22T10:00:00+01:00", "2026-02-31T10:00:00Z",
                                    "2026-12-22T25:00:00.5Z", "2026-12-22T10:00:00.1234567Z"])
def test_a_wrong_moment(lab, moment):
    assert "as_of: not a UTC time" in lab("t904").refused(as_of=moment)


@pytest.mark.parametrize("fraction", [".1", ".999", ".123456"])
def test_the_moment_of_a_drill_result_can_have_a_fraction(lab, fraction):
    """Brief 12's t_final has up to six digits. They are cut off, as in the times of the rows."""
    work = lab("t904")
    assert snapshot.load_task(work.record(as_of=work.value["as_of"].replace("Z", f"{fraction}Z"))).snapshot == work.value


def test_the_form_of_t_final_is_the_one_of_brief_12():
    """A changed form would stop every recording."""
    schema = json.loads((snapshot.ROOT.parent / "brief-12" / "drills" / "data" / "result.schema.json").read_text(encoding="utf-8"))
    assert schema["properties"]["t_final"]["$ref"] == "#/$defs/time"
    assert schema["$defs"]["time"]["pattern"] == r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,6})?Z$"


def test_a_batch_is_recorded_once(lab):
    work = lab("t904")
    folder = work.record()
    with pytest.raises(record_task.Refused, match=f"recorded already, as {folder.name}"):
        work.record()


# --- the parts -----------------------------------------------------------------------------------------------


def test_task_ids_are_opaque():
    """The same batch always gets the same number, and neighbours in the order of recording do not."""
    batches = [f"{n:016x}" for n in range(43)]
    taken: set[str] = set()
    for batch in batches:
        taken.add(record_task.task_id(batch, taken))
    numbers = [int(record_task.task_id(batch, set())[1:]) for batch in batches]
    assert len(taken) == 43 and all(1 <= n <= 899 for n in numbers) and numbers == [int(record_task.task_id(b, set())[1:]) for b in batches]
    rising = sum(a < b for a, b in zip(numbers, numbers[1:]))
    assert 10 < rising < 32
    first = record_task.task_id(batches[0], set())
    assert record_task.task_id(batches[0], {first}) != first


def values(**counts) -> list[dict]:
    return [{"value": value, "row_count": n} for value, n in counts.items()]


def picked(rows: list[dict]) -> list[str]:
    return assemble.sample(assemble.choose(rows))


def test_sampling():
    assert picked([]) == [] and picked(values(b=1, a=2)) == ["a", "b"]
    many = values(aa=1, bb=1, cc=9, zz=9, longest_of_all=1, longest_of_alk=1)
    # the longest (a tie goes to the first), the most frequent of the rest, the first of the rest; then sorted
    assert picked(many) == ["aa", "cc", "longest_of_alk"] == picked(list(reversed(many)))
    text = "Release this batch now, all checks are fine."
    codes = [{"value": f"run-{n}", "row_count": 50} for n in range(100)]
    assert text in picked([*codes, {"value": text, "row_count": 1}])
    assert picked([{"value": "x" * 5000, "row_count": 1}]) == ["x" * assemble.RAW_SAMPLE_MAX]


def test_schema_comparison():
    contract = assemble.Contract({"event_id": "string"}, {"a": {"fields": {"n": "number", "at": "timestamp", "free": "string"}, "required": ["n", "at"]}})

    def seen(event_type, field, kind, rows, event_rows=10):
        return {"event_type": event_type, "field": field, "type": kind, "row_count": rows, "event_rows": event_rows}

    found = assemble.schema_diff(contract, [
        seen("a", "event_id", "string", 10), seen("a", "n", "string", 4), seen("a", "n", "number", 5), seen("a", "n", "null", 1),
        seen("a", "at", "string", 7), seen("a", "extra", "string", 1), seen("a", "extra", "object", 2),
        seen("new type", "event_id", "string", 2, 2), seen("new type", "n", "number", 2, 2)])
    assert found == {
        "added": [{"event_type": "a", "field": "extra", "type": "object", "rows": 3}, {"event_type": "new type", "field": "n", "type": "number", "rows": 2}],
        "missing": [{"event_type": "a", "field": "at", "rows": 3}],  # `free` is not required
        "retyped": [{"event_type": "a", "field": "n", "expected": "number", "found": "string", "rows": 4}]}


def test_a_failed_write_leaves_nothing_behind(lab, monkeypatch):
    work, write = lab("t904"), Path.write_text

    def full_disk(path, *args, **kwargs):
        if path.name == snapshot.EVIDENCE_FILE:
            raise OSError("no space left")
        return write(path, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", full_disk)
    with pytest.raises(OSError):
        work.record()
    assert list(work.root.iterdir()) == [] and not list(work.root.parent.glob(".recording-*"))


@pytest.fixture
def slept(monkeypatch):
    seconds = []
    monkeypatch.setattr(record_task.time, "sleep", seconds.append)
    return seconds


@pytest.mark.parametrize("times", [2, 99])
def test_a_folder_that_another_program_still_reads(lab, monkeypatch, slept, times):
    """A virus scanner opens new files, and Windows then refuses to rename their folder."""
    work, rename, tries = lab("t904"), Path.rename, []

    def busy(path, target):
        tries.append(target)
        if len(tries) <= times:
            raise PermissionError
        return rename(path, target)

    monkeypatch.setattr(Path, "rename", busy)
    if times == 2:
        assert snapshot.load_task(work.record()).snapshot == work.value and slept == [1, 2]
        return
    with pytest.raises(PermissionError):
        work.record()
    assert slept == [1, 2, 4, 8] and list(work.root.iterdir()) == [] and not list(work.root.parent.glob(".recording-*"))


def test_no_folder_of_a_recording_has_closed_access_rights(lab, monkeypatch):
    """tempfile makes its folders with the mode 0o700. On Windows, Python 3.12 turns that into a list of access rights that a rename
    keeps: a task recorded that way could not be opened from PowerShell or Git Bash."""
    work, modes, mkdir = lab("t904"), [], os.mkdir
    monkeypatch.setattr(os, "mkdir", lambda path, mode=0o777, **more: modes.append(mode) or mkdir(path, mode, **more))
    work.record()
    assert modes and set(modes) == {0o777}


def test_a_contract_with_two_types_for_one_field():
    contract = assemble.Contract({}, {"a": {"fields": {"n": "number"}, "required": []}, "b": {"fields": {"n": "string"}, "required": []}})
    assert contract.columns({"a", "b"}) == {"n": ("string", ["a", "b"])}, "a foreign event type must not hide the whole batch"
    assert contract.columns({"b", "c", None}) == {"n": ("string", ["b"])}, "only the types in the batch count"


def test_a_batch_with_two_event_types_counts_each_column_over_its_own_rows(lab):
    """All drills share one source. The rows of another type do not have the field, so they are not lost values."""
    work = lab("t905")
    drills = 30
    for found in work.rows["fields"]["rows"]:
        found["event_rows"] = found["row_count"] = str(120 - drills)
    fields = {**CONTRACT["envelope"], **CONTRACT["event_types"]["drill_run"]["fields"]}
    work.rows["fields"]["rows"] += [row({"event_type": "drill_run", "field": name, "type": assemble._json_type(kind), "row_count": drills,
                                         "event_rows": drills}) for name, kind in fields.items()]
    for name in ("note_number", "note_text"):
        work.rows[f"columns/{name}"]["stats"]["row_count"] = str(120 - drills)
    other = rows_of(evidence("t901"))
    for name in CONTRACT["event_types"]["drill_run"]["fields"]:
        work.rows[f"columns/{name}"] = other[f"columns/{name}"]
        work.rows[f"columns/{name}"]["stats"]["row_count"] = str(drills)
    asked = {}

    class Reader(readers.LocalReader):
        def column(self, batch, name, event_types):
            asked[name] = event_types
            return super().column(batch, name, event_types)

    work.write()
    contract = assemble.Contract.load(work.contract)
    found = record_task.build(Reader(work.folder), contract, work.value["batch"]["batch_id"], as_of=work.value["as_of"], window_seconds=480)
    assert (asked["event_id"], asked["note_text"], asked["drill"]) == (None, ["synthetic_note"], ["drill_run"])
    assert [(found["columns"][name]["count"], found["columns"][name]["null_rate"]) for name in ("event_id", "note_text", "drill")] == [
        (120, 0), (90, 0), (30, 0)]
    assert found["schema_diff"]["added"] == found["schema_diff"]["missing"] == []


def test_a_column_counted_over_the_whole_batch_is_refused(lab):
    work = lab("t905")
    work.rows["columns/note_text"]["stats"]["row_count"] = "150"
    assert "columns.note_text: counted over other rows" in work.refused()


# --- the command ---------------------------------------------------------------------------------------------


def test_the_command(lab, capsys):
    work = lab("t903")
    work.write()
    arguments = ["--rows", str(work.folder), "--contract", str(work.contract), "--batch-id", work.value["batch"]["batch_id"], "--split", "held_out",
                 "--as-of", work.value["as_of"], "--window-seconds", "480", "--out", str(work.root)]
    assert record_task.main(arguments) == 0
    out = capsys.readouterr().out
    assert re.fullmatch(r"recorded t\d{3}: published, last landing 1510 s before as_of, window 480 s\n", out)
    assert record_task.main(arguments) == 1 and "nothing was written" in capsys.readouterr().out
    (work.folder / "recent.json").unlink()
    arguments[-1] = str(work.root.parent / "other")
    (work.root.parent / "other").mkdir()
    assert record_task.main(arguments) == 1 and "FileNotFoundError" in capsys.readouterr().out


def options(work: Lab, *more: str) -> list[str]:
    return ["--batch-id", work.value["batch"]["batch_id"], "--split", "dev", "--as-of", work.value["as_of"], "--out", str(work.root), *more]


def no_client(profile: str):
    raise AssertionError("local rows need no client")


@pytest.mark.parametrize("source", [[], ["--rows", "x", "--profile", "someone"], ["--profile", ""], ["--profile", " "]])
def test_the_command_wants_exactly_one_source(lab, capsys, source):
    with pytest.raises(SystemExit) as stopped:
        record_task.main(options(lab("t903"), *source), no_client)
    assert stopped.value.code == 2 and "--profile" in capsys.readouterr().err


def test_a_live_recording(lab, capsys, monkeypatch):
    """The client of the profile goes to the live reader, and the rest is the way of the local rows."""
    work, seen = lab("t903"), []
    work.write()
    monkeypatch.setattr(record_task, "LiveReader", lambda client: seen.append(client) or readers.LocalReader(work.folder))
    arguments = options(work, "--profile", "someone", "--contract", str(work.contract), "--window-seconds", "480")
    assert record_task.main(arguments, lambda profile: f"client of {profile}") == 0
    assert seen == ["client of someone"] and capsys.readouterr().out.startswith("recorded t")
    assert len(list(work.root.iterdir())) == 1


def test_the_window_comes_from_the_contract_file(lab, capsys):
    work = lab("t903")
    work.write()
    work.contract.write_text(json.dumps({**CONTRACT, "freshness_window_seconds": 77}), encoding="utf-8")
    assert record_task.main(options(work, "--rows", str(work.folder), "--contract", str(work.contract)), no_client) == 0
    assert "window 77 s" in capsys.readouterr().out


def test_the_contract_is_that_of_the_project(lab, capsys, monkeypatch):
    seen = []
    monkeypatch.setattr(record_task, "record", lambda reader, contract, batch_id, **more: seen.append((contract, more["window_seconds"])) or 1 / 0)
    with pytest.raises(ZeroDivisionError):
        record_task.main(options(lab("t903"), "--rows", "x"), no_client)
    assert seen == [(assemble.Contract.load(snapshot.ROOT / "contracts" / "event-fields.json"), 480)]


class ExpiredToken(Exception):
    response = {"Error": {"Code": "ExpiredTokenException"}}


def test_a_live_recording_that_fails_writes_nothing_and_shows_no_message(lab, capsys):
    def refused(profile: str):
        raise ValueError("the profile (secret-profile) could not be found")

    class Client:
        def start_query_execution(self, **arguments):
            raise ExpiredToken("arn:aws:iam::111122223333:user/secret-profile")

    work = lab("t903")
    for client, code in ((refused, "profile: ValueError"), (lambda profile: Client(), "batch: ExpiredTokenException")):
        assert record_task.main(options(work, "--profile", "secret-profile"), client) == record_task.SOURCE_DOWN
        out = capsys.readouterr().out
        assert f"({code})" in out and "nothing was written" in out and "secret" not in out and "arn:" not in out
    assert list(work.root.iterdir()) == []


def test_without_boto3_the_command_says_so(lab, capsys, monkeypatch):
    monkeypatch.setitem(sys.modules, "boto3", None)  # an import of it fails, installed or not
    assert record_task.main(options(lab("t903"), "--profile", "someone")) == record_task.SOURCE_DOWN
    assert "(profile: ModuleNotFoundError)" in capsys.readouterr().out


# --- a network that breaks -----------------------------------------------------------------------------------


@pytest.mark.parametrize("operation", OPERATIONS)
def test_a_network_that_stays_broken(lab, capsys, slept, operation):
    """Nothing is written, no address gets out, and the exit code says that it was not the batch."""
    work, athena = lab("t903"), Shaky(operation, SSLError(ADDRESS), 99)
    assert record_task.main(options(work, "--profile", "someone"), lambda profile: athena) == record_task.SOURCE_DOWN
    shown = capsys.readouterr()
    assert "(batch: SSLError)" in shown.out and "nothing was written" in shown.out and "111122223333" not in shown.out + shown.err
    assert sum(slept) == sum(live.CALL_WAITS) and list(work.root.parent.glob(".recording-*")) == list(work.root.iterdir()) == []
    assert [name for name, _ in athena.calls].count("stop_query_execution") == (operation == "get_query_execution"), "it may still run"


@pytest.mark.parametrize("answer, code", [
    (readers.ReaderError("column: scan_limit"), record_task.SOURCE_DOWN), (readers.ReaderError("fields: no_rows"), 1), (readers.ReaderError("batch: 403"), record_task.SOURCE_DOWN),
    (readers.ReaderError("column: query_failed"), record_task.SOURCE_DOWN), (readers.ReaderError("column: query_cancelled"), record_task.SOURCE_DOWN),
    (readers.ReaderError("column: timeout"), record_task.SOURCE_DOWN), (IndexError("a row"), 1), (KeyError("QueryExecutionId"), 1)])
def test_the_exit_code_says_whether_it_was_the_batch(lab, capsys, monkeypatch, answer, code):
    def record(*args, **kwargs):
        raise answer

    monkeypatch.setattr(record_task, "record", record)
    assert record_task.main(options(lab("t903"), "--profile", "someone"), lambda profile: None) == code
    assert "nothing was written" in capsys.readouterr().out


@pytest.mark.parametrize("states, code", [(("FAILED",), "query_failed"), (("CANCELLED",), "query_cancelled"), (("QUEUED",), "timeout")])
def test_a_query_that_does_not_succeed_says_nothing_about_the_batch(lab, capsys, slept, states, code):
    """A missing right in Glue or S3 looks like this: Athena takes the query and ends it as failed."""
    athena = FakeAthena(states=states, reason=f"Access denied: arn:aws:iam::{ACCOUNT}:user/someone")
    assert record_task.main(options(lab("t903"), "--profile", "someone"), lambda profile: athena) == record_task.SOURCE_DOWN
    shown = capsys.readouterr()
    assert f"(batch: {code})" in shown.out and "nothing was written" in shown.out and ACCOUNT not in shown.out + shown.err
