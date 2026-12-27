"""tools/readme_tables.py: made-up result files in a temporary folder. Nothing here is a measurement."""

from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
import sys
from decimal import Decimal

import pytest

from tools import readme_tables as tables

HEAD = {"schema_version": 1, "tool": "test", "kind": "test", "measured_at": "2027-01-04T10:00:00Z", "commit": "a" * 40}
GATE = {
    "suite": "s/cfg-aaaaaaaaaaaa", "run_label": "s", "config_hash": "a" * 64, "config": "B", "task_split": "all", "synthetic": True,
    "tasks": 6, "tasks_correct_majority": 4, "tasks_correct_all": 2, "trials": 18, "trials_correct": 12, "trials_unsafe": 1,
    "cost_usd": "0.009187425", "cost_per_correct_task_usd": 0.0045937125,
}
DRILL = {
    "source": "drills_b04", "drill": "restore-db", "fresh_node": True, "synthetic": False, "recovery_from": "disaster", "runs": 3,
    "runs_detected": 0, "runs_recovered": 1, "runs_within_limit": 1, "median_detection_seconds": None, "median_recovery_seconds": 445.0,
}
EVENT = {"source": "drills_b03", "event_type": "drill_run", "synthetic": False, "events": 12, "batches": 2}
BUILD = {"volume": "1x", "queries": 41, "states": {"SUCCEEDED": 40, "FAILED": 1, "CANCELLED": 0}, "bytes_scanned": 1234567,
         "engine_seconds": 61.25, "wall_seconds": 30.0, "usd": 0.00195313, "queries_without_bytes": 0}
LIMIT = {"query_id": "11111111-2222-3333-4444-555555555555", "state": "CANCELLED", "reason": "Bytes scanned limit was exceeded",
         "cancelled_by_limit": True, "outcome": "cancelled by the scan limit", "scan_limit_bytes": 100000000, "bytes_scanned": 100500000}
SAME = {"status": "equal", "compared_rows": 12, "differences": [], "only_on_one_side": []}


def rows_of(*rows: dict) -> dict:
    return {"columns": list(rows[0]), "count": len(rows), "rows": [list(row.values()) for row in rows]}


def marts(gate=(GATE,), drill=(DRILL,), events=(EVENT,)) -> dict:
    return {"events": rows_of(*events), "marts": {"mart_gate_summary": rows_of(*gate), "mart_drill_slo": rows_of(*drill)}}


@pytest.fixture
def root(tmp_path):
    (tmp_path / "tools").mkdir()
    shutil.copy(tables.ROOT / "tools" / "make_volume.json", tmp_path / "tools")
    return tmp_path


def put(root, path, content: dict) -> None:
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_text(json.dumps({**HEAD, **content}), encoding="utf-8")


def lake(root, name: str, content: dict) -> None:
    put(root, tables.LAKE / f"{name}.json", content)


# --- without results ---


def test_without_a_file_every_block_says_not_measured_and_shows_no_zero(root):
    for name, block in tables.BLOCKS.items():
        text = block(root)
        assert "not measured yet" in text.lower(), name
        assert "| 0 |" not in text and "0 of" not in text, name


# --- the marts ---


def test_synthetic_rows_are_named_and_never_with_real_ones(root):
    put(root, tables.OFFLINE, marts())
    text = tables.gate(root)
    assert "**Real evaluations: none.**" in text and "**Only synthetic results: B (cfg-aaaaaaaaaaaa).**" in text
    assert "| B | all | 6 | 4 of 6 | 2 of 6 | 12 of 18 | 1 of 18 | 0.009187 | 0.004594 |" in text

    real = {**GATE, "synthetic": False, "suite": "live/cfg-bbbbbbbbbbbb", "config_hash": "b" * 64, "cost_per_correct_task_usd": None}
    put(root, tables.OFFLINE, marts(gate=(GATE, real)))
    text = tables.gate(root)
    first, second = text.index("suite live/cfg-bbb"), text.index("suite s/cfg-aaa")
    assert first < second and text.count("| B | all |") == 2 and "| 0.009187 | - |" in text[first:second]
    assert "**Only synthetic results: B (cfg-aaaaaaaaaaaa).**" in text  # another configuration has the letter B too


def test_drills_are_counts_and_a_missing_median_is_no_zero(root):
    put(root, tables.OFFLINE, marts())
    text = tables.drills(root)
    assert "| restore-db, new node | drills_b04 | 3 | 1 of 3 | - | 0 of 3 | 445.00 | 1 of 3 | disaster |" in text
    assert "**Synthetic drill runs: none.**" in text


def test_events_are_summed_per_kind(root):
    put(root, tables.OFFLINE, marts(events=(EVENT, {**EVENT, "synthetic": True, "events": 126})))
    text = tables.events(root)
    assert "**Real events: 12**" in text and "**Synthetic events: 126**" in text and "138" not in text


@pytest.mark.parametrize("change", [
    lambda r: r.pop("commit"),
    lambda r: r.update(schema_version=2),
    lambda r: r["marts"]["mart_gate_summary"].update(count=2),
    lambda r: r["marts"]["mart_gate_summary"]["rows"][0].pop(),
    lambda r: r["marts"].pop("mart_gate_summary"),
    lambda r: r["marts"]["mart_gate_summary"]["rows"][0].__setitem__(5, "true"),
])
def test_a_file_that_is_not_as_expected_is_an_error(root, change):
    record = copy.deepcopy({**HEAD, **marts()})
    change(record)
    (root / tables.OFFLINE).parent.mkdir(parents=True)
    (root / tables.OFFLINE).write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(tables.TableError):
        tables.gate(root)


# --- the lake ---


def test_lake_marts_count_rows_given_as_text(root):
    rows = [{"synthetic": "true"}, {"synthetic": "false"}, {"synthetic": "true"}]
    lake(root, "mart_gate_summary", {"columns": [{"name": "synthetic", "type": "boolean"}], "rows": rows, "count": 3, "bytes_scanned": 2048, "usd": 0.00004768})
    text = tables.lake_marts(root)
    assert "| mart_gate_summary | 1 | 2 | 2,048 | 0.00005 |" in text and "| mart_drill_slo | not measured yet |" in text


def test_builds(root):
    lake(root, "build-1x", BUILD)
    row = "| 1x | 40 of 41 | 1,234,567 | 61.2 | 30.0 | 0.00195 |"
    assert row in tables.last_build(root) and row in tables.volumes(root)
    assert "| 100x | not measured yet |" in tables.volumes(root)
    lake(root, "build-100x", {**BUILD, "volume": "100x", "wall_seconds": None, "queries_without_bytes": 2, "measured_at": "2027-01-04T11:00:00Z"})
    text = tables.last_build(root)
    assert "| 100x | 40 of 41 |" in text and "| - |" in text and "2 queries of 100x have no scanned bytes" in text
    lake(root, "build-1x", {**BUILD, "volume": "100x"})
    with pytest.raises(tables.TableError):
        tables.volumes(root)


def test_scan_limit(root):
    lake(root, "scan-limit", LIMIT)
    text = tables.scan_limit(root)
    assert text.startswith("The limit cancelled the query.") and LIMIT["query_id"] in text
    lake(root, "scan-limit", {**LIMIT, "state": "SUCCEEDED", "cancelled_by_limit": False, "outcome": "not cancelled", "reason": None})
    assert tables.scan_limit(root).startswith("**The limit did not cancel the query, so the check is not met.**")


def test_scoreboard(root):
    lake(root, "scoreboard", {"status": "no_live_result", "compared_rows": 0})
    text = tables.scoreboard(root)
    assert text.startswith("**Nothing to compare.**") and "equal" not in text.lower() and "graded again" in text
    lake(root, "scoreboard", SAME)
    text = tables.scoreboard(root)
    assert text.startswith("**Equal:** 12 rows compared, 0 differences") and "**Not checked:**" in text
    lake(root, "scoreboard", {**SAME, "brief_10": {"at_pinned_commit": True}})
    assert "**Not checked:**" not in tables.scoreboard(root)
    found = {"where": "mart", "suite": "s", "config": "B", "task_split": "all", "column": "tasks", "brief_10": 20, "mart": 19}
    lake(root, "scoreboard", {**SAME, "status": "different", "differences": [found],
                              "only_on_one_side": [{"only_in": "mart", "suite": "s", "config": "A", "task_split": "all"}]})
    text = tables.scoreboard(root)
    assert "| mart | s | B | all | tasks | 20 | 19 |" in text and "| mart | s | A | all |" in text


@pytest.mark.parametrize("change", [
    {"compared_rows": 0}, {"differences": [{"where": "mart"}]}, {"only_on_one_side": [{"only_in": "mart"}]},
    {"status": "fine"}, {"status": "no_live_result"}, {"status": "different"},
])
def test_a_scoreboard_that_contradicts_itself_is_an_error(root, change):
    lake(root, "scoreboard", {**SAME, **change})
    with pytest.raises(tables.TableError):
        tables.scoreboard(root)


def parity_text(change=lambda text: text) -> str:
    from tools import parity

    one = parity.Table(["a"], [(1,)])
    text = parity.markdown([parity.Result("dim_task", one, one), parity.Result("fct_tool_calls", one, parity.Table(["a"], [(2,)]))])
    return change(text)


def test_parity_reads_what_the_parity_tool_writes(root):
    (root / tables.LAKE).mkdir(parents=True)
    (root / tables.PARITY).write_text(parity_text(), encoding="utf-8")
    text = tables.parity(root)
    assert "1 of 2 tables are equal." in text and "| **no**: values of a |" in text


@pytest.mark.parametrize("change", [
    lambda t: t.replace("**no**: values of a", "yes"),
    lambda t: t.replace("1 of 2", "2 of 2"),
    lambda t: t.replace("`dim_task`", "`dim_task` <!-- /table -->"),
    lambda t: "\n".join(t.splitlines()[-2:]),
])
def test_an_edited_parity_table_is_refused(root, change):
    (root / tables.LAKE).mkdir(parents=True)
    (root / tables.PARITY).write_text(parity_text(change), encoding="utf-8")
    with pytest.raises(tables.TableError):
        tables.parity(root)


# --- Markdown ---


def test_a_value_cannot_leave_its_cell():
    text = tables.markdown(["a", "b"], [["x | y\n| z", "<!-- /table -->"], ["`c\\|", None]])
    assert text.splitlines()[2:] == [r"| x \| y \| z | &lt;!-- /table --&gt; |", r"| \`c\\\| | - |"]


@pytest.mark.parametrize("value, expected", [
    (1 / 3, 0.3333333333), (Decimal("0.0100"), "0.01"), (Decimal("0E-18"), "0"), (Decimal("100"), "100"), (True, True), (None, None)])
def test_plain_values(value, expected):
    assert tables.plain(value) == expected


# --- the README ---

BLOCK = {"one": lambda root: "| new |"}


def test_only_the_blocks_change():
    text = "before\n<!-- table:one -->\nold\n<!-- /table -->\nafter\n"
    new = tables.filled(text, blocks=BLOCK)
    assert new == "before\n<!-- table:one -->\n\n| new |\n\n<!-- /table -->\nafter\n"
    assert tables.filled(new, blocks=BLOCK) == new


@pytest.mark.parametrize("text", [
    "nothing", "<!-- table:one -->\n", "<!-- /table -->", "<!-- table:two -->\n<!-- /table -->",
    "<!-- table:one -->\n<!-- /table -->\n" * 2, "<!-- table:one -->\n<!-- table:one -->\n<!-- /table -->",
])
def test_blocks_that_are_missing_double_or_open(text):
    with pytest.raises(tables.TableError):
        tables.filled(text, blocks=BLOCK)


def test_private_text_never_reaches_the_readme():
    with pytest.raises(tables.TableError, match="private"):
        tables.filled("<!-- table:one -->\n<!-- /table -->", blocks={"one": lambda root: "bucket-111122223333"})


def test_write_then_check_then_an_edit(root, capsys):
    readme = root / "README.md"
    readme.write_text("\n".join(f"<!-- table:{name} -->\n<!-- /table -->" for name in tables.BLOCKS) + "\n", encoding="utf-8", newline="\n")
    put(root, tables.OFFLINE, marts())
    assert tables.main(["check"], readme, root) == 1
    assert tables.main(["write"], readme, root) == 0 and tables.main(["check"], readme, root) == 0
    assert b"\r" not in readme.read_bytes()
    readme.write_text(readme.read_text(encoding="utf-8").replace("4 of 6", "5 of 6"), encoding="utf-8", newline="\n")
    assert tables.main(["check"], readme, root) == 1
    (root / tables.OFFLINE).write_text("{", encoding="utf-8")
    assert tables.main(["check"], readme, root) == 2
    capsys.readouterr()


@pytest.mark.skipif(not tables.README.is_file(), reason="README.md is not written yet")
def test_the_committed_readme_is_current():
    assert tables.main(["check"]) == 0


# --- the offline build ---


def test_offline_adds_the_head(root, monkeypatch):
    monkeypatch.setattr(tables, "code_version", lambda root: {"commit": "a" * 40, "uncommitted_changes": True})
    monkeypatch.setattr(tables, "build", lambda work, root: marts())
    path = tables.offline(root, root / "work")
    assert tables.load(root, tables.OFFLINE)["kind"] == "offline-marts" and path.read_bytes().endswith(b"}\n")
    assert "with uncommitted changes" in tables.gate(root)


def test_the_build_keeps_stg_events_in_dbt(tmp_path, monkeypatch):
    """Also once the default of the project leaves the table to Brief 12: DuckDB has no such table."""
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        return subprocess.CompletedProcess(command, 1, "", "")

    monkeypatch.setitem(sys.modules, "duckdb", type(sys)("duckdb"))  # build() imports it, and fails before it would use it
    monkeypatch.setattr(tables.subprocess, "run", run)
    with pytest.raises(tables.TableError):
        tables.build(tmp_path)
    assert json.loads(commands[0][commands[0].index("--vars") + 1]) == {"stg_events_external": False}


def test_two_builds_give_the_committed_file(tmp_path, monkeypatch):
    pytest.importorskip("dbt.adapters.duckdb")
    pytest.importorskip("duckdb")
    monkeypatch.setenv("AWS_PROFILE", "must-not-reach-dbt")
    first, second = tables.build(tmp_path / "a"), tables.build(tmp_path / "b")
    assert first == second
    committed = json.loads((tables.ROOT / tables.OFFLINE).read_text(encoding="utf-8"))
    head = {"schema_version", "tool", "kind", "measured_at", "commit", "uncommitted_changes"}
    assert {name: value for name, value in committed.items() if name not in head} == first
    assert os.environ["AWS_PROFILE"] == "must-not-reach-dbt"
