"""The report over the rows of rl_ops.ops_actions."""

from __future__ import annotations

import json

import pytest

from triage_ops import action_report


def rows(second: int, *ends: tuple[str, str], action="unpublish_batch", **changes) -> list[dict]:
    """One run, proposed at 10:00:<second> and requested 90 seconds later. `ends`: (status, time of the row)."""
    proposal_id = f"20261223T1000{second:02d}Z-0123456789abcdef"
    row = {"proposal_id": proposal_id, "action": action, "execution_name": f"{proposal_id}-{action}", "requested_by": "owner-1",
           "proposed_at": f"2026-12-23 10:00:{second:02d}.000", "requested_at": f"2026-12-23 10:01:{second + 30:02d}.000 UTC", **changes}
    return [{**row, "status": status, "recorded_at": f"2026-12-23T{time}Z"} for status, time in (("started", "10:01:59"), *ends)]


def run(tmp_path, capsys, value) -> tuple[int, str, str]:
    file = tmp_path / "rows.json"
    file.write_text(json.dumps(value), encoding="utf-8")
    return action_report.main([str(file)]), *capsys.readouterr()


def test_every_run_has_its_own_seconds_and_no_average_is_given(tmp_path, capsys):
    code, out, _ = run(tmp_path, capsys, rows(0, ("succeeded", "10:02:00")) + rows(5, ("refused", "10:03:05")) + rows(9, ("failed", "10:04:09")))
    assert code == 0
    assert "Runs: 3 (the brief asks for 6): 1 succeeded, 1 refused, 1 failed, 0 incomplete." in out
    assert "| succeeded | 90 | 120 |" in out and "| refused | 90 | 180 |" in out and "| failed | 90 | 240 |" in out
    assert "No average is given." in out and "owner-1" not in out


def test_the_report_says_that_one_person_did_it_all(tmp_path, capsys):
    for value in ([], rows(0, ("succeeded", "10:02:00"))):
        assert "One person started, approved and checked every run, in their own lab." in run(tmp_path, capsys, value)[1]


@pytest.mark.parametrize(("value", "reason"), [
    (rows(0), "no row with an end"),
    (rows(0, ("succeeded", "10:02:00"))[1:], "no row started"),
    (rows(0, ("succeeded", "10:02:00"), ("failed", "10:02:01")), "more than one end: failed, succeeded"),
    (rows(0, ("succeeded", "10:02:00"), proposed_at="2026-12-23 11:00:00"), "its times are not in order"),
    (rows(0) + rows(0, ("succeeded", "10:02:00"), requested_at="2026-12-23 10:01:00")[1:], "disagree"),
], ids=["no_end", "no_start", "two_ends", "order", "disagree"])
def test_an_incomplete_run_is_listed_and_counts_in_no_time(tmp_path, capsys, value, reason):
    code, out, _ = run(tmp_path, capsys, value)
    assert code == 0 and "0 succeeded, 0 refused, 0 failed, 1 incomplete." in out
    assert reason in out and "| Run |" not in out


def test_a_row_written_twice_counts_once_from_the_first(tmp_path, capsys):
    _, out, _ = run(tmp_path, capsys, rows(0, ("succeeded", "10:02:10"), ("succeeded", "10:02:00")))
    assert "Runs: 1 " in out and "| succeeded | 90 | 120 |" in out


@pytest.mark.parametrize("value", [
    {}, [1], [{}], rows(0) + [{"status": "started"}], rows(0, action="release_batch"), rows(0, execution_name="canary-name"),
    rows(0, proposal_id="canary-id"), rows(0, proposed_at="canary-time"), rows(0, ("canary-status", "10:02:00")), rows(0, requested_at=None),
], ids=range(10))
def test_rows_of_another_form_are_refused_without_their_values(tmp_path, capsys, value):
    code, out, err = run(tmp_path, capsys, value)
    assert (code, out) == (1, "") and err.startswith("cannot be used: ") and "canary" not in err


def test_a_file_that_is_no_json_is_refused(tmp_path, capsys):
    (tmp_path / "x").write_text("nothing", encoding="utf-8")
    assert action_report.main([str(tmp_path / "x")]) == 1 and action_report.main([str(tmp_path / "missing")]) == 1
    assert capsys.readouterr().out == ""
