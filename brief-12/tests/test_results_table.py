"""The results table on synthetic result files.

No drill has been run for these tests. Every result is built here, inside tmp_path, dated in the
year 2000 and with the source "synthetic_test_data", so it cannot be taken for a measurement.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from tools.data_results_table import BEGIN, COLUMNS, END, FOOTER, load_catalogue, main

ROOT = Path(__file__).resolve().parents[1]
BRIEF = (ROOT / "BRIEF.md").read_text(encoding="utf-8")
CATALOGUE = load_catalogue()
START = datetime(2000, 1, 1)
SOURCE = "synthetic_test_data"
PROSE = "# TEST README\n\nBefore.\n\n{}\n\nAfter.\n"

# What a run that goes as expected looks like: final status, stage, check, label, column.
GOOD = {
    "schema_drift": ("quarantined", "validate", None, "schema_drift", "detection_seconds"),
    "duplicate_batch": ("published", "publish", None, "duplicate_batch", "event_id"),
    "null_explosion": ("quarantined", "audit", ("completeness", "block"), "null_explosion", "run"),
    "unit_change": ("quarantined", "audit", ("distribution", "block"), "unit_change", "detection_seconds"),
    "late_data": ("published", "audit", ("timeliness", "warn"), "late_data", "occurred_at"),
    "upstream_outage": ("no_batch", "freshness", ("freshness", "warn"), "upstream_outage", "landed_at"),
    "control": ("published", "none", None, "nothing_wrong", None),
    "bad_publish": ("unpublished", "none", None, "nothing_wrong", None),
}
RECOVERY_FIELDS = ("t_decision", "t_unpublished", "t_marts_rebuilt", "t_corrected_published",
                   "rows_deleted", "time_travel_count_before", "seconds_decision_to_correct_data")
MART_FIELDS = ("t_marts_corrected", "seconds_to_mart_correction")
CLASS_FIELDS = {"bad_publish": RECOVERY_FIELDS, "late_data": MART_FIELDS}


def at(seconds: float) -> str:
    return (START + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


def check(name: str, severity: str, failing: int, metric: str = "test_metric") -> dict:
    # A freshness finding counts no rows (ops/sql/freshness_result.sql).
    return {"name": name, "severity": severity, "failing_rows": 0 if name == "freshness" else failing,
            "metric": metric, "limit": 1.0}


def make_run(cls: str, n: int = 1, detected: int = 40, **changes) -> dict:
    """A synthetic result that is valid and as expected; ``changes`` replace fields as given."""
    status, stage, failed, label, column = GOOD[cls]
    entry = CATALOGUE[cls]
    batch_id = f"{list(GOOD).index(cls):08x}{n:08x}"
    found = stage != "none"
    published = status in ("published", "unpublished")
    inserted = (0 if cls == "duplicate_batch" else 100) if published else None
    run = {
        "schema": 1, "run": f"20000101T{n:06d}Z-{cls}-{n}", "class": cls, "variant": 1, "seed": n,
        "batch_id": batch_id, "source": SOURCE, "dt": "2000-01-01",
        "key": f"incoming/source={SOURCE}/dt=2000-01-01/batch={batch_id}/events.ndjson",
        "object_sha256": batch_id * 4, "row_count": 100,
        "t_sent": at(0), "t_landed": at(0), "t_execution_start": at(1),
        "t_detected": at(detected) if found else None, "t_final": at(100),
        "final_status": status, "caught_at_stage": stage, "expected_stage": entry["expected_stage"],
        "stage_as_expected": True, "rows_inserted": inserted, "rows_existing": 100 - inserted if published else None,
        "bad_rows_published": 100 if cls == "bad_publish" else 0,
        "checks": [check(*failed, 100)] if failed else [],
        "label": label, "label_source": "runner" if published else "pipeline",
        "label_table": None, "label_column": column, "expected_label": entry["expected_label"],
        "label_correct": True, "culprit_correct": True, "insufficient_history": False,
        "limit_seconds": entry["limit_seconds"], "seconds_to_detection": detected if found else None,
        "within_limit": True, "execution_name": f"test-execution-{batch_id}",
        "snapshot_before": 1, "snapshot_after": 2, "evidence": "test-data/not-a-measurement",
    }
    if cls == "upstream_outage":
        run.update(dict.fromkeys(("variant", "seed", "batch_id", "dt", "key", "object_sha256", "row_count", "t_sent")))
    if cls == "bad_publish":
        run.update(t_decision=at(200), t_unpublished=at(260), t_marts_rebuilt=at(400), t_corrected_published=at(500),
                   rows_deleted=100, time_travel_count_before=900, seconds_decision_to_correct_data=300)
    if cls == "late_data":
        run.update(t_marts_corrected=at(1000), seconds_to_mart_correction=900)
    return {**run, **changes}


def aborted(cls: str, n: int = 1, **changes) -> dict:
    nothing = ("caught_at_stage", "stage_as_expected", "label", "label_source", "label_column", "label_correct", "culprit_correct",
               "seconds_to_detection", "within_limit", "t_detected", "t_final", "bad_rows_published",
               "rows_inserted", "rows_existing", *CLASS_FIELDS.get(cls, ()))
    return make_run(cls, n, **{**dict.fromkeys(nothing), "checks": [], "final_status": "aborted", **changes})


def blocked_control(n: int = 1, **changes) -> dict:
    return make_run("control", n, **{
        "final_status": "quarantined", "caught_at_stage": "audit", "stage_as_expected": False, "rows_inserted": None,
        "rows_existing": None, "checks": [check("distribution", "block", 100)], "t_detected": at(37),
        "seconds_to_detection": 37, "label": "unit_change", "label_source": "pipeline", "label_column": "detection_seconds",
        "label_correct": False, "culprit_correct": False, **changes})


class Table:
    """A README and a results folder of test data, both in tmp_path."""

    def __init__(self, folder: Path):
        self.results = folder / "TEST-DATA-results"
        self.readme = folder / "TEST-README.md"
        (self.results / "recovery").mkdir(parents=True)
        self.readme.write_text(PROSE.format(f"{BEGIN}\nold text\n{END}"), encoding="utf-8", newline="\n")

    def add(self, *runs: dict) -> "Table":
        for run in runs:
            folder = self.results / "recovery" if run["class"] == "bad_publish" else self.results
            (folder / f"{run['run']}.json").write_text(json.dumps(run), encoding="utf-8")
        return self

    def tool(self, *args: str) -> int:
        return main(["--readme", str(self.readme), "--results", str(self.results), *args])

    def text(self) -> str:
        return self.readme.read_text(encoding="utf-8")

    def render(self, *runs: dict) -> str:
        assert self.add(*runs).tool() == 0
        return self.text()


@pytest.fixture
def table(tmp_path, monkeypatch) -> Table:
    # Reading the YAML again for each of a hundred calls would take most of the time.
    monkeypatch.setattr("tools.data_results_table.load_catalogue", lambda: CATALOGUE)
    return Table(tmp_path)


def cells(text: str, first: str) -> list[str]:
    """The cells after the first one, of the only row whose first cell starts with ``first``."""
    rows = [[c.strip() for c in line.strip("|").split("|")] for line in text.splitlines() if line.startswith(f"| {first}")]
    assert len(rows) == 1, f"{len(rows)} rows start with {first!r}"
    return rows[0][1:]


def full_set() -> list[dict]:
    return [make_run(cls, n) for cls, entry in CATALOGUE.items() for n in range(1, entry["runs"] + 1)]


# --- the brief's words ---------------------------------------------------------------------------

def test_columns_and_footer_are_the_briefs(table):
    assert "\t".join(COLUMNS) in BRIEF.splitlines()
    assert f'Footer: "{FOOTER}"' in BRIEF.splitlines()
    text = table.render(make_run("control"))
    assert "| " + " | ".join(COLUMNS) + " |" in text and FOOTER in text


# --- no runs -------------------------------------------------------------------------------------

def test_without_results_the_table_says_so_and_shows_no_number(table):
    text = table.render()
    assert "| No runs have been recorded. |" in text
    generated = text.split(BEGIN)[1].split(END)[0]
    assert not re.search(r"\d", generated), "a digit could be read as a measurement"
    assert "–" not in generated and "Five correct runs" not in generated


def test_the_results_folder_need_not_exist_before_the_first_drill(table, tmp_path, monkeypatch):
    monkeypatch.setattr("tools.data_results_table.RESULTS", tmp_path / "missing")
    assert main(["--readme", str(table.readme)]) == 0
    assert "No runs have been recorded." in table.text()


def test_a_mistyped_results_folder_is_an_error_not_an_empty_table(table, capsys):
    before = table.text()
    assert main(["--readme", str(table.readme), "--results", str(table.results / "typo")]) == 1
    assert "typo" in capsys.readouterr().err and table.text() == before


def test_a_class_without_runs_has_a_row_without_numbers(table):
    text = table.render(make_run("schema_drift"))
    assert cells(text, "`late_data`") == ["none recorded", "", "", "", ""]
    assert "No recovery runs have been recorded." in text


# --- rates, medians, counts ------------------------------------------------------------------------

def test_a_complete_set_as_expected(table):
    text = table.render(*full_set())
    for name in ("schema_drift", "duplicate_batch", "null_explosion", "unit_change", "late_data", "upstream_outage"):
        assert cells(text, f"`{name}`") == ["5", "5 of 5", "40 (40–40), 5 of 5 runs", "0 in 5 runs", "5 of 5"], name
    assert cells(text, "`control`") == ["10", "10 of 10 accepted without a finding", "no detection in 10 runs",
                                        "0 in 10 runs", "10 of 10"]
    assert cells(text, "`bad_publish`") == ["3", "300 in 3 of 3 runs", "300 (300–300), 3 of 3 runs", "3 of 3"]
    assert "All 43 runs went as the catalogue expects." in text
    assert "false alarm" not in text and "Fewer completed runs" not in text
    assert table.tool("--check", "--require-runs") == 0


def test_the_median_carries_its_spread_and_its_number_of_runs(table):
    missed = make_run("null_explosion", 4, final_status="published", caught_at_stage="none", stage_as_expected=False,
                      checks=[], t_detected=None, seconds_to_detection=None, within_limit=False, rows_inserted=100,
                      rows_existing=0, bad_rows_published=90, label="nothing_wrong",
                      label_source="runner", label_column=None, label_correct=False, culprit_correct=False)
    text = table.render(*(make_run("null_explosion", n, detected=s) for n, s in ((1, 30), (2, 45), (3, 90))), missed)
    assert cells(text, "`null_explosion`") == ["4", "3 of 4", "45 (30–90), 3 of 4 runs", "90 in 1 of 4 runs", "3 of 4"]
    assert ("- `20000101T000004Z-null_explosion-4`: ended as `published`, caught at `none`, expected "
            "`blocked_before_publish` by `completeness`; label `nothing_wrong`, expected `null_explosion`") in text


def test_runs_below_the_plan_are_named_and_can_fail_the_check(table, capsys):
    text = table.render(make_run("schema_drift", 1), aborted("schema_drift", 2))
    assert "Fewer completed runs than planned: `schema_drift` 1 of 5, `duplicate_batch` 0 of 5" in text
    assert table.tool("--check") == 0
    assert table.tool("--check", "--require-runs") == 1
    assert "`schema_drift` 1 of 5" in capsys.readouterr().err


# --- nothing unwelcome disappears ------------------------------------------------------------------

def test_a_blocked_control_is_a_false_alarm_and_stays_in_the_count(table):
    text = table.render(*(make_run("control", n) for n in range(1, 10)), blocked_control(10))
    assert cells(text, "`control` |")[:2] == ["10", "9 of 10 accepted without a finding"]
    assert cells(text, "`control`, **false alarm** (`20000101T000010Z-control-10`)") == [
        "1 of 10", "no: blocked at `audit` by `distribution`", "37, 1 of 1 run", "0 in 1 run", "no: `unit_change`"]


def test_a_control_that_was_only_flagged_is_a_false_alarm_too(table):
    flagged = blocked_control(1, final_status="published", rows_inserted=100, rows_existing=0, label="late_data",
                              label_source="runner", label_column="occurred_at", checks=[check("timeliness", "warn", 100)])
    assert "no: flagged at `audit` by `timeliness`" in table.render(flagged)


def test_aborting_a_blocked_control_does_not_hide_it(table):
    text = table.render(aborted("control", 1, caught_at_stage="audit", checks=[check("distribution", "block", 100)]))
    assert "**false alarm** (`20000101T000001Z-control-1`)" in text


def test_missing_history_is_no_false_alarm_but_is_named(table):
    text = table.render(make_run("control", insufficient_history=True,
                                 checks=[check("distribution", "warn", 0, "insufficient_history")]))
    assert "false alarm" not in text
    assert "could warn but not block: `20000101T000001Z-control-1`." in text


def test_aborted_failed_and_mislabelled_runs_are_counted_and_listed(table):
    failed = make_run("unit_change", 3, final_status="error", caught_at_stage="none", stage_as_expected=False, checks=[],
                      t_detected=None, seconds_to_detection=None, within_limit=False, label=None, label_source=None,
                      label_column=None, label_correct=False, culprit_correct=False, bad_rows_published=None)
    mislabelled = make_run("unit_change", 4, label="null_explosion", label_correct=False, culprit_correct=False)
    text = table.render(make_run("unit_change", 1), aborted("unit_change", 2, abort_reason="TEST DATA"), failed, mislabelled)
    assert cells(text, "`unit_change`") == ["4 (1 aborted, 1 pipeline error)", "2 of 4", "40 (40–40), 2 of 4 runs",
                                            "0 in 2 runs, not known for 2 runs", "1 of 4"]
    assert "- `20000101T000002Z-unit_change-2`: aborted, no verdict" in text
    assert "- `20000101T000003Z-unit_change-3`: pipeline error" in text
    assert "- `20000101T000004Z-unit_change-4`: label `null_explosion`, expected `unit_change`" in text


@pytest.mark.parametrize("changes, remark", [
    ({"culprit_correct": False}, "label correct, but it names the column `detection_seconds`"),
    ({"t_detected": at(500), "t_final": at(600), "seconds_to_detection": 500, "within_limit": False},
     "not within the limit of 180 s"),
    ({"limit_seconds": 999}, "judged against 999 s, the catalogue now says 180 s"),
    ({"final_status": "published", "stage_as_expected": False, "rows_inserted": 100, "rows_existing": 0,
      "bad_rows_published": 100, "label_source": "runner"}, "**published although a block check failed**"),
])
def test_less_visible_failures_are_listed(table, changes, remark):
    text = table.render(make_run("unit_change", **changes))
    assert remark in text and "went as the catalogue expects" not in text


def test_a_repeated_batch_that_added_rows_is_not_as_expected(table):
    text = table.render(make_run("duplicate_batch", rows_inserted=7, rows_existing=93, bad_rows_published=7,
                                 stage_as_expected=False))
    assert cells(text, "`duplicate_batch`")[1:4:2] == ["0 of 1", "7 in 1 of 1 run"]


def test_recovery_runs_have_their_own_table(table):
    caught = make_run("bad_publish", 3, **{
        **dict.fromkeys((*RECOVERY_FIELDS, "rows_inserted", "rows_existing")), "final_status": "quarantined",
        "caught_at_stage": "audit", "t_detected": at(40), "seconds_to_detection": 40, "stage_as_expected": False,
        "checks": [check("distribution", "block", 100)], "bad_rows_published": 0, "label": "unit_change",
        "label_source": "pipeline", "label_correct": False})
    text = table.render(make_run("bad_publish", 1), aborted("bad_publish", 2), caught)
    assert cells(text, "`bad_publish`") == ["3 (1 aborted)", "100 in 1 of 2 runs, not known for 1 run",
                                            "300, 1 of 3 runs", "1 of 3"]
    assert "| No runs have been recorded. |" in text, "the class table is still empty"
    assert "ended as `quarantined`, caught at `audit`, expected `accepted`" in text


def test_the_wait_for_the_next_build_stands_under_the_table(table):
    text = table.render(make_run("late_data", 1), make_run("late_data", 2, t_marts_corrected=at(400), seconds_to_mart_correction=300),
                        make_run("late_data", 3, t_marts_corrected=None, seconds_to_mart_correction=None))
    assert "started after it: 600 (300–900), 2 of 3 runs." in text
    assert "- `20000101T000003Z-late_data-3`: closed before the next dbt build had finished" in text
    assert cells(text, "`late_data`")[1] == "3 of 3", "the build is no part of the verdict on the pipeline"


def test_without_late_data_nothing_is_said_about_the_build(table):
    assert "dbt build" not in table.render(make_run("control"))


# --- invalid files stop the tool -------------------------------------------------------------------

INVALID = [
    ("control", {"schema": 2}, "schema"),
    ("control", {"note": "TEST"}, "'note' was unexpected"),
    ("control", {"final_status": "received"}, "final_status"),
    ("control", {"abort_reason": "TEST"}, "abort_reason: does not belong"),
    ("control", {"t_final": "2000-01-01 00:01:40"}, "t_final"),
    ("control", {"dt": "2000-01-01", "t_sent": "2000-02-30T00:00:00Z"}, "day"),
    ("control", {"t_final": "1999-12-31T00:00:00Z"}, "t_final is before t_landed"),
    ("control", {"class": "duplicate_batch"}, "do not match"),
    ("control", {"bad_rows_published": None}, "bad_rows_published"),
    ("control", {"batch_id": "control-1"}, "batch_id"),
    ("control", {"source": "late_data_source"}, "source"),
    ("control", {"execution_name": "arn:aws:states:eu-north-1:111122223333:execution:x:y"}, "execution_name"),
    ("control", {"checks": [check("distribution", "block", 5)]}, "distribution reported failing rows"),
    ("control", {"checks": [check("distribution", "warn", 0, "insufficient_history")]}, "a check reports it"),
    ("control", {"caught_at_stage": "audit", "t_detected": at(40), "seconds_to_detection": 40, "stage_as_expected": False,
                 "insufficient_history": True, "checks": [check("distribution", "warn", 0, "insufficient_history")]},
     "missing history is not a finding"),
    ("schema_drift", {"stage_as_expected": False}, "stage_as_expected"),
    ("null_explosion", {"caught_at_stage": "validate"}, "stage_as_expected"),
    ("schema_drift", {"expected_stage": "accepted"}, "expected_stage"),
    ("schema_drift", {"label": "unknown"}, "label_correct"),
    ("schema_drift", {"label_source": "runner"}, "label_source"),
    ("late_data", {"label_source": "pipeline"}, "label_source"),
    ("late_data", {"label_source": None}, "label_source"),
    ("schema_drift", {"seconds_to_detection": 4}, "seconds_to_detection"),
    ("schema_drift", {"limit_seconds": 10}, "within_limit"),
    ("schema_drift", {"t_detected": None}, "t_detected"),
    ("late_data", {"label_column": "event_id"}, "culprit_correct"),
    ("unit_change", {"final_status": "published", "stage_as_expected": False, "rows_inserted": 100, "rows_existing": 0},
     "bad_rows_published is 0"),
    ("upstream_outage", {"batch_id": "0123456789abcdef"}, "batch_id"),
    ("late_data", {"t_decision": None}, "t_decision: does not belong"),
    ("late_data", {"seconds_to_mart_correction": 5}, "seconds_to_mart_correction"),
    ("late_data", {"t_marts_corrected": None}, "seconds_to_mart_correction"),
    ("late_data", {"t_marts_corrected": at(50), "seconds_to_mart_correction": 0}, "t_marts_corrected minus t_final"),
    ("late_data", {"final_status": "quarantined", "rows_inserted": None, "rows_existing": None, "stage_as_expected": False,
                   "label_source": "pipeline"}, "t_marts_corrected"),
    ("control", {"t_marts_corrected": None}, "t_marts_corrected: does not belong"),
    ("bad_publish", {"time_travel_count_before": None}, "time_travel_count_before"),
    ("bad_publish", {"seconds_decision_to_correct_data": 5}, "seconds_decision_to_correct_data"),
    ("bad_publish", {"final_status": "published"}, "final_status"),
]


def test_every_invalid_result_is_named_with_its_reason(table, capsys):
    """All cases in one folder, one call: the tool lists every bad file, not only the first."""
    good = make_run("late_data", 99)
    bad = [make_run(cls, n, **changes) for n, (cls, changes, _) in enumerate(INVALID, start=1)]
    before = table.text()
    assert table.add(good, *bad).tool() == 1
    err = capsys.readouterr().err
    reports = dict(re.findall(r"^(?:error: )?(?:recovery/)?(\S+)\.json: (.*)$", err, flags=re.M))
    assert set(reports) == {run["run"] for run in bad}
    for run, (cls, changes, message) in zip(bad, INVALID):
        assert message in reports[run["run"]], f"{cls} with {changes}: {reports[run['run']]}"
    assert table.text() == before, "a table without the invalid files must not be written"


def test_one_invalid_result_is_enough_to_stop_the_tool(table):
    before = table.text()
    assert table.add(make_run("late_data", 1), make_run("late_data", 2, label_correct=False)).tool() == 1
    assert table.text() == before


@pytest.mark.parametrize("field", ["object_sha256", "row_count", "label", "bad_rows_published"])
def test_a_missing_field_is_not_the_same_as_null(table, capsys, field):
    run = make_run("control")
    del run[field]
    assert table.add(run).tool() == 1
    assert f"'{field}' is a required property" in capsys.readouterr().err


@pytest.mark.parametrize("name, content", [
    ("20000101T000001Z-control-1.json", "{ not json"),
    ("20000101T000001Z-control-1.json", "[]"),
    ("20000101T000001Z-control-1.json", '{"limit_seconds": NaN}'),
    ("20000101T000001Z-control-1.json.old", "{}"),
    ("notes.txt", "TEST"),
    ("excluded/20000101T000001Z-control-1.json", "{}"),
])
def test_a_file_that_cannot_be_used_is_never_skipped(table, capsys, name, content):
    path = table.results / name
    path.parent.mkdir(exist_ok=True)
    path.write_text(content, encoding="utf-8")
    assert table.tool() == 1
    assert f"{name}: " in capsys.readouterr().err


def test_the_table_says_who_gave_the_labels(table):
    text = table.render(make_run("late_data"), make_run("schema_drift"), make_run("upstream_outage"), aborted("control"))
    assert "Rule labels: 2 given in the pipeline, 1 by the drill runner" in text


def test_evidence_folders_are_not_results(table):
    evidence = table.results / "evidence" / "20000101T000001Z-control-1"
    evidence.mkdir(parents=True)
    (evidence / "history.json").write_text("[]", encoding="utf-8")
    assert "No runs have been recorded." in table.render()


def test_a_recovery_run_in_the_wrong_folder(table, capsys):
    run = make_run("bad_publish")
    (table.results / f"{run['run']}.json").write_text(json.dumps(run), encoding="utf-8")
    assert table.tool() == 1
    assert "recovery/" in capsys.readouterr().err


def test_a_copied_result_does_not_count_twice(table, capsys):
    first = make_run("schema_drift", 1)
    copy = {**make_run("schema_drift", 2), "batch_id": first["batch_id"], "key": first["key"]}
    assert table.add(first, copy).tool() == 1
    assert f"{copy['run']}.json: same batch_id as {first['run']}.json" in capsys.readouterr().err


# --- the README ----------------------------------------------------------------------------------

def test_check_reports_a_stale_readme_and_writes_nothing(table, capsys):
    before = table.text()
    assert table.tool("--check") == 1
    assert "out of date" in capsys.readouterr().err and table.text() == before
    assert table.tool() == 0
    assert table.tool("--check") == 0
    assert table.add(make_run("control")).tool("--check") == 1, "a new result makes the README stale"


def test_only_the_text_between_the_markers_changes_and_line_ends_are_lf(table):
    table.render(make_run("control"))
    raw = table.readme.read_bytes()
    assert b"\r" not in raw
    before, rest = raw.decode("utf-8").split(BEGIN)
    assert PROSE.format("") == before + rest.split(END)[1]


@pytest.mark.parametrize("markers", ["", BEGIN, f"{END}\n{BEGIN}", f"{BEGIN}\n{END}\n{BEGIN}\n{END}"])
def test_a_readme_without_one_pair_of_markers_is_refused(table, capsys, markers):
    table.readme.write_text(PROSE.format(markers), encoding="utf-8")
    assert table.tool() == 1
    assert "exactly one pair of markers" in capsys.readouterr().err
