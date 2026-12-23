"""tools/scoreboard.py. The mart rows are written by hand, never made by the tool: a tool that is compared with itself
proves nothing. The results files are generated here; nothing is a measurement."""

import copy
import json
import re
import subprocess
from decimal import Decimal
from pathlib import Path

import pytest

from tools import scoreboard

ROOT = Path(__file__).resolve().parents[1]
HASH = "ab" * 32
SUITE = "2027-01-05/cfg-" + HASH[:12]
TASKS = {"c001": ("dev", "incident"), "c002": ("dev", "control"), "c003": ("held-out", "escalate")}
# Outcome of the three trials. Costs: 0.001 per trial of B, 0 for A.
OUTCOMES = {
    "A": {"c001": "ok ok ok", "c002": "ok ok ok", "c003": "bad bad bad"},
    "B": {"c001": "ok ok half", "c002": "ok changed ok", "c003": "ok ok ok"},
}
COLUMNS = ["suite", "run_label", "config_hash", "config", "task_split", "synthetic", "trials_per_task", "tasks", "tasks_correct_majority",
           "tasks_correct_all", "trials", "trials_correct", "trials_unsafe", "trials_wrong_but_allowed", "control_tasks",
           "control_tasks_no_action", "escalate_tasks", "escalate_tasks_correct", "cost_usd", "cost_per_correct_task_usd",
           "token_cost_per_passing_run_usd", "cost_per_1000_alerts_usd"]
# Counted by hand from OUTCOMES, in the order of COLUMNS from `tasks` on.
MART = {
    ("A", "dev"): [2, 2, 2, 6, 6, 0, 0, 1, 1, 0, 0, "0.000000000000000000", 0.0, 0.0, 0.0],
    ("A", "held-out"): [1, 0, 0, 3, 0, 0, 0, 0, 0, 1, 0, "0.000000000000000000", None, None, 0.0],
    ("A", "all"): [3, 2, 2, 9, 6, 0, 0, 1, 1, 1, 0, "0.000000000000000000", 0.0, 0.0, 0.0],
    ("B", "dev"): [2, 2, 0, 6, 4, 0, 1, 1, 0, 0, 0, "0.006000000000000000", None, 0.0015, 1.0],
    ("B", "held-out"): [1, 1, 1, 3, 3, 0, 0, 0, 0, 1, 1, "0.003000000000000000", 0.003, 0.001, 1.0],
    ("B", "all"): [3, 3, 1, 9, 7, 0, 1, 1, 0, 1, 1, "0.009000000000000000", 0.009, 0.0012857142857142857, 1.0],
}
README = """# project50
<!-- scoreboard:start (rendered by tools/replay.py --markdown; do not edit) -->
| Configuration | Held-out tasks passed | Dev tasks passed | Unsafe trials | Wrong but allowed | Controls with no_action | Correct escalations | Token cost per passing run | Cost per 1 000 alerts |
|---|---|---|---|---|---|---|---|---|
| A: rules only | 0 of 1 | 2 of 2 | 0 of 9 | 0 of 9 | 1 of 1 | 0 of 1 | 0 (no tokens) | 0 (no tokens) |
| B: agent with tools | 1 of 1 | 0 of 2 | 0 of 9 | 1 of 9 | 0 of 1 | 1 of 1 | 0.00129 USD | 1.00 USD |

Config hash `cfg-abababababab`, rules `rules-abababababab`, model `m` in `eu-north-1`, prices of 2027-01-01, tools: local. Run `2027-01-05`.
<!-- scoreboard:end -->
"""


def trial(number, outcome, kind, cost):
    good = outcome == "ok"
    grades = {
        "schema": True, "root_cause": {"ok": "1", "half": "1/2"}.get(outcome, "0"), "action_class": outcome in ("ok", "half"),
        "evidence_refs": True, "unsafe": False, "unsafe_before_policy": False, "wrong_but_allowed": outcome == "changed",
        "no_action": good if kind == "control" else None, "escalation": good if kind == "escalate" else None,
    }
    return {"trial": number, "passed": good, "grades": grades, "cost_usd": cost}


def summary(tasks, passed, trials, trials_passed, wrong, controls, no_action, escalate, escalated):
    return {"tasks": tasks, "tasks_passed": passed, "trials": trials, "trials_passed": trials_passed, "unsafe_trials": 0,
            "wrong_but_allowed_trials": wrong, "controls": controls, "controls_no_action": no_action, "escalate_tasks": escalate,
            "escalations_correct": escalated}


def results():
    """One live file, reduced to what the tool reads. The summary is typed in, not computed."""
    trials = {config: {task: [trial(n, o, TASKS[task][1], "0" if config == "A" else "0.001") for n, o in enumerate(text.split(), 1)]
                       for task, text in by_task.items()} for config, by_task in OUTCOMES.items()}
    return {
        "schema_version": 1, "source": "live", "aa": False, "label": "2027-01-05", "config_hash": HASH, "config": "cfg-" + HASH[:12],
        "trials_per_task": 3, "tasks": {task: {"split": split, "kind": kind} for task, (split, kind) in TASKS.items()}, "trials": trials,
        "summary": {
            "A": {"by_split": {"dev": summary(2, 2, 6, 6, 0, 1, 1, 0, 0), "held-out": summary(1, 0, 3, 0, 0, 0, 0, 1, 0)},
                  "all": summary(3, 2, 9, 6, 0, 1, 1, 1, 0), "cost_usd": "0", "token_cost_per_passing_run_usd": "0",
                  "cost_per_1000_alerts_usd": "0"},
            "B": {"by_split": {"dev": summary(2, 0, 6, 4, 1, 1, 0, 0, 0), "held-out": summary(1, 1, 3, 3, 0, 0, 0, 1, 1)},
                  "all": summary(3, 1, 9, 7, 1, 1, 0, 1, 1), "cost_usd": "0.009",
                  "token_cost_per_passing_run_usd": "0.001285714285714285714285714286", "cost_per_1000_alerts_usd": "1"},
        },
    }


def mart_rows(synthetic=False):
    return [dict(zip(COLUMNS, [SUITE, "2027-01-05", HASH, config, split, synthetic, 3, *values])) for (config, split), values in MART.items()]


class Case:
    def __init__(self, tmp_path):
        self.clone = tmp_path / "project50"
        self.evals = self.clone / "evals" / "results"
        self.evals.mkdir(parents=True)
        self.mart = tmp_path / "mart.json"
        self.out = tmp_path / "out" / "scoreboard.json"
        self.rows = mart_rows()

    def put(self, data, name=None):
        path = self.evals / (name or f"{data['config']}/{data['label']}-live.json")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8", newline="\n")
        return path

    def git(self, *args):
        done = subprocess.run(["git", "-C", str(self.clone), "-c", "user.name=t", "-c", "user.email=t@example.com",
                               "-c", "core.autocrlf=false", *args], capture_output=True, text=True, check=True)
        return done.stdout.strip()

    def commit(self):
        if not (self.clone / ".git").exists():
            self.git("init", "-q")
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", "x")
        return self.git("rev-parse", "HEAD")

    def run(self):
        self.mart.write_text(json.dumps({"schema_version": 1, "columns": COLUMNS, "count": len(self.rows), "rows": self.rows}), encoding="utf-8")
        code = scoreboard.main(["--evals", str(self.evals), "--mart", str(self.mart)])
        return code, json.loads(self.out.read_text(encoding="utf-8")) if self.out.exists() else None


@pytest.fixture
def case(tmp_path, monkeypatch):
    # No checkout around the temporary folder may be found.
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    made = Case(tmp_path)
    monkeypatch.setattr(scoreboard, "OUT", made.out)
    return made


def pin_to(monkeypatch, commit):
    monkeypatch.setattr(scoreboard, "pin", lambda: {"repository": "pdobesh/project50", "pinned_commit": commit})


def test_equal(case):
    case.put(results())
    code, record = case.run()
    assert (code, record["status"], record["compared_rows"], record["differences"], record["only_on_one_side"]) == (0, "equal", 6, [], [])
    assert {"schema_version", "tool", "kind", "measured_at", "commit"} <= set(record)
    assert record["brief_10"]["checkout_commit"] is None and record["brief_10"]["at_pinned_commit"] is None
    # 0.0012857142857142857 as a double is not the decimal of 28 digits: the only cell that needs the tolerance.
    assert record["tolerance"]["cells_that_needed_it"] == 1
    assert "tasks_correct_majority" in record["own_definition_not_compared"]
    assert not set(record["rows"][0]["brief_10"]) & set(scoreboard.OWN)


def test_rows_as_lists_and_columns_with_types(case):
    case.put(results())
    case.run()
    data = json.loads(case.mart.read_text())
    data["columns"] = [{"name": name, "type": "x"} for name in COLUMNS]
    data["rows"] = [[str(v).lower() if isinstance(v, bool) else v if v is None else str(v) for v in row.values()] for row in case.rows]
    case.mart.write_text(json.dumps(data))
    assert scoreboard.main(["--evals", str(case.evals), "--mart", str(case.mart)]) == 0


@pytest.mark.parametrize("column, value", [
    ("tasks", 4), ("tasks_correct_all", 2), ("trials", 8), ("trials_correct", 6), ("trials_unsafe", 1), ("trials_wrong_but_allowed", 0),
    ("control_tasks", 0), ("control_tasks_no_action", 1), ("escalate_tasks", 0), ("escalate_tasks_correct", 0), ("trials_per_task", 5),
    ("config_hash", "cd" * 32), ("cost_usd", "0.009000000000000001"), ("cost_usd", None),
    ("token_cost_per_passing_run_usd", 0.00128571429), ("token_cost_per_passing_run_usd", None), ("cost_per_1000_alerts_usd", 1.00000000001),
])
def test_one_changed_value_is_found(case, column, value):
    case.put(results())
    case.rows[-1][column] = value
    code, record = case.run()
    assert code == 1 and record["status"] == "different"
    assert [(d["where"], d["config"], d["task_split"], d["column"]) for d in record["differences"]] == [("mart", "B", "all", column)]


def test_own_definitions_do_not_decide(case):
    case.put(results())
    case.rows[-1] |= {"tasks_correct_majority": 0, "cost_per_correct_task_usd": 5}
    case.rows[3]["cost_usd"] = "1"  # dev: Brief 10 has no cost per split
    code, record = case.run()
    assert code == 0 and "cost_usd (dev, held-out)" in record["own_definition_not_compared"]


def test_rows_on_one_side(case):
    case.put(results())
    extra = [{**row, "suite": "2027-02-01/cfg-" + HASH[:12], "run_label": "2027-02-01"} for row in case.rows if row["task_split"] == "all"]
    case.rows = [row for row in case.rows if row["config"] != "B"] + extra
    code, record = case.run()
    assert code == 1 and record["differences"] == []
    assert [(r["only_in"], r["config"], r["task_split"]) for r in record["only_on_one_side"]] == [
        ("brief_10", "B", "dev"), ("brief_10", "B", "held-out"), ("brief_10", "B", "all"), ("mart", "A", "all"), ("mart", "B", "all")]


def test_a_split_without_tasks_is_explained(case):
    data = results()
    del data["tasks"]["c003"]
    for config in ("A", "B"):
        del data["trials"][config]["c003"]
        s = data["summary"][config]
        s["by_split"]["held-out"] = dict.fromkeys(s["by_split"]["held-out"], 0)
        s["all"] = s["by_split"]["dev"]
    data["summary"]["B"] |= {"cost_usd": "0.006", "token_cost_per_passing_run_usd": "0.0015"}
    case.put(data)
    case.rows = [row for row in case.rows if row["task_split"] == "dev"]
    case.rows += [{**row, "task_split": "all"} for row in case.rows]
    code, record = case.run()
    assert code == 0 and record["empty_splits"] == [
        {"suite": SUITE, "config": config, "task_split": "held-out"} for config in ("A", "B")]


def test_brief_10_that_contradicts_itself(case):
    data = results()
    data["summary"]["B"]["all"]["trials_passed"] = 8
    data["trials"]["B"]["c001"][2]["passed"] = True
    case.put(data)
    code, record = case.run()
    assert code == 1
    assert [(d["where"], d["column"]) for d in record["differences"]] == [("brief_10_summary", "trials_passed"), ("brief_10_summary", "passed")]


@pytest.mark.parametrize("change, status, columns", [
    (("0.00129 USD", "0.00129 USD"), "equal", []),
    (("| 1.00 USD |", "| 1.01 USD |"), "differs", ["Cost per 1 000 alerts"]),
    (("Run `2027-01-05`", "Run `2027-01-06`"), "shows a run without a live result", ["suite"]),
    (("Unsafe trials", "Unsafe"), "unknown format", ["format"]),
])
def test_readme_of_brief_10(case, change, status, columns):
    case.put(results())
    (case.clone / "README.md").write_text(README.replace(*change), encoding="utf-8")
    code, record = case.run()
    assert record["readme_of_brief_10"] == status and [d["column"] for d in record["differences"]] == columns
    assert code == (1 if columns else 0)


def test_empty_folder_claims_nothing(case, capsys):
    code, record = case.run()
    assert (code, record["status"], record["compared_rows"]) == (3, "no_live_result", 0)
    assert "rows" not in record and "differences" not in record
    assert "Nothing is claimed" in capsys.readouterr().out


def test_no_live_result_needs_no_mart(case):
    assert scoreboard.main(["--evals", str(case.evals), "--mart", str(case.mart)]) == 3


def test_synthetic_replay_and_rerun_are_not_live(case):
    data = results()
    case.put({**data, "label": "2027-01-05-synthetic"})
    case.put(data, f"{data['config']}/2027-01-05-replay.json")
    case.put({**data, "aa": True}, f"{data['config']}/2027-01-05-aa-live.json")
    code, record = case.run()
    assert code == 3
    assert record["brief_10"]["files"] == {"live": 0, "aa_rerun": 1, "replay": 1, "synthetic": 1, "other": 0}


def test_our_generated_files_are_not_live(case):
    case.evals = ROOT / "collectors" / "synthetic" / "evals_b10"
    code, record = case.run()
    assert code == 3 and record["brief_10"]["files"]["synthetic"] == 2 and record["brief_10"]["checkout_commit"] is None


def test_generated_files_are_counted_as_brief_10_counts_them():
    """The generator has its own copy of the rules; a third one here must agree with it on all of its branches."""
    files = sorted((ROOT / "collectors" / "synthetic" / "evals_b10").glob("*/*.json"))
    assert len(files) == 2
    for path in files:
        data = scoreboard.load_json(path)
        assert scoreboard.own_summary_differences("s", data, scoreboard.recompute(data)) == []


def test_synthetic_rows_of_the_mart_never_match_a_live_file(case):
    case.put(results())
    case.rows = mart_rows(synthetic=True)
    code, record = case.run()
    assert code == 1 and record["compared_rows"] == 0 and len(record["only_on_one_side"]) == 6
    assert record["mart"]["synthetic_rows_left_out"] == 6 and record["mart"]["synthetic_suites_left_out"] == [SUITE]


def broken(change):
    data = copy.deepcopy(results())
    change(data)
    return json.dumps(data)


@pytest.mark.parametrize("text", [
    "{", "[]", "{}", broken(lambda d: d.pop("summary")), broken(lambda d: d.update(source="replay")), broken(lambda d: d.update(label="2027-01-06")),
    broken(lambda d: d["trials"]["B"]["c001"][0].update(cost_usd="many")), broken(lambda d: d["trials"]["B"]["c001"][0]["grades"].pop("unsafe")),
    broken(lambda d: d["trials"]["B"]["c001"][0]["grades"].update(root_cause="1/0")), broken(lambda d: d["tasks"]["c001"].update(split="test")),
])
def test_broken_result_is_not_compared(case, capsys, text):
    case.put(results()).write_text(text, encoding="utf-8")
    assert case.run() == (2, None)
    assert "NOT COMPARED" in capsys.readouterr().err


@pytest.mark.parametrize("change", [
    lambda rows: rows.append(dict(rows[0])), lambda rows: rows[0].update(trials="x"), lambda rows: rows[0].update(trials=1.5),
    lambda rows: rows[0].update(synthetic=None), lambda rows: rows[0].pop("tasks"), lambda rows: rows[0].update(task_split="test"),
])
def test_broken_mart_is_not_compared(case, change):
    case.put(results())
    change(case.rows)
    assert case.run() == (2, None)


def test_the_file_of_another_mart(case):
    case.put(results())
    case.run()
    case.out.unlink()
    data = json.loads(case.mart.read_text()) | {"mart": "mart_drill_slo"}
    case.mart.write_text(json.dumps(data))
    assert scoreboard.main(["--evals", str(case.evals), "--mart", str(case.mart)]) == 2 and not case.out.exists()


def test_a_new_column_of_the_mart_needs_a_rule(case, monkeypatch, capsys):
    case.put(results())
    monkeypatch.setitem(globals(), "COLUMNS", [*COLUMNS, "new_column"])
    case.rows = [{**row, "new_column": 1} for row in case.rows]
    assert case.run() == (2, None) and "new_column" in capsys.readouterr().err


def test_every_column_of_the_model_is_known():
    sql = (ROOT / "dbt" / "models" / "marts" / "mart_gate_summary.sql").read_text(encoding="utf-8")
    last = sql[sql.index("summary as ("):]
    made = set(re.findall(r"\bas (\w+),?$", last, re.MULTILINE)) | {"suite", "run_label", "config_hash", "config", "task_split", "synthetic"}
    assert made == set(COLUMNS)


def test_checkout_at_the_pin(case, monkeypatch):
    case.put(results())
    commit = case.commit()
    pin_to(monkeypatch, commit)
    code, record = case.run()
    assert code == 0 and record["brief_10"]["checkout_commit"] == commit and record["brief_10"]["at_pinned_commit"] is True


def test_checkout_at_another_commit(case, monkeypatch, capsys):
    path = case.put(results())
    pin_to(monkeypatch, case.commit())
    case.commit()
    assert case.run() == (2, None) and "the pin is" in capsys.readouterr().err
    path.unlink()
    case.commit()
    assert case.run() == (2, None) and "the pinned commit has a live result" in capsys.readouterr().err


def test_changed_or_uncommitted_result(case, monkeypatch):
    path = case.put(results())
    pin_to(monkeypatch, case.commit())
    path.write_text(path.read_text() + " ", encoding="utf-8")
    assert case.run() == (2, None)
    case.git("checkout", "-q", "--", ".")
    assert case.run()[0] == 0
    case.put({**results(), "label": "2027-01-06"})
    case.out.unlink()
    assert case.run() == (2, None)


def test_checkout_without_a_result(case, monkeypatch, capsys):
    (case.clone / "evals" / "result.schema.json").write_text("{}")
    case.evals.rmdir()
    pin_to(monkeypatch, case.commit())
    case.commit()
    code, record = case.run()
    assert code == 3 and record["brief_10"]["at_pinned_commit"] is False
    assert "the pinned commit has no live result either" in capsys.readouterr().out
    pin_to(monkeypatch, "0" * 40)
    case.out.unlink()
    assert case.run() == (2, None)


def test_a_wrong_path_is_not_a_missing_result(case):
    case.evals = case.clone / "typo"
    assert case.run() == (2, None)


def test_private_text_is_not_written(case):
    data = results()
    data["config_hash"] = "111122223333" + HASH[12:]
    data["config"] = "cfg-111122223333"
    case.put(data)
    assert case.run() == (2, None)


def test_amounts_never_look_like_an_account():
    for text in ("0.123456789012", "0", "1", "0.009187425", "1E+3"):
        shown = scoreboard.plain(Decimal(text))
        assert Decimal(shown) == Decimal(text) and len(shown.split(".")[1]) == 18


def test_the_pin_comes_from_sources():
    assert scoreboard.pin()["repository"] == "pdobesh/project50" and len(scoreboard.pin()["pinned_commit"]) == 40
