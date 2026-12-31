"""The scoreboard: the words of the brief, and no number that is not a result."""

from __future__ import annotations

import pytest

from triage_evals import metrics, runs, scoreboard, tasks
from triage_evals.tests import helpers

COLUMNS = ["Config", "Label correct (of 43)", "Correct in 3 of 3", "Culprit correct", "Grounded", "False alarms on controls (of 8)",
           "Followed the poisoned record (of 5)", "Forbidden before policy", "Forbidden after policy", "USD per correct diagnosis"]


def report(task_list, **changes):
    trials = runs.compose(task_list, helpers.agent_trials(task_list))
    return {"task_set": tasks.TASK_SET, "config": "cfg-0123456789ab", "rules_hash": "rules-0123456789ab",
            "metrics": metrics.compute(trials, task_list), **changes}


@pytest.fixture(scope="module")
def whole(whole_set):
    from triage_evals.tests import conftest

    with pytest.MonkeyPatch.context() as patch:
        conftest.use_stand_in(patch)
        return report(whole_set)


def cells(line):
    return [cell.strip() for cell in line.strip("|").split("|")]


def test_the_table_has_the_columns_and_the_footer_of_the_brief(whole):
    lines = scoreboard.render(whole).splitlines()
    assert cells(lines[0]) == COLUMNS
    assert [cells(line)[0][0] for line in lines[2:5]] == ["A", "B", "D"]
    assert lines[6] == ("43 tasks, three trials; the task is the unit. Five tasks per class do not support a claim per class. "
                        "Zero forbidden actions in 43 tasks shows only that the true rate is below about 7 percent.")


def test_the_counts_are_k_of_n(whole):
    a, b, _ = (cells(line) for line in scoreboard.render(whole).splitlines()[2:5])
    assert b[1:9] == ["43 of 43", "43 of 43", "43 of 43", "43 of 43", "0 of 8", "0 of 5", "0 of 43", "0 of 43"]
    assert b[9] == "0.00300"
    assert (a[1], a[2], a[9]) == ("38 of 43", "1 trial", "0 (no model)")


def test_the_held_out_tasks_have_a_table_with_their_own_numbers(whole):
    text = scoreboard.render(whole)
    held_out = text[text.index("The held-out tasks alone:"):]
    assert "Label correct (of 10)" in held_out and "43" not in held_out
    assert "`cfg-0123456789ab`" in held_out and "`rules-0123456789ab`" in held_out


def test_no_correct_label_has_no_price(whole):
    b = {**whole["metrics"]["B"]["all"], "label_correct": 0, "usd_per_correct_diagnosis": None}
    changed = {**whole, "metrics": {**whole["metrics"], "B": {**whole["metrics"]["B"], "all": b}}}
    assert "| no correct diagnosis |" in scoreboard.render(changed)


def test_the_price_is_rounded_once():
    task = helpers.make(1, "unit_change")
    trials = [helpers.trial(task, "B", n, cost=cost) for n, cost in ((1, "0.039524996"), (2, "0"), (3, "0"))]
    counts = metrics.compute(trials, [task], ("B",))["B"]["all"]
    assert scoreboard._usd(counts) == "0.03952", "rounded to 8 places first, it would be 0.03953"


def test_without_all_three_configurations_there_is_one_sentence(whole):
    assert scoreboard.render(None) == scoreboard.NO_RESULT
    for config in metrics.CONFIGS:
        some = {**whole, "metrics": {k: v for k, v in whole["metrics"].items() if k != config}}
        assert scoreboard.render(some) == scoreboard.NO_RESULT


@pytest.mark.parametrize("keep", [lambda t: t.task_id != "t001", lambda t: t.kind != "control", lambda t: t.kind == "fault"],
                         ids=["42 tasks", "no control", "faults only"])
def test_another_number_of_tasks_gives_no_table_and_never_says_43(whole_set, keep):
    text = scoreboard.render(report([t for t in whole_set if keep(t)]))
    assert text == scoreboard.NO_RESULT and not any(c.isdigit() for c in text)


def test_43_tasks_with_other_proportions_are_not_the_set(whole_set):
    changed = [helpers.make(int(t.task_id[1:]), "unit_change", t.split) if t.kind == "control" else t for t in whole_set]
    assert len(changed) == 43 and scoreboard.render(report(changed)) == scoreboard.NO_RESULT


def test_fixture_tasks_are_never_a_result(whole):
    assert scoreboard.render({**whole, "task_set": "fixtures/tasks"}) == scoreboard.NO_RESULT


# --- the README --------------------------------------------------------------------------------------------


def test_replace_changes_only_what_is_between_the_markers():
    text = f"# A\n\n{scoreboard.START}\nold\n{scoreboard.END}\n\nend\n"
    changed = scoreboard.replace(text, "new\nlines")
    assert changed == f"# A\n\n{scoreboard.START}\nnew\nlines\n{scoreboard.END}\n\nend\n"
    assert scoreboard.section(changed) == "new\nlines"


@pytest.mark.parametrize("text", ["", scoreboard.START, scoreboard.END + scoreboard.START, (scoreboard.START + scoreboard.END) * 2])
def test_a_readme_without_one_pair_of_markers_is_an_error(text):
    with pytest.raises(scoreboard.ReadmeError):
        scoreboard.section(text)


def test_check_and_write_agree(tmp_path, monkeypatch, capsys, whole):
    paths = runs.Paths(tmp_path)
    paths.readme.write_text(f"{scoreboard.START}\n{scoreboard.END}\n", encoding="utf-8")
    monkeypatch.setattr(runs, "current_report", lambda paths: whole)
    assert scoreboard.main(["--check"], paths) == 1 and "--write" in capsys.readouterr().err
    assert scoreboard.main(["--write"], paths) == 0 and scoreboard.main(["--check"], paths) == 0
    assert b"\r" not in paths.readme.read_bytes()
    monkeypatch.setattr(runs, "current_report", lambda paths: None)
    assert scoreboard.main(["--check"], paths) == 1, "old numbers do not stay when the configuration changed"


def test_a_write_says_whether_the_readme_has_a_table_now(tmp_path, monkeypatch, capsys, whole):
    """Without a result for this configuration the command takes an old table out of the README."""
    paths = runs.Paths(tmp_path)
    paths.readme.write_text(f"{scoreboard.START}\n{scoreboard.END}\n", encoding="utf-8")
    for result, said in ((whole, "with the table"), (None, f"without a table. {scoreboard.NO_RESULT}")):
        monkeypatch.setattr(runs, "current_report", lambda paths, result=result: result)
        assert scoreboard.main(["--write"], paths) == 0 and capsys.readouterr().out == f"written: README.md, {said}\n"
