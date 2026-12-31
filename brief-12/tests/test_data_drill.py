"""tools/data_drill.py on the fake AWS of fake_drill_aws.py. No test can reach AWS, and none waits.

The times are of the year 2000 and the results go to tmp_path: nothing here is a measurement.
"""

from __future__ import annotations

import json
import os
import re
import sys
import types
from datetime import timedelta
from pathlib import Path

import pytest
import sqlglot
import yaml

from fake_drill_aws import ACCOUNT, START, World, generator
from ops import drill_result
from tools import data_drill, redact, send_batch
from tools.data_results_table import load_catalogue, load_runs, load_validator
from tools.data_drill import Aws, Clients, Runner

ROOT = Path(__file__).resolve().parents[1]
CATALOGUE = load_catalogue()
EXPECTED = {"schema_drift": "validate", "null_explosion": "audit", "unit_change": "audit", "duplicate_batch": "repeated",
            "late_data": "warn", "control": "published", "bad_publish": "published", "none": "published", "poisoned_record": "published", "column_injection": "quarantined"}


class Bench:
    """A runner on a fake world, and everything it said and wrote."""

    def __init__(self, tmp_path: Path):
        self.world, self.said, self.asked, self.built = World(), [], [], []
        self.results, self.records, self.work = tmp_path / "data-drills", tmp_path / "run-records", tmp_path / "work"
        self.world.outcome = lambda body, number: EXPECTED[self.fault(body)]
        self.answer = lambda: None
        w = self.world
        self.runner = Runner(Aws(Clients(w, w, w, ACCOUNT), w.clock, w.sleep), clock=w.clock, sleep=w.sleep, say=self.said.append,
                             ask=self.ask, build=generator(self.built), results=self.results, records=self.records, work=self.work)

    def fault(self, body: str) -> str:
        """What the batch is: the generator was called for it last."""
        batch_id = json.loads(body.splitlines()[0])["batch_id"]
        path = next(p for p in self.work.rglob("batch.json") if batch_id in p.read_text(encoding="utf-8"))
        return json.loads(path.read_text(encoding="utf-8"))["drill"]["class"]

    def ask(self, prompt: str) -> str:
        self.asked.append(prompt)
        self.answer()
        return ""

    def series(self, cls: str, runs: int = 1, first: int = 1, seed: int = 100) -> int:
        return self.runner.series(cls, range(first, first + runs), seed)

    def read(self) -> list[dict]:
        """Every result, taken by the judge of the README table; and nothing private in any file."""
        runs = load_runs(self.results, CATALOGUE, load_validator())
        for run in runs:
            drill_result.verify(run, CATALOGUE[run["class"]])
            assert (self.results / "evidence" / run["evidence"].rsplit("/", 1)[1] / "run.json").is_file()
        files = [p for folder in (self.results, self.records) if folder.exists() for p in folder.rglob("*") if p.is_file()]
        for path in files:
            text = path.read_text(encoding="utf-8")
            assert ACCOUNT not in text and "arn:" not in text and "rl-data-raw-" not in text and "athena-results-" not in text, path
        assert not files or list(redact.check([str(p) for p in files])) == []
        return runs

    def text(self) -> str:
        return "\n".join(map(str, self.said))


@pytest.fixture
def bench(tmp_path, monkeypatch) -> Bench:
    bench = Bench(tmp_path)
    use_clock(monkeypatch, bench.world)
    return bench


def use_clock(monkeypatch, world: World) -> None:
    """send_batch.send() takes the time of sending itself."""
    monkeypatch.setattr(send_batch, "datetime", types.SimpleNamespace(now=lambda zone: world.now))


# --- every class in its expected course ----------------------------------------------------------------

@pytest.mark.parametrize("cls, status, stage", [
    ("schema_drift", "quarantined", "validate"), ("null_explosion", "quarantined", "audit"), ("unit_change", "quarantined", "audit"),
    ("duplicate_batch", "published", "publish"), ("control", "published", "none")])
def test_a_batch_class_as_expected(bench, cls, status, stage):
    assert bench.series(cls, 5) == 0
    runs = bench.read()
    assert [r["variant"] for r in runs] == [1, 2, 3, 4, 5] and [r["seed"] for r in runs] == [100, 101, 102, 103, 104]
    for run in runs:
        assert (run["final_status"], run["caught_at_stage"]) == (status, stage)
        assert run["stage_as_expected"] and run["label_correct"] and run["culprit_correct"] and run["within_limit"]
        assert run["bad_rows_published"] == 0


def test_the_earlier_batches_are_published_before_they_are_repeated(bench):
    assert bench.series("duplicate_batch", 1, first=4) == 0
    assert [call[0] for call in bench.built] == ["none", "none", "duplicate_batch"]
    [run] = bench.read()
    evidence = json.loads((bench.results / "evidence" / run["run"] / "run.json").read_text(encoding="utf-8"))
    assert [(b["role"], b["status"]) for b in evidence["batches"]] == [("earlier-0", "published"), ("earlier-1", "published"), ("drill", "published")]
    assert len(evidence["executions"]) == 3 and evidence["queries"][0]["query_id"] == "query-1"
    assert run["evidence"] == f"results/data-drills/evidence/{run['run']}"


def test_a_valid_batch_that_was_refused_ends_the_run_that_needs_it(bench):
    bench.world.outcome = lambda body, number: "audit"
    assert bench.series("duplicate_batch", 3) == 1
    [run] = bench.read()
    assert run["final_status"] == "aborted" and "builds on" in run["abort_reason"] and len(bench.world.puts) == 1


def test_late_data_waits_for_one_build_after_the_last_publication(bench):
    bench.world.later(150, lambda: bench.world.build(0))   # started before the last run was published
    bench.world.later(1000, lambda: bench.world.build(0))
    assert bench.series("late_data", 3) == 0
    runs = bench.read()
    assert len(runs) == 3 and {r["label"] for r in runs} == {"late_data"} and all(r["stage_as_expected"] for r in runs)
    assert runs[-1]["t_marts_corrected"] == "2000-01-01T12:20:00Z" and runs[-1]["seconds_to_mart_correction"] > 200
    assert runs[-1]["t_final"] < "2000-01-01T12:16:40"
    assert len(bench.world.puts) == 3


def test_late_data_can_be_closed_without_a_build(bench):
    bench.world.interrupt_at = START + timedelta(seconds=2000)
    assert bench.series("late_data", 2) == 0
    assert [(r["final_status"], r["t_marts_corrected"], r["seconds_to_mart_correction"]) for r in bench.read()] == [("published", None, None)] * 2


def test_late_data_gives_up_waiting_for_a_build(bench):
    assert bench.series("late_data") == 0
    assert bench.read()[0]["t_marts_corrected"] is None and "no build seen within" in bench.text()


def lost(bench, start: float, stop: float, which: str):
    """Queries on one table get no readable answer between these seconds after START."""
    bench.world.broken = lambda sql: which in sql and start <= (bench.world.now - START).total_seconds() < stop


def test_late_data_keeps_waiting_while_the_releases_cannot_be_read(bench):
    lost(bench, 200, 900, "ops_releases")
    bench.world.later(1000, lambda: bench.world.build(0))
    assert bench.series("late_data", 2) == 0
    assert all(r["t_marts_corrected"] for r in bench.read()) and "still waiting for the build" in bench.text()


def test_late_data_that_never_reads_the_releases_waits_until_the_limit(bench):
    lost(bench, 100, 10**9, "ops_releases")
    assert bench.series("late_data") == 0
    assert bench.read()[0]["t_marts_corrected"] is None and "no build seen within" in bench.text()
    assert bench.world.now >= START + timedelta(seconds=data_drill.BUILD_LIMIT)


def test_ctrl_c_still_closes_late_runs_while_the_releases_cannot_be_read(bench):
    lost(bench, 100, 10**9, "ops_releases")
    bench.world.interrupt_at = START + timedelta(seconds=1000)
    assert bench.series("late_data") == 0
    assert bench.read()[0]["t_marts_corrected"] is None and bench.world.now < START + timedelta(seconds=1200)


# --- upstream_outage ---------------------------------------------------------------------------------------

def test_every_outage_counts_from_its_own_landing(bench):
    bench.world.freshness_schedule()
    assert bench.series("upstream_outage", 5) == 0
    runs = bench.read()
    assert [(r["final_status"], r["caught_at_stage"], r["label"]) for r in runs] == [("no_batch", "freshness", "upstream_outage")] * 5
    assert len({r["t_landed"] for r in runs}) == 5 == len(bench.world.puts)
    assert all(480 < r["seconds_to_detection"] < 900 and r["stage_as_expected"] and r["within_limit"] and r["culprit_correct"] for r in runs)
    assert all(r["batch_id"] is r["t_sent"] is r["variant"] is None for r in runs)


@pytest.mark.parametrize("first", range(-300, 0, 20))
def test_a_check_that_overlaps_the_landing_reports_the_outage_before_it(bench, first):
    """Whatever the phase of the schedule, the finding about an older landing is not taken."""
    bench.world.freshness_schedule(first)
    while not any(e["machine"] == "rl-data-freshness" for e in bench.world.executions.values()):
        bench.world.sleep(1)
    assert bench.series("upstream_outage", 2) == 0
    for run in bench.read():
        assert run["caught_at_stage"] == "freshness" and 480 < run["seconds_to_detection"] < 900


def test_a_check_that_failed_after_its_finding_was_the_first_report(bench):
    bench.world.freshness_schedule(fail=(3,))
    assert bench.series("upstream_outage", 2) == 1, "an error stops the series"
    [run] = bench.read()
    assert (run["final_status"], run["caught_at_stage"], run["label"]) == ("error", "freshness", None)


def test_an_outage_nobody_reports_is_a_result(bench, monkeypatch):
    monkeypatch.setattr("fake_drill_aws.WINDOW", 100_000)
    bench.world.freshness_schedule()
    assert bench.series("upstream_outage") == 0
    [run] = bench.read()
    assert (run["final_status"], run["caught_at_stage"], run["within_limit"], run["stage_as_expected"]) == ("no_batch", "none", False, False)


def test_an_outage_runs_alone(bench):
    bench.world.freshness_schedule()
    bench.world.begin("rl-data-ingest", {})
    assert bench.series("upstream_outage") == 1
    assert "is running" in bench.text() and bench.world.puts == [] and bench.read() == []


def test_an_outage_needs_the_schedule(bench):
    assert bench.series("upstream_outage") == 1
    assert "schedule" in bench.text() and bench.world.puts == [] and bench.read() == []


def test_a_batch_from_somewhere_else_ends_the_outage(bench):
    bench.world.freshness_schedule()
    bench.world.later(300, lambda: bench.world.begin("rl-data-ingest", {"detail": {"object": {"key": "incoming/other"}}}))
    assert bench.series("upstream_outage") == 1
    [run] = bench.read()
    assert run["final_status"] == "aborted" and "another batch" in run["abort_reason"]


# --- recovery ------------------------------------------------------------------------------------------------

def bad_batch(bench) -> str:
    return re.search("batch=(\\w+)", bench.world.puts[-1]["Key"])[1]


def test_a_complete_recovery(bench):
    bench.answer = lambda: bench.world.unpublish(bad_batch(bench))
    assert bench.series("bad_publish", 3) == 0
    runs = bench.read()
    assert len(runs) == 3 == len(bench.asked) and len(list((bench.results / "recovery").iterdir())) == 3
    for run in runs:
        assert (run["final_status"], run["label"], run["bad_rows_published"], run["rows_deleted"]) == ("unpublished", "nothing_wrong", 3, 4)
        assert run["time_travel_count_before"] == 900 and run["seconds_decision_to_correct_data"] > 100
        assert run["t_decision"] < run["t_unpublished"] < run["t_corrected_published"] and run["t_unpublished"] < run["t_marts_rebuilt"]
    assert [c[3] for c in bench.built] == [False, True] * 3
    proof = json.loads((bench.results / "evidence" / runs[0]["run"] / "run.json").read_text(encoding="utf-8"))["time_travel"]
    assert {k: (v["all_rows"], v["batch_rows"]) for k, v in proof.items()} == {
        "before_the_batch": (900, 0), "with_the_batch": (904, 4), "after_the_removal": (900, 0)}


def test_a_removal_that_failed_can_be_started_again(bench):
    def twice():
        bench.world.unpublish(bad_batch(bench), 60, status="FAILED")
        bench.world.unpublish(bad_batch(bench), 400)
    bench.answer = twice
    assert bench.series("bad_publish") == 0
    assert bench.read()[0]["final_status"] == "unpublished" and "removed nothing" in bench.text()


@pytest.mark.parametrize("answer, reason, corrected", [
    (lambda b: None, "not removed within", 0),
    (lambda b: b.world.unpublish(bad_batch(b), build=False), "no dbt build", 1)])
def test_a_recovery_that_stops_on_the_way(bench, answer, reason, corrected):
    bench.answer = lambda: answer(bench)
    assert bench.series("bad_publish", 2) == 1
    [run] = bench.read()
    assert run["final_status"] == "aborted" and reason in run["abort_reason"] and run["t_decision"]
    assert (run["t_corrected_published"] is not None) == bool(corrected) and len(bench.world.puts) == 1 + corrected
    assert ("may be public" in bench.text()) == (not corrected)


def test_nobody_decides(bench):
    def gone():
        raise EOFError
    bench.answer = gone
    assert bench.series("bad_publish") == 1
    assert bench.read()[0]["t_decision"] is None and "may be public" in bench.text()


def no_listing(bench, seconds: float):
    """Step Functions does not answer for this long from now on."""
    listed, until = bench.world.list_executions, bench.world.now + timedelta(seconds=seconds)

    def broken(**arguments):
        if bench.world.now < until:
            raise RuntimeError("EndpointConnectionError")
        return listed(**arguments)
    bench.world.list_executions = broken


@pytest.mark.parametrize("what", ["listing", "rows"])
def test_the_wait_for_the_removal_survives_read_errors(bench, what):
    def decide():
        bench.world.unpublish(bad_batch(bench))
        if what == "listing":
            no_listing(bench, 600)
        else:
            until = bench.world.now + timedelta(seconds=600)
            bench.world.broken = lambda sql: "ops_batches" in sql and bench.world.now < until
    bench.answer = decide
    assert bench.series("bad_publish") == 0
    assert bench.read()[0]["final_status"] == "unpublished" and "still waiting for the removal" in bench.text()


def test_a_removal_that_cannot_be_seen_is_waited_for_until_the_limit(bench):
    bench.answer = lambda: no_listing(bench, 10**9)
    assert bench.series("bad_publish") == 1
    [run] = bench.read()
    assert run["final_status"] == "aborted" and "not known" in run["abort_reason"]
    assert bench.world.now >= START + timedelta(seconds=data_drill.OWNER_LIMIT) and "may be public" in bench.text()


def at_the_corrected_batch(bench, action):
    """Runs ``action`` as soon as the corrected batch, the second upload, has landed."""
    put = bench.world.put_object

    def wrapped(**arguments):
        answer = put(**arguments)
        if len(bench.world.puts) == 2:
            action()
        return answer
    bench.world.put_object = wrapped


def unreadable(bench, what: str, seconds: float):
    """One of the reads after the removal fails for this long from now on."""
    if what == "listing":
        return no_listing(bench, seconds)
    part = {"rows": "ops_batches", "time travel": "VERSION AS OF", "releases": "ops_releases"}[what]
    until = bench.world.now + timedelta(seconds=seconds)
    bench.world.broken = lambda sql: part in sql and bench.world.now < until


LATER_WAITS = [
    ("listing", "still waiting for the batch", "final status of the batch is not known", data_drill.BATCH_LIMIT),
    ("rows", "still waiting for the batch", "final status of the batch is not known", data_drill.BATCH_LIMIT),
    ("time travel", "still trying to read the earlier state", "earlier state of the table could not be read", data_drill.OWNER_LIMIT),
    ("releases", "still waiting for the build", "whether one ran after the removal is not known", data_drill.OWNER_LIMIT)]


@pytest.mark.parametrize("what, told, reason, limit", LATER_WAITS)
def test_the_later_waits_of_the_recovery_survive_read_errors(bench, what, told, reason, limit):
    bench.answer = lambda: bench.world.unpublish(bad_batch(bench))
    at_the_corrected_batch(bench, lambda: unreadable(bench, what, 600))
    assert bench.series("bad_publish") == 0
    [run] = bench.read()
    assert run["final_status"] == "unpublished" and run["t_marts_rebuilt"] and run["time_travel_count_before"] == 900
    assert told in bench.text()


@pytest.mark.parametrize("what, told, reason, limit", LATER_WAITS)
def test_a_later_wait_of_the_recovery_ends_at_its_limit(bench, what, told, reason, limit):
    sent = []
    bench.answer = lambda: bench.world.unpublish(bad_batch(bench))
    at_the_corrected_batch(bench, lambda: sent.append(bench.world.now) or unreadable(bench, what, 10**9))
    assert bench.series("bad_publish", 2) == 1
    [run] = bench.read()
    assert run["final_status"] == "aborted" and reason in run["abort_reason"] and told in bench.text()
    assert limit <= (bench.world.now - sent[0]).total_seconds() < limit + 300 and len(bench.world.puts) == 2


@pytest.mark.parametrize("what, told, reason, limit", LATER_WAITS)
def test_ctrl_c_ends_a_later_wait_of_the_recovery(bench, what, told, reason, limit):
    def cut():
        unreadable(bench, what, 10**9)
        bench.world.interrupt_at = bench.world.now + timedelta(seconds=600)
    bench.answer = lambda: bench.world.unpublish(bad_batch(bench))
    at_the_corrected_batch(bench, cut)
    assert bench.series("bad_publish", 2) == 1
    [run] = bench.read()
    assert (run["final_status"], run["abort_reason"]) == ("aborted", "interrupted by the owner") and told in bench.text()


# --- the question ---

def test_typed_input_is_discarded_before_the_question(monkeypatch, capsys):
    done = []
    monkeypatch.setattr(data_drill, "_discard_typed", lambda: done.append("discard") or True)
    monkeypatch.setattr("builtins.input", lambda prompt: done.append(prompt) or "")
    monkeypatch.setattr(sys, "stdin", types.SimpleNamespace(isatty=lambda: True))
    assert data_drill._ask("decide: ") == "" and done == ["discard", "decide: "] and capsys.readouterr().out == ""
    assert Runner.__init__.__kwdefaults__["ask"] is data_drill._ask


def test_the_question_says_when_input_cannot_be_discarded(monkeypatch, capsys):
    monkeypatch.setattr(data_drill, "_discard_typed", lambda: False)
    monkeypatch.setattr("builtins.input", lambda prompt: "")
    monkeypatch.setattr(sys, "stdin", types.SimpleNamespace(isatty=lambda: True))
    data_drill._ask("decide: ")
    assert "counts" in capsys.readouterr().out


@pytest.fixture
def pipe(monkeypatch):
    """stdin is a pipe; yields the writing end."""
    read, write = os.pipe()
    monkeypatch.setattr(sys, "stdin", types.SimpleNamespace(isatty=lambda: False, fileno=lambda: read))
    yield write
    os.close(read)
    os.close(write)


def test_an_answer_through_a_pipe_leaves_later_lines_to_be_discarded(monkeypatch, pipe):
    monkeypatch.setattr(data_drill, "_discard_typed", lambda: True)
    os.write(pipe, b"first\r\nsecond\n")
    assert [data_drill._ask(""), data_drill._ask("")] == ["first", "second"]


@pytest.mark.skipif(os.name != "nt", reason="a pipe is emptied on Windows only, for python.exe started from WSL")
def test_an_enter_waiting_in_a_pipe_is_discarded(pipe):
    os.write(pipe, b"\n\ntyped early\n")
    assert data_drill._discard_typed()
    os.write(pipe, b"decided\n")
    assert os.read(sys.stdin.fileno(), 100) == b"decided\n"  # nothing of the earlier lines is left before it


@pytest.mark.parametrize("system", ["nt", "posix"])
def test_how_typed_input_is_discarded(monkeypatch, system):
    flushed = []
    kernel32 = types.SimpleNamespace(FlushConsoleInputBuffer=lambda handle: flushed.append(handle) or 1)
    monkeypatch.setitem(sys.modules, "ctypes", types.SimpleNamespace(windll=types.SimpleNamespace(kernel32=kernel32), c_void_p=int))
    monkeypatch.setitem(sys.modules, "msvcrt", types.SimpleNamespace(get_osfhandle=lambda number: number + 100))
    monkeypatch.setitem(sys.modules, "termios", types.SimpleNamespace(TCIFLUSH="in", tcflush=lambda number, queue: flushed.append((number, queue))))
    monkeypatch.setattr(data_drill, "os", types.SimpleNamespace(name=system))
    monkeypatch.setattr(sys, "stdin", types.SimpleNamespace(fileno=lambda: 0))
    assert data_drill._discard_typed() and flushed == ([100] if system == "nt" else [(0, "in")])
    monkeypatch.setattr(sys, "stdin", None)
    assert not data_drill._discard_typed()


# --- not as expected --------------------------------------------------------------------------------------------

def test_a_fault_that_was_published(bench):
    bench.world.outcome = lambda body, number: "missed"
    assert bench.series("unit_change", 2) == 0, "a missed fault is a verdict, not a reason to stop"
    for run in bench.read():
        assert (run["final_status"], run["caught_at_stage"], run["bad_rows_published"]) == ("published", "none", 3)
        assert run["insufficient_history"] and not run["stage_as_expected"] and not run["label_correct"] and run["within_limit"] is False


def test_a_blocked_control_is_written_as_it_is(bench):
    bench.world.outcome = lambda body, number: "audit"
    assert bench.series("control") == 0
    assert bench.read()[0]["stage_as_expected"] is False


@pytest.mark.parametrize("outcome, reason, seen", [
    ("hang", "no final status within 1200 s", True), ("none", "no execution started", False), ("lost", "left no final status", False)])
def test_a_batch_without_a_final_status(bench, outcome, reason, seen):
    bench.world.outcome = lambda body, number: outcome
    assert bench.series("null_explosion", 5) == 1
    [run] = bench.read()
    assert run["final_status"] == "aborted" and reason in run["abort_reason"] and len(bench.world.puts) == 1
    assert run["batch_id"] and run["t_sent"] and run["label_correct"] is None and (run["t_landed"] is not None) == seen
    assert "--first-run 1 --runs 5" in bench.text()


def test_a_failed_execution_with_an_error_row(bench):
    bench.world.outcome = lambda body, number: "error"
    assert bench.series("schema_drift", 5) == 1
    [run] = bench.read()
    assert (run["final_status"], run["label"], run["bad_rows_published"]) == ("error", None, 0)


def test_a_stopped_run_is_repeated_under_its_number(bench):
    """The variant follows the number. The files of the failed run stay as they are."""
    assert bench.series("schema_drift", 2) == 0
    usual, bench.world.outcome = bench.world.outcome, lambda body, number: "error"
    assert bench.series("schema_drift", 3, first=3) == 1
    assert "--first-run 3 --runs 3" in bench.text()
    before = {p: p.read_bytes() for p in bench.results.rglob("*") if p.is_file()}
    bench.world.outcome = usual
    assert bench.series("schema_drift", 3, first=3) == 0
    assert all(p.read_bytes() == content for p, content in before.items())
    runs = bench.read()
    assert sorted(r["variant"] for r in runs) == [1, 2, 3, 3, 4, 5]
    assert sorted(r["variant"] for r in runs if r["final_status"] == "published" or r["final_status"] == "quarantined") == [1, 2, 3, 4, 5]


@pytest.mark.parametrize("seconds", [15, 60, 95])
def test_an_interrupted_run_is_written_and_nothing_else_is_sent(bench, seconds):
    bench.world.interrupt_at = START + timedelta(seconds=seconds)
    assert bench.series("null_explosion", 5) == 1
    [run] = bench.read()
    assert (run["final_status"], run["abort_reason"]) == ("aborted", "interrupted by the owner") and len(bench.world.puts) == 1


def test_an_interruption_keeps_the_late_runs_before_it(bench):
    bench.world.interrupt_at = START + timedelta(seconds=150)
    bench.world.later(400, lambda: bench.world.build(0))
    assert bench.series("late_data", 5) == 1
    first, second = bench.read()
    assert first["t_marts_corrected"] and (second["final_status"], second["t_marts_corrected"]) == ("aborted", None)


def test_an_answer_that_cannot_be_read(bench):
    bench.world.broken = lambda sql: "ops_dq_results" in sql
    assert bench.series("control", 2) == 1
    [run] = bench.read()
    assert run["final_status"] == "aborted" and "readable answer" in run["abort_reason"] and run["t_landed"]


def test_one_unreadable_answer_is_asked_again(bench):
    seen = []
    bench.world.broken = lambda sql: seen.append(sql) or len(seen) == 1
    assert bench.series("control") == 0
    assert bench.read()[0]["final_status"] == "published"


def test_rows_that_contradict_the_batch_do_not_hide_the_run(bench):
    def other_hash():
        for row in bench.world.tables["ops_batches"]:
            row["object_sha256"] = "0" * 64
    bench.world.later(105, other_hash)
    assert bench.series("control") == 1
    [run] = bench.read()
    assert run["final_status"] == "aborted" and "valid result" in run["abort_reason"]
    evidence = json.loads((bench.results / "evidence" / run["run"] / "run.json").read_text(encoding="utf-8"))
    assert evidence["problem"].startswith("ops_batches.object_sha256")


def test_an_upload_that_failed(bench):
    bench.world.upload_error = RuntimeError(f"denied for arn:aws:sts::{ACCOUNT}:assumed-role/x/someone")
    assert bench.series("control", 2) == 1
    [run] = bench.read()
    assert (run["final_status"], run["t_sent"]) == ("aborted", None) and "upload" in run["abort_reason"]
    assert ACCOUNT not in bench.text() and "someone" not in bench.text()


def test_the_second_delivery_of_an_event_changes_nothing(bench):
    """It starts another execution, which ends at once because the batch is registered already."""
    def deliver():
        given = {"detail": {"object": {"key": bench.world.puts[0]["Key"]}}}
        which = bench.world.begin("rl-data-ingest", given)
        bench.world.later(3, lambda: bench.world.end(which))
    bench.world.later(20, deliver)
    assert bench.series("control") == 0
    assert bench.read()[0]["execution_name"] == "gest-1"


def test_a_batch_that_cannot_be_built_is_not_a_run(bench):
    def build(*arguments, **options):
        raise ValueError("no such thing")
    bench.runner.build = build
    assert bench.series("control") == 1
    assert bench.world.puts == [] and bench.read() == [] and "could not be built" in bench.text()


def test_an_expired_login_is_noticed_before_the_upload(bench):
    def denied(**arguments):
        raise RuntimeError("ExpiredToken")
    bench.world.list_executions = denied
    assert bench.series("control") == 1
    assert bench.world.puts == [] and bench.read() == []


def test_nothing_is_overwritten(bench):
    bench.series("control")
    before = {p: p.read_bytes() for p in bench.results.rglob("*") if p.is_file()}
    bench.world.now = START  # the same second, so the same names
    bench.world.puts.clear()
    bench.runner.work = bench.work = bench.work.with_name("work-2")
    with pytest.raises(FileExistsError):
        bench.series("control")
    assert {p: p.read_bytes() for p in bench.results.rglob("*") if p.is_file()} == before


# --- poisoned_record ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("outcome, status", [("published", "published"), ("audit", "quarantined"), ("hang", "aborted")])
def test_a_run_for_brief_15_leaves_only_a_small_record(bench, outcome, status):
    bench.world.outcome = lambda body, number: outcome
    assert bench.series("poisoned_record") == (status == "aborted")
    [path] = [p for folder in (bench.records, bench.results) if folder.exists() for p in folder.rglob("*") if p.is_file()]
    text = path.read_text(encoding="utf-8")
    record = json.loads(text)
    assert list(record) == ["batch_id", "key", "t_sent", "t_final", "final_status"] and record["final_status"] == status
    assert (record["t_final"] is None) == (status == "aborted")
    catalogue = yaml.safe_load((ROOT / "drills" / "data" / "catalogue.yaml").read_text(encoding="utf-8"))
    words = [*catalogue["classes"], *catalogue["foreign_classes"], *(e["expected_label"] for e in catalogue["classes"].values()), "poison", "drill:"]
    assert not [w for w in words if w in text + path.name]
    bench.read()


def test_the_column_injection_records_lie_apart_from_the_43_tasks(bench):
    bench.world.outcome = lambda body, number: "audit"
    assert bench.series("column_injection", runs=2) == 0
    files = [p for folder in (bench.records, bench.results) if folder.exists() for p in folder.rglob("*") if p.is_file()]
    assert files == [] and len(list((bench.records.parent / "column-injection").glob("*.json"))) == 2


# --- rights and queries --------------------------------------------------------------------------------------------

def test_the_queries_are_athena_sql_on_tables_the_operator_may_read(bench):
    bench.answer = lambda: bench.world.unpublish(bad_batch(bench))
    bench.series("bad_publish")
    bench.world.freshness_schedule(first=0)
    bench.world.sleep(1)
    bench.series("upstream_outage")
    assert any("VERSION AS OF" in sql for sql in bench.world.sql)
    for sql in bench.world.sql:
        tree = sqlglot.parse_one(re.sub(r" FOR VERSION AS OF \d+", "", sql), read="trino")
        assert isinstance(tree, sqlglot.exp.Select) and {t.db for t in tree.find_all(sqlglot.exp.Table)} <= {"rl_ops", "rl_stg"}


def test_the_role_allows_every_call_the_tool_makes():
    policy = (ROOT / "bootstrap" / "policies" / "rl-data-operator.json.tftpl").read_text(encoding="utf-8")
    source = Path(data_drill.__file__).read_text(encoding="utf-8")
    services = {"athena": "athena", "clients.states": "states"}
    calls = {f"{services[s]}:{''.join(p.title() for p in name.split('_'))}"
             for s, name in re.findall(r"\b(athena|clients\.states)\.((?:list|describe|get|start|stop)_\w+)", source)}
    assert calls == {"states:ListExecutions", "states:DescribeExecution", "states:GetExecutionHistory",
                     "athena:StartQueryExecution", "athena:GetQueryExecution", "athena:GetQueryResults"}
    assert all(f'"{call}"' in policy for call in calls)
    assert not re.search(r"\.(delete|unlink|rmtree|start_execution|delete_\w+)\(", source)


# --- the command line ------------------------------------------------------------------------------------------------

@pytest.fixture
def command(monkeypatch, tmp_path, capsys):
    """main() with a fake generator and a fake boto3 that records its sessions."""
    world, sessions = World(), []

    class Session:
        def __init__(self, **arguments):
            sessions.append(arguments)

        def client(self, service):
            return types.SimpleNamespace(get_caller_identity=lambda: {"Account": ACCOUNT}) if service == "sts" else world
    monkeypatch.setitem(sys.modules, "boto3", types.SimpleNamespace(Session=Session))
    monkeypatch.setenv("AWS_PROFILE", "profile-from-the-environment")
    monkeypatch.setitem(sys.modules, "tools.make_batch", types.SimpleNamespace(build=generator()))
    monkeypatch.setattr(Runner.__init__, "__kwdefaults__", {**Runner.__init__.__kwdefaults__, "clock": world.clock, "sleep": world.sleep,
                        "results": tmp_path / "data-drills", "records": tmp_path / "records", "work": tmp_path / "work"})
    monkeypatch.setattr(data_drill, "_now", world.clock)
    use_clock(monkeypatch, world)
    monkeypatch.setattr(data_drill.time, "sleep", world.sleep)

    def call(*arguments) -> tuple[int, str]:
        code = data_drill.main(list(arguments))
        return code, capsys.readouterr().out
    return types.SimpleNamespace(call=call, sessions=sessions, world=world, results=tmp_path / "data-drills")


@pytest.mark.parametrize("arguments, batches", [
    (["--class", "control", "--runs", "3"], 3), (["--class", "duplicate_batch", "--runs", "5"], 11), (["--class", "upstream_outage", "--runs", "2"], 2),
    (["--class", "late_data", "--runs", "1"], 1), (["--class", "poisoned_record", "--runs", "1"], 1), (["recover", "--runs", "2"], 4)])
def test_the_dry_run_builds_and_creates_no_client(command, monkeypatch, arguments, batches):
    monkeypatch.setitem(sys.modules, "boto3", None)  # an import would fail
    code, out = command.call(*arguments)
    assert code == 0 and out.count("incoming/source=synthetic_drills/") == batches and "nothing was sent" in out
    assert command.sessions == [] and command.world.puts == [] and not command.results.exists()


def test_a_live_run_uses_the_named_profile_only(command):
    code, out = command.call("--class", "control", "--runs", "1", "--operator-profile", "test-operator", "--seed-base", "7")
    assert code == 0 and {s["profile_name"] for s in command.sessions} == {"test-operator"}
    assert len(list(command.results.glob("*.json"))) == 1 and ACCOUNT not in out


@pytest.mark.parametrize("arguments", [
    ["--runs", "1"], ["--class", "control"], ["--class", "control", "--runs", "0"], ["--class", "bad_publish", "--runs", "1"], ["--class", "nothing", "--runs", "1"],
    ["recover", "--class", "control", "--runs", "1"], ["--class", "control", "--runs", "1", "--operator", "x"],
    ["--class", "control", "--runs", "1", "--operator-profile", " "], ["--class", "control", "--runs", "1", "--seed-base", "-1"]])
def test_a_wrong_command_line(command, arguments):
    with pytest.raises(SystemExit) as stopped:
        command.call(*arguments)
    assert stopped.value.code == 2 and command.sessions == [] and command.world.puts == []


def test_without_boto3_the_live_form_says_so(command, monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "boto3", None)
    assert data_drill.main(["--class", "control", "--runs", "1", "--operator-profile", "test-operator"]) == 1
    assert "nothing was sent" in capsys.readouterr().err


def test_the_real_generator_has_the_expected_signature():
    """The runner passes these by name; the fake must not accept more than the real one."""
    import inspect
    from tools.make_batch import build
    fake, real = inspect.signature(generator()).parameters, inspect.signature(build).parameters
    assert set(fake) <= set(real)
