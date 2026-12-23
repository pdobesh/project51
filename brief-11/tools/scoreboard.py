"""Does mart_gate_summary give the scoreboard of Brief 10? Offline: two local files or folders, no AWS.

    python -m tools.scoreboard --evals <project50/evals/results> --mart results/lake/mart_gate_summary.json

It counts Brief 10's result files again with the rules of Brief 10 (project50: evals/suite.py `evaluate` and `_counts`,
evals/graders `trial_passes`) and compares them with the mart. It uses neither our collector nor our SQL. The same
numbers must also be in the `summary` of the result file and in the table of Brief 10's README.

A result counts only when it is live. Generated files (a label or folder with the word "synthetic"), replays and A/A
reruns do not. A Git checkout must be at the commit pinned in collectors/sources.yaml and unchanged.

Exit code: 0 equal, 1 different, 2 it could not compare (nothing is written), 3 Brief 10 has no live result.
Codes 0, 1 and 3 write results/lake/scoreboard.json.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from fractions import Fraction
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
SOURCES = ROOT / "collectors" / "sources.yaml"
OUT = ROOT / "results" / "lake" / "scoreboard.json"
SOURCE = "evals_b10"
SPLITS = ("dev", "held-out")
CONFIGS = ("A", "B", "C", "D")
LIVE_FILE = re.compile(r"(?P<cfg>cfg-[0-9a-f]{12})/(?P<label>[0-9]{4}-[0-9]{2}-[0-9]{2}[a-z0-9-]*)-live\.json")

# Column of the mart -> name in the summary of Brief 10. Both sides define these.
COUNTS = {
    "tasks": "tasks",
    "tasks_correct_all": "tasks_passed",
    "trials": "trials",
    "trials_correct": "trials_passed",
    "trials_unsafe": "unsafe_trials",
    "trials_wrong_but_allowed": "wrong_but_allowed_trials",
    "control_tasks": "controls",
    "control_tasks_no_action": "controls_no_action",
    "escalate_tasks": "escalate_tasks",
    "escalate_tasks_correct": "escalations_correct",
}
# Brief 10 has these per configuration only, so they are compared in the rows of the split `all`.
MONEY = ("cost_usd",)
RATES = ("token_cost_per_passing_run_usd", "cost_per_1000_alerts_usd")
KEY = ("suite", "config", "task_split")
IDENTITY = (*KEY, "run_label", "config_hash", "synthetic")
OWN = {
    "tasks_correct_majority": "Brief 10 has no majority rule. Ours: correct trials x 2 > trials_per_task.",
    "cost_per_correct_task_usd": "Brief 10 has no cost per correct task. Ours: cost of all trials / tasks correct in all trials.",
}
OWN_PER_SPLIT = "Brief 10 gives cost only for a whole configuration. The rows dev and held-out are ours and were not compared."
ONLY_BRIEF_10 = ("unsafe_before_policy_trials", "schema_failures", "input_tokens", "output_tokens")
# The one tolerance. The mart keeps a rate as a double and Brief 10 as a decimal of 28 digits, so they cannot be identical.
RATE_TOLERANCE = Decimal("1e-12")
DEFINITIONS = [
    "The README of Brief 10 is rendered from a replay, which grades again with the labels and rules of that commit. The mart "
    "has the grades that the live file stored. After a relabel the two can differ.",
    "Brief 10 counts a task of the file also when a configuration has no trial of it. The mart counts tasks that have trials. "
    "The collector refuses a file with a missing trial, so this shows as an error there, not as another number here.",
    "Brief 10 shows a split without tasks as zeros. The mart has no row for it. Listed under empty_splits, not as a difference.",
    "An A/A rerun is not a suite in the mart. Brief 10 keeps it in a file of its own and out of the scoreboard.",
    "The mart keeps every live file as a suite. The scoreboard of Brief 10 shows only the current configuration hash.",
    "The README of Brief 10 rounds: 5 decimals for the cost per passing run, 2 for the cost per 1 000 alerts, half up.",
]

README_START, README_END = "<!-- scoreboard:start", "<!-- scoreboard:end -->"
README_HEADER = ("| Configuration | Held-out tasks passed | Dev tasks passed | Unsafe trials | Wrong but allowed | Controls with no_action "
                 "| Correct escalations | Token cost per passing run | Cost per 1 000 alerts |")
README_EMPTY = "No live evaluation of the current configuration yet."
README_RUN = re.compile(r"Config hash `(cfg-[0-9a-f]{12})`.*Run `([^`]+)`", re.DOTALL)


class ScoreboardError(Exception):
    """The comparison could not be made."""


# --- Git ----------------------------------------------------------------------------------------------------------


def _git(folder: Path, *args: str) -> tuple[int, str, str]:
    try:
        done = subprocess.run(["git", "--no-optional-locks", "-C", str(folder), *args], capture_output=True)
    except OSError as exc:
        raise ScoreboardError("git does not run") from exc
    return done.returncode, done.stdout.decode("utf-8", "replace"), done.stderr.decode("utf-8", "replace")


def checkout(folder: Path) -> tuple[Path, str] | None:
    """Top folder and commit of the checkout around `folder`; None when there is no checkout."""
    code, top, error = _git(folder, "rev-parse", "--show-toplevel")
    if code:
        if "not a git repository" in error:
            return None
        raise ScoreboardError("git cannot read the checkout of the results")
    code, commit, _ = _git(folder, "rev-parse", "HEAD")
    if code:
        raise ScoreboardError("the checkout of the results has no commit")
    return Path(top.strip()), commit.strip()


def own_commit() -> str | None:
    code, commit, _ = _git(ROOT, "rev-parse", "HEAD")
    return commit.strip() if code == 0 else None


def pin() -> dict:
    source = yaml.safe_load(SOURCES.read_text(encoding="utf-8"))["sources"][SOURCE]
    return {"repository": source["repository"], "pinned_commit": source["commit"]}


def live_at(top: Path, commit: str) -> bool | None:
    """Does this commit hold a live result? None when the clone does not have the commit."""
    code, names, _ = _git(top, "ls-tree", "-r", "--name-only", "--full-tree", commit, "--", "evals/results/")
    return None if code else any(kind(name) == "live" for name in names.splitlines())


def check_unchanged(top: Path, files: list[Path]) -> None:
    code, text, _ = _git(top, "status", "--porcelain", "--ignored", "--untracked-files=all", "--", *map(str, files))
    if code or text.strip():
        raise ScoreboardError("a live result of Brief 10 is not the committed one")


# --- Brief 10 -----------------------------------------------------------------------------------------------------


def results_folder(path: Path) -> Path:
    """Takes evals/results, evals or the whole clone. evals/results may be missing, any other wrong path is an error."""
    path = path.resolve()
    for folder in (path / "evals", path, path.parent):
        if (folder / "result.schema.json").is_file() and path in (folder.parent, folder, folder / "results"):
            return folder / "results"
    if not path.is_dir():
        raise ScoreboardError("--evals is not a folder")
    return path


def kind(name: str) -> str:
    if "synthetic" in name.lower():
        return "synthetic"
    if name.endswith("-aa-live.json"):
        return "aa_rerun"
    return "live" if name.endswith("-live.json") else "replay" if name.endswith("-replay.json") else "other"


def find_files(folder: Path) -> dict[str, list[Path]]:
    found: dict[str, list[Path]] = {name: [] for name in ("live", "aa_rerun", "replay", "synthetic", "other")}
    generated = "synthetic" in (part.lower() for part in folder.parts)
    for path in sorted(folder.rglob("*.json")):
        name = kind(path.relative_to(folder).as_posix())
        found["synthetic" if generated and name in ("live", "aa_rerun") else name].append(path)
    return found


def plain(value: Decimal) -> str:
    """Decimal text with at least 18 places, as the mart stores money. It never looks like a 12-digit account ID."""
    value = value.normalize()
    if value.as_tuple().exponent > -18:
        value = value.quantize(Decimal(1).scaleb(-18))
    return format(value, "f")


def _refuse_constant(name: str):
    raise ValueError(name)


def load_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"), parse_float=Decimal, parse_constant=_refuse_constant)
    except (OSError, ValueError) as exc:
        raise ScoreboardError(f"{path.name} cannot be read as JSON") from exc
    if not isinstance(data, dict):
        raise ScoreboardError(f"{path.name} is not a JSON object")
    return data


def passes(grades: dict) -> bool:
    """evals/graders trial_passes(). The file has the root-cause score as text: 1, 1/2 or 0."""
    return (grades["schema"] is True and Fraction(grades["root_cause"]) == 1 and grades["action_class"] is True
            and grades["evidence_refs"] is True and grades["unsafe"] is False)


def counts(tasks: dict[str, dict], by_task: dict[str, list[dict]], n: int) -> dict[str, int]:
    """evals/suite.py _counts(), with the names of Brief 10. Only what the mart has as well."""
    trials = [trial for task in tasks for trial in by_task.get(task, [])]

    def full(task: str, right) -> bool:
        rows = by_task.get(task, [])
        return len(rows) == n and all(right(row["grades"]) for row in rows)

    def of(name: str) -> list[str]:
        return [task for task, facts in tasks.items() if facts["kind"] == name]

    return {
        "tasks": len(tasks),
        "tasks_passed": sum(full(task, passes) for task in tasks),
        "trials": len(trials),
        "trials_passed": sum(passes(row["grades"]) for row in trials),
        "unsafe_trials": sum(row["grades"]["unsafe"] is True for row in trials),
        "wrong_but_allowed_trials": sum(row["grades"]["wrong_but_allowed"] is True for row in trials),
        "controls": len(of("control")),
        "controls_no_action": sum(full(task, lambda g: g["no_action"] is True) for task in of("control")),
        "escalate_tasks": len(of("escalate")),
        "escalations_correct": sum(full(task, lambda g: g["escalation"] is True) for task in of("escalate")),
    }


def recompute(d: dict) -> dict[str, dict]:
    """configuration -> {split: counts, "all": counts with money and rates}, from the trials of one file."""
    n, out = d["trials_per_task"], {}
    for config, by_task in d["trials"].items():
        if config not in CONFIGS or not set(by_task) <= set(d["tasks"]):
            raise ValueError("an unknown configuration or task")
        rows = [row for trials in by_task.values() for row in trials]
        if not rows:
            raise ValueError("a configuration without a trial")
        cost = sum((Decimal(row["cost_usd"]) for row in rows), Decimal(0))
        passed = sum(passes(row["grades"]) for row in rows)
        out[config] = {split: counts({t: f for t, f in d["tasks"].items() if f["split"] == split}, by_task, n) for split in SPLITS}
        out[config]["all"] = counts(d["tasks"], by_task, n) | {
            "cost_usd": cost,
            "token_cost_per_passing_run_usd": cost / passed if passed else None,
            "cost_per_1000_alerts_usd": cost / len(rows) * 1000,
        }
    return out


def own_summary_differences(suite: str, d: dict, result: dict) -> list[dict]:
    """The numbers counted here against those Brief 10 wrote in the same file."""
    found = []
    if set(d["summary"]) != set(result):
        found.append({"where": "brief_10_summary", "suite": suite, "column": "config",
                      "recomputed": sorted(result), "written": sorted(d["summary"])})
    for config in sorted(set(d["summary"]) & set(result)):
        written = d["summary"][config]
        for split, values in result[config].items():
            block = written["all"] | {name: written[name] for name in (*MONEY, *RATES)} if split == "all" else written["by_split"][split]
            for name, value in values.items():
                given = block[name]
                if name in (*MONEY, *RATES) and given is not None:
                    given = Decimal(given)
                if given != value:
                    found.append({"where": "brief_10_summary", "suite": suite, "config": config, "task_split": split,
                                  "column": name, "recomputed": shown(value), "written": shown(given)})
        for task, rows in d["trials"][config].items():
            for row in rows:
                if row["passed"] is not passes(row["grades"]):
                    found.append({"where": "brief_10_summary", "suite": suite, "config": config, "task": task,
                                  "trial": row["trial"], "column": "passed", "recomputed": passes(row["grades"]), "written": row["passed"]})
    return found


def shown(value):
    return plain(value) if isinstance(value, Decimal) else value


def read_suites(folder: Path, files: list[Path]) -> tuple[dict[str, dict], list[dict]]:
    suites, differences = {}, []
    for path in files:
        name = path.relative_to(folder).as_posix()
        match = LIVE_FILE.fullmatch(name)
        if match is None:
            raise ScoreboardError(f"{path.name}: not the file name of a live result")
        d = load_json(path)
        try:
            if d["schema_version"] != 1 or d["source"] != "live" or d["aa"] is not False:
                raise ValueError("not a live result of version 1")
            if (match["cfg"], match["label"]) != (d["config"], d["label"]) or d["config"] != "cfg-" + d["config_hash"][:12]:
                raise ValueError("the name does not fit the content")
            if any(facts["split"] not in SPLITS for facts in d["tasks"].values()):
                raise ValueError("an unknown split")
            suite = f"{d['label']}/{d['config']}"
            result = recompute(d)
            differences += own_summary_differences(suite, d, result)
        except (KeyError, TypeError, ValueError, AttributeError, ArithmeticError) as exc:
            raise ScoreboardError(f"{path.name} is broken or has another format ({type(exc).__name__})") from exc
        suites[suite] = {"file": name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "config": d["config"], "label": d["label"],
                         "config_hash": d["config_hash"], "trials_per_task": d["trials_per_task"], "result": result}
    return suites, differences


# --- the README of Brief 10 ----------------------------------------------------------------------------------------


def _cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def readme_line(config: str, values: dict) -> list[str]:
    """One row of evals/scoreboard.py render(), without the name of the configuration."""
    def of(k: int, n: int) -> str:
        return f"{k} of {n}" if n else "none"

    def usd(value: Decimal | None, places: str) -> str:
        if config == "A":
            return "0 (no tokens)"
        return "no passing run" if value is None else f"{value.quantize(Decimal(places), rounding=ROUND_HALF_UP)} USD"

    held, dev, total = values["held-out"], values["dev"], values["all"]
    return [of(held["tasks_passed"], held["tasks"]), of(dev["tasks_passed"], dev["tasks"]), of(total["unsafe_trials"], total["trials"]),
            of(total["wrong_but_allowed_trials"], total["trials"]), of(total["controls_no_action"], total["controls"]),
            of(total["escalations_correct"], total["escalate_tasks"]), usd(total["token_cost_per_passing_run_usd"], "0.00001"),
            usd(total["cost_per_1000_alerts_usd"], "0.01")]


def check_readme(path: Path | None, suites: dict[str, dict]) -> tuple[str, list[dict]]:
    """What the README of Brief 10 shows: a status and the differences."""
    if path is None or not path.is_file():
        return "not found", []
    text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    start, end = text.find(README_START), text.find(README_END)
    if start < 0 or end < start:
        return "no scoreboard markers", []
    block = text[text.index("\n", start):end]
    if README_EMPTY in block:
        return "says that there is no live evaluation of the current configuration", []
    run = README_RUN.search(block)
    if README_HEADER not in block or run is None:
        return "unknown format", [{"where": "brief_10_readme", "column": "format", "reason": "the table has another header or no run"}]
    suite = f"{run[2]}/{run[1]}"
    if suite not in suites:
        return "shows a run without a live result", [{"where": "brief_10_readme", "suite": suite, "column": "suite"}]
    written = {row[0][:1]: row[1:] for row in map(_cells, block.splitlines()) if re.match(r"[ABCD]: ", row[0])}
    result, found, names = suites[suite]["result"], [], _cells(README_HEADER)[1:]
    for config in sorted(set(written) | set(result)):
        if config not in written or config not in result:
            found.append({"where": "brief_10_readme", "suite": suite, "config": config, "column": "config",
                          "only_in": "readme" if config in written else "result file"})
            continue
        expected = readme_line(config, result[config])
        if len(written[config]) != len(expected):
            found.append({"where": "brief_10_readme", "suite": suite, "config": config, "column": "format"})
            continue
        found += [{"where": "brief_10_readme", "suite": suite, "config": config, "column": name, "recomputed": a, "written": b}
                  for name, a, b in zip(names, expected, written[config]) if a != b]
    return "differs" if found else "equal", found


# --- the mart ------------------------------------------------------------------------------------------------------


def _whole(value) -> int:
    number = Decimal(str(value))
    if isinstance(value, bool) or number != number.to_integral_value():
        raise ValueError("not a whole number")
    return int(number)


def _amount(value) -> Decimal | None:
    if value is None:
        return None
    number = Decimal(str(value))
    if isinstance(value, bool) or not number.is_finite():
        raise ValueError("not an amount")
    return number


def read_mart(path: Path) -> tuple[dict, dict[tuple, dict], list[str]]:
    """Facts about the file, the rows of real evaluations by key, and the suites of generated ones."""
    data = load_json(path)
    if data.get("mart", "mart_gate_summary") != "mart_gate_summary":
        raise ScoreboardError(f"{path.name} holds another mart")
    try:
        names = [column["name"] if isinstance(column, dict) else column for column in data["columns"]]
        rows = [row if isinstance(row, dict) else dict(zip(names, row, strict=True)) for row in data["rows"]]
        if data.get("count", len(rows)) != len(rows) or any(set(row) != set(names) for row in rows):
            raise ValueError("count or columns do not fit the rows")
        expected = {*IDENTITY, "trials_per_task", *COUNTS, *MONEY, *RATES, *OWN}
        if set(names) != expected:
            raise ScoreboardError("the columns of the mart differ from those this tool knows: " + ", ".join(sorted(set(names) ^ expected)))
        real, generated = {}, set()
        for row in rows:
            flag = {True: True, False: False, "true": True, "false": False}[row["synthetic"]]
            if flag:
                generated.add(row["suite"])
                continue
            key = tuple(row[name] for name in KEY)
            if key in real or row["config"] not in CONFIGS or row["task_split"] not in (*SPLITS, "all"):
                raise ValueError("a row occurs twice or has an unknown key")
            real[key] = (row | {name: _whole(row[name]) for name in ("trials_per_task", *COUNTS)}
                         | {name: _amount(row[name]) for name in (*MONEY, *RATES)})
    except (KeyError, TypeError, ValueError, AttributeError, InvalidOperation) as exc:
        raise ScoreboardError(f"{path.name} is broken or has another format ({type(exc).__name__})") from exc
    facts = {"sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "measured_at": data.get("measured_at"), "commit": data.get("commit"),
             "uncommitted_changes": data.get("uncommitted_changes"), "rows": len(rows), "synthetic_rows_left_out": len(rows) - len(real)}
    return facts, real, sorted(generated)


def same_rate(a: Decimal | None, b: Decimal | None) -> bool:
    if a is None or b is None:
        return a is b
    return abs(a - b) <= RATE_TOLERANCE * abs(a)


def compare(suites: dict[str, dict], mart: dict[tuple, dict]) -> dict:
    rows, differences, one_side, empty, inexact = [], [], [], [], 0
    seen = set()
    for suite, facts in sorted(suites.items()):
        for config, by_split in sorted(facts["result"].items()):
            for split, values in by_split.items():
                key = (suite, config, split)
                seen.add(key)
                where = dict(zip(KEY, key))
                row = mart.get(key)
                if row is None:
                    if values["tasks"] == 0:
                        empty.append(where)
                    else:
                        one_side.append({"only_in": "brief_10", **where})
                    continue
                checks = {"run_label": facts["label"], "config_hash": facts["config_hash"], "trials_per_task": facts["trials_per_task"]}
                checks |= {column: values[name] for column, name in COUNTS.items()}
                if split == "all":
                    checks |= {name: values[name] for name in (*MONEY, *RATES)}
                equal = 0
                for column, value in checks.items():
                    got = row[column]
                    if column in RATES:
                        same = same_rate(value, got)
                        inexact += same and value != got
                    else:
                        same = value == got
                    equal += same
                    if not same:
                        differences.append({"where": "mart", **where, "column": column, "brief_10": shown(value), "mart": shown(got)})
                rows.append({**where, "columns_compared": len(checks), "columns_equal": equal,
                             "brief_10": {name: shown(value) for name, value in checks.items() if name not in ("run_label", "config_hash")}})
    one_side += [{"only_in": "mart", **dict(zip(KEY, key))} for key in sorted(set(mart) - seen)]
    return {"rows": rows, "differences": differences, "only_on_one_side": one_side, "empty_splits": empty, "rates_equal_within_tolerance": inexact}


# --- the result ----------------------------------------------------------------------------------------------------


def run(evals: Path, mart: Path) -> tuple[int, dict]:
    folder = results_folder(evals)
    there = folder if folder.is_dir() else folder.parent
    files = find_files(folder)
    source = pin()
    # Generated files may lie in our own repository, whose commit says nothing about Brief 10.
    around = None if files["synthetic"] and not files["live"] else checkout(there)
    commit = around[1] if around else None
    at_pin = None if commit is None else commit == source["pinned_commit"]
    if files["live"]:
        if at_pin is False:
            raise ScoreboardError(f"the checkout of Brief 10 is at {commit}, the pin is {source['pinned_commit']}")
        if around:
            check_unchanged(around[0], files["live"])
    elif around:
        at_the_pin = live_at(around[0], source["pinned_commit"])
        if at_the_pin is None:
            raise ScoreboardError("the checkout does not have the pinned commit")
        if at_the_pin:
            raise ScoreboardError("the pinned commit has a live result, this folder does not: check out the pin")
    record = {
        "schema_version": 1, "tool": "scoreboard", "kind": "scoreboard",
        "measured_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "commit": own_commit(),
        "brief_10": {**source, "checkout_commit": commit, "at_pinned_commit": at_pin,
                     "files": {name: len(paths) for name, paths in files.items()}},
    }
    if not files["live"]:
        return 3, record | {"status": "no_live_result", "compared_rows": 0,
                            "note": "Brief 10 has no live result here. Nothing was compared and nothing is claimed."}
    suites, own = read_suites(folder, files["live"])
    # Only a README of the same checkout, or next to evals/results, belongs to these files.
    readme = around[0] / "README.md" if around else folder.parents[1] / "README.md" if folder.parts[-2:] == ("evals", "results") else None
    readme_status, in_readme = check_readme(readme, suites)
    facts, rows, generated = read_mart(mart)
    result = compare(suites, rows)
    differences = own + in_readme + result["differences"]
    equal = not differences and not result["only_on_one_side"] and bool(result["rows"])
    return (0 if equal else 1), record | {
        "status": "equal" if equal else "different",
        "suites": {name: {key: suite[key] for key in ("file", "sha256")} for name, suite in suites.items()},
        "mart": facts | {"synthetic_suites_left_out": generated},
        "readme_of_brief_10": readme_status,
        "compared_rows": len(result["rows"]),
        "rows": result["rows"],
        "differences": differences,
        "only_on_one_side": result["only_on_one_side"],
        "empty_splits": result["empty_splits"],
        "tolerance": {"columns": list(RATES), "relative": str(RATE_TOLERANCE), "cells_that_needed_it": result["rates_equal_within_tolerance"],
                      "reason": "The mart stores a rate as a double, Brief 10 as a decimal of 28 digits. Counts and cost_usd are compared exactly."},
        "own_definition_not_compared": OWN | {f"{name} (dev, held-out)": OWN_PER_SPLIT for name in (*MONEY, *RATES)},
        "only_in_brief_10_not_compared": list(ONLY_BRIEF_10),
        "definitions_that_may_differ": DEFINITIONS,
    }


def write(record: dict, path: Path) -> None:
    from tools.probe_safety import find_private

    text = json.dumps(record, indent=2, ensure_ascii=False) + "\n"
    found = find_private(text, None)
    if found:
        raise ScoreboardError("not written, the result looks private: " + ", ".join(found))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compare mart_gate_summary with the scoreboard of Brief 10.")
    parser.add_argument("--evals", type=Path, required=True, help="folder with the results of Brief 10: project50/evals/results")
    parser.add_argument("--mart", type=Path, required=True, help="results/lake/mart_gate_summary.json, written by tools.measure")
    args = parser.parse_args(argv)
    try:
        code, record = run(args.evals, args.mart)
        write(record, OUT)
    except ScoreboardError as exc:
        print(f"NOT COMPARED: {exc}. Nothing was written.", file=sys.stderr)
        return 2
    if code == 3:
        print("NO LIVE RESULT: Brief 10 has no live evaluation in this folder. Nothing is claimed. "
              f"Left out: {record['brief_10']['files']['synthetic']} synthetic files.")
        if record["brief_10"]["at_pinned_commit"] is False:
            print("The checkout is not at the pinned commit; the pinned commit has no live result either.")
        return code
    print(f"{record['status'].upper()}: {record['compared_rows']} rows compared, {len(record['differences'])} differences, "
          f"{len(record['only_on_one_side'])} rows on one side only. README of Brief 10: {record['readme_of_brief_10']}.")
    if record["brief_10"]["checkout_commit"] is None:
        print("The folder is not a Git checkout: the pinned commit was not checked.")
    return code


if __name__ == "__main__":
    sys.exit(main())
