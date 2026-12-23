#!/usr/bin/env python3
"""Rewrite the data drill tables in a README from the result files of the drills.

    python tools/data_results_table.py                    # rewrite README.md of this brief
    python tools/data_results_table.py --check            # exit 1 if the README is out of date
    python tools/data_results_table.py --require-runs     # exit 1 while a class has too few runs

Reads results/data-drills/*.json and results/data-drills/recovery/*.json, judges them against
drills/data/result.schema.json and drills/data/catalogue.yaml, and replaces the text between the
two marker comments. Three rules keep the table honest:

- Every result file counts. An aborted run stays in the denominator, a control that was blocked or
  flagged gets its own row, and a file this tool cannot use stops it with the file name.
- The verdict fields of a result (stage_as_expected, label_correct, within_limit) are derived again
  from the raw fields. A file that contradicts itself or the catalogue is invalid.
- Where no run has been recorded the table says so in words. It never shows a zero that could be
  read as a measurement.
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
from datetime import datetime
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]
CATALOGUE = ROOT / "drills" / "data" / "catalogue.yaml"
SCHEMA = ROOT / "drills" / "data" / "result.schema.json"
RESULTS = ROOT / "results" / "data-drills"

BEGIN = "<!-- data-drill-results:begin (tools/data_results_table.py) -->"
END = "<!-- data-drill-results:end -->"
COLUMNS = ("Class", "Runs", "Caught at the expected stage", "Median seconds to detection",
           "Bad rows published", "Rule label correct")
RECOVERY_COLUMNS = ("Recovery drill", "Runs", "Bad rows published",
                    "Median seconds from decision to correct data", "Time-travel count recorded")
FOOTER = ("Five correct runs of five show only that the true rate is above about 55 percent "
          "(one-sided, 95 percent). The catalogue shows what these injections do. It does not show "
          "that the checks catch every fault of the class.")

# caught_by in the catalogue names a stage or a check; every check runs in the audit stage.
STAGES = ("validate", "audit", "publish", "freshness")
FINAL_STATUS = {
    "blocked_before_publish": {"quarantined"},
    "detected_after_publish": {"published", "no_batch"},
    "accepted": {"published", "unpublished"},
}
# The pipeline diagnoses only what it quarantines or finds missing; the runner does the rest.
LABEL_SOURCE = {"quarantined": "pipeline", "no_batch": "pipeline", "published": "runner", "unpublished": "runner"}
RESULT_NAME = re.compile(r"^\d{8}T\d{6}Z-[a-z_]+-\d+\.json")
NOT_RESULTS = {"README.md", ".gitkeep"}
TOLERANCE_SECONDS = 1.0


class ResultError(Exception):
    pass


# --- reading and checking ------------------------------------------------------------------------

def load_catalogue(path: Path = CATALOGUE) -> dict[str, dict]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if data.get("schema") != 1 or not data.get("classes"):
        raise ResultError(f"{path.name}: not a schema 1 catalogue")
    return data["classes"]


def load_validator(path: Path = SCHEMA) -> Draft202012Validator:
    return Draft202012Validator(json.loads(path.read_text(encoding="utf-8")))


def _no_constant(name: str):
    raise ValueError(f"{name} is not a number")


def seconds_between(run: dict, start: str, end: str) -> float | None:
    if run.get(start) is None or run.get(end) is None:
        return None
    return (datetime.fromisoformat(run[end]) - datetime.fromisoformat(run[start])).total_seconds()


def failed_checks(run: dict, *severities: str) -> list[str]:
    """Names of the checks that found failing rows (a warning about missing history has none)."""
    return sorted({c["name"] for c in run["checks"] if c["severity"] in severities and c["failing_rows"] > 0})


def stage_as_expected(run: dict, entry: dict) -> bool:
    caught_at = {n if n in STAGES else "audit" for n in entry["caught_by"]} or {"none"}
    rows = entry.get("expected_rows_inserted")
    return (run["final_status"] in FINAL_STATUS[entry["expected_stage"]]
            and run["caught_at_stage"] in caught_at
            and (rows is None or run["rows_inserted"] == rows))


def within_limit(run: dict, entry: dict) -> bool | None:
    seconds = run["seconds_to_detection"]
    if seconds is None and entry["caught_by"]:
        return False if run["t_detected"] is None else None  # None: detected, but no landing time
    if seconds is None:
        seconds = seconds_between(run, "t_landed", "t_final")
    return None if seconds is None else seconds <= run["limit_seconds"]


def contradictions(run: dict, entry: dict) -> list[str]:
    """What the schema cannot express: fields that disagree with each other or with the catalogue."""
    out = []

    def same(field: str, expected) -> None:
        if run[field] != expected:
            out.append(f"{field} is {json.dumps(run[field])}, the other fields and the catalogue give {json.dumps(expected)}")

    def same_seconds(field: str, start: str, end: str) -> None:
        expected = seconds_between(run, start, end)
        if (run[field] is None) != (expected is None) or (
                expected is not None and abs(run[field] - expected) > TOLERANCE_SECONDS):
            out.append(f"{field} is {json.dumps(run[field])}, {end} minus {start} is {json.dumps(expected)}")

    same("expected_stage", entry["expected_stage"])
    same("expected_label", entry["expected_label"])
    for field in (f for f in run if f.startswith("t_")):  # the pattern lets 2026-02-30 through
        seconds_between(run, field, field)
    if any(c["metric"] == "insufficient_history" for c in run["checks"]) and run["insufficient_history"] is False:
        out.append("insufficient_history is false, but a check reports it")
    if run["final_status"] == "aborted":
        return out  # no verdicts to check

    if (run["t_detected"] is None) != (run["caught_at_stage"] == "none"):
        out.append("t_detected must be null exactly when caught_at_stage is none")
    if run["caught_at_stage"] == "none" and failed_checks(run, "block", "warn"):
        out.append(f"caught_at_stage is none, but {', '.join(failed_checks(run, 'block', 'warn'))} reported failing rows")
    if (seconds_between(run, "t_landed", "t_final") or 0) < 0:
        out.append("t_final is before t_landed")
    if run["caught_at_stage"] == "audit" and not failed_checks(run, "block", "warn"):
        out.append("caught_at_stage is audit, but no check reported failing rows (missing history is not a finding)")
    same_seconds("seconds_to_detection", "t_landed", "t_detected")
    same("stage_as_expected", stage_as_expected(run, entry))
    same("within_limit", within_limit(run, entry))
    same("label_correct", run["label"] == entry["expected_label"])
    if run["label"] is not None and run["final_status"] in LABEL_SOURCE:
        same("label_source", LABEL_SOURCE[run["final_status"]])
    culprit = entry["culprit_column"]
    if not str(culprit).startswith("<"):  # otherwise only the generator knows the column
        same("culprit_correct", run["label_column"] == culprit)

    # These batches carry faulty rows by construction, so inserted rows cannot leave zero bad ones.
    expected_rows = entry.get("expected_rows_inserted")
    faulty = entry["expected_stage"] == "blocked_before_publish" or entry.get("recovery") or expected_rows is not None
    if faulty and (run["rows_inserted"] or 0) > (expected_rows or 0) and run["bad_rows_published"] == 0:
        out.append(f"bad_rows_published is 0, but {run['rows_inserted']} rows of a faulty batch were inserted")
    if entry.get("recovery"):
        same_seconds("seconds_decision_to_correct_data", "t_decision", "t_corrected_published")
    if "t_marts_corrected" in run:  # late_data only, by the schema
        same_seconds("seconds_to_mart_correction", "t_final", "t_marts_corrected")
    return out


def explain(error) -> str:
    where = ".".join(map(str, error.absolute_path)) or "file"
    forbidden = error.validator == "not" and error.validator_value == {}
    return f"{where}: {'does not belong in this kind of run' if forbidden else error.message}"


def read_run(path: Path, catalogue: dict, validator: Draft202012Validator, recovery: bool) -> dict:
    """One valid result, or a ValueError that says what is wrong with it."""
    run = json.loads(path.read_text(encoding="utf-8"), parse_constant=_no_constant)
    errors = sorted(validator.iter_errors(run), key=lambda e: [str(p) for p in e.absolute_path])
    if errors:
        raise ValueError("; ".join(map(explain, errors)))
    if run["run"] != path.stem or run["run"].split("-")[1] != run["class"]:
        raise ValueError(f"the file name, run {run['run']!r} and class {run['class']!r} do not match")
    if run["class"] not in catalogue:
        raise ValueError(f"class {run['class']!r} is not in the catalogue")
    entry = catalogue[run["class"]]
    if bool(entry.get("recovery")) != recovery:
        raise ValueError("recovery runs, and only those, belong in the folder recovery/")
    problems = contradictions(run, entry)
    if problems:
        raise ValueError("; ".join(problems))
    return run


def load_runs(results: Path, catalogue: dict, validator: Draft202012Validator) -> list[dict]:
    """Every result, oldest first. Raises ResultError naming every file that cannot be used."""
    runs: list[dict] = []
    problems: list[str] = []
    batches: dict[str, str] = {}
    files = results.rglob("*") if results.is_dir() else ()  # no folder before the first drill
    for path in sorted(p for p in files if p.is_file()):
        name = path.relative_to(results).as_posix()
        folder = path.parent.relative_to(results).as_posix()
        if folder not in (".", "recovery"):
            # Evidence folders hold other files. A result among them would vanish from the table.
            if RESULT_NAME.match(path.name):
                problems.append(f"{name}: a result file outside data-drills/ and data-drills/recovery/")
            continue
        if path.name in NOT_RESULTS:
            continue
        if path.suffix != ".json":
            problems.append(f"{name}: not a .json file; a result is never set aside by renaming it")
            continue
        try:
            run = read_run(path, catalogue, validator, recovery=folder == "recovery")
        except ValueError as err:  # also JSONDecodeError and UnicodeDecodeError
            problems.append(f"{name}: {err}")
            continue
        if run["batch_id"] and run["final_status"] != "aborted":
            # A batch lands once, so a second result for it is a copy that would count twice.
            if run["batch_id"] in batches:
                problems.append(f"{name}: same batch_id as {batches[run['batch_id']]}")
                continue
            batches[run["batch_id"]] = name
        runs.append(run)
    if problems:
        raise ResultError("\n".join(problems))
    return runs


# --- cells ---------------------------------------------------------------------------------------

def code(text: str) -> str:
    return f"`{text}`"


def plural(n: int) -> str:
    return f"{n} run" if n == 1 else f"{n} runs"


def count(runs: list[dict], field: str) -> str:
    return f"{sum(1 for r in runs if r[field])} of {len(runs)}"


def runs_cell(runs: list[dict]) -> str:
    parts = [f"{n} {text}" for status, text in (("aborted", "aborted"), ("error", "pipeline error"))
             if (n := sum(1 for r in runs if r["final_status"] == status))]
    return str(len(runs)) + (f" ({', '.join(parts)})" if parts else "")


def number(value: float) -> str:
    return f"{value:.0f}" if value >= 10 else f"{value:.1f}"


def seconds_cell(runs: list[dict], field: str, none: str) -> str:
    values = [r[field] for r in runs if r[field] is not None]
    if not values:
        return f"{none} in {plural(len(runs))}"
    spread = f" ({number(min(values))}–{number(max(values))})" if len(values) > 1 else ""
    return f"{number(statistics.median(values))}{spread}, {len(values)} of {plural(len(runs))}"


def bad_rows_cell(runs: list[dict]) -> str:
    known = [r["bad_rows_published"] for r in runs if r["bad_rows_published"] is not None]
    parts = []
    if known:
        hit = sum(1 for n in known if n)
        parts.append(f"{sum(known)} in {f'{hit} of ' if hit else ''}{plural(len(known))}")
    if len(known) < len(runs):
        parts.append(f"not known for {plural(len(runs) - len(known))}")
    return ", ".join(parts)


def row(cells) -> str:
    return "| " + " | ".join(cells) + " |"


def header(columns: tuple[str, ...]) -> list[str]:
    return [row(columns), "|" + "---|" * len(columns)]


# --- tables --------------------------------------------------------------------------------------

def is_false_alarm(run: dict) -> bool:
    """A control that anything objected to, also when the run was aborted afterwards."""
    return run["class"] == "control" and (
        run["final_status"] == "quarantined"
        or run["caught_at_stage"] not in ("none", None)
        or run["label"] not in ("nothing_wrong", None)
        or bool(failed_checks(run, "block", "warn")))


def false_alarm_row(run: dict, controls: int) -> str:
    what = "blocked" if run["final_status"] == "quarantined" else "flagged"
    where = f" at {code(run['caught_at_stage'])}" if run["caught_at_stage"] not in ("none", None) else ""
    checks = failed_checks(run, "block", "warn")
    by = f" by {', '.join(map(code, checks))}" if checks else ""
    verdict = "yes" if run["label"] == run["expected_label"] else "no"
    return row([f"`control`, **false alarm** ({code(run['run'])})", f"1 of {controls}", f"no: {what}{where}{by}",
                seconds_cell([run], "seconds_to_detection", "no detection"), bad_rows_cell([run]),
                f"{verdict}: {code(run['label']) if run['label'] else 'no label'}"])


def remarks(run: dict, entry: dict) -> list[str]:
    """Everything about one run that a reader of the rates would want to know."""
    status, label, expected_by = run["final_status"], run["label"], entry["caught_by"]
    if status == "aborted":
        return ["aborted, no verdict"]
    if status == "error":
        return ["pipeline error"]
    out = []
    if not run["stage_as_expected"]:
        out.append(f"ended as {code(status)}, caught at {code(run['caught_at_stage'])}, expected {code(entry['expected_stage'])}"
                   + (f" by {' or '.join(map(code, expected_by))}" if expected_by else ""))
    if status in ("published", "unpublished") and failed_checks(run, "block"):
        out.append("**published although a block check failed**")
    if not run["label_correct"]:
        out.append(f"{'label ' + code(label) if label else 'no label'}, expected {code(entry['expected_label'])}")
    elif not run["culprit_correct"]:
        out.append(f"label correct, but it names the column {code(run['label_column'])}")
    if run["within_limit"] is False and (run["t_detected"] or not expected_by):
        out.append(f"not within the limit of {run['limit_seconds']:g} s")
    if status == "published" and run.get("t_marts_corrected", "") is None:
        out.append("closed before the next dbt build had finished")
    if run["limit_seconds"] != entry["limit_seconds"]:
        out.append(f"judged against {run['limit_seconds']:g} s, the catalogue now says {entry['limit_seconds']:g} s")
    return out


def missing_runs(runs: list[dict], catalogue: dict) -> list[str]:
    """Classes below the planned number of runs. An aborted run does not count here."""
    done = {name: sum(1 for r in runs if r["class"] == name and r["final_status"] != "aborted") for name in catalogue}
    return [f"{code(name)} {done[name]} of {entry['runs']}" for name, entry in catalogue.items() if done[name] < entry["runs"]]


def class_table(runs: list[dict], catalogue: dict) -> list[str]:
    lines = header(COLUMNS)
    if not runs:
        return lines + [row(["No runs have been recorded."] + [""] * (len(COLUMNS) - 1))]
    for name, entry in catalogue.items():
        if entry.get("recovery"):
            continue
        mine = [r for r in runs if r["class"] == name]
        if not mine:
            lines.append(row([code(name), "none recorded"] + [""] * (len(COLUMNS) - 2)))
            continue
        lines.append(row([code(name), runs_cell(mine),
                          count(mine, "stage_as_expected") + (" accepted without a finding" if not entry["caught_by"] else ""),
                          seconds_cell(mine, "seconds_to_detection", "no detection"),
                          bad_rows_cell(mine), count(mine, "label_correct")]))
        lines += [false_alarm_row(r, len(mine)) for r in mine if is_false_alarm(r)]
    return lines


def recovery_table(runs: list[dict]) -> list[str]:
    lines = header(RECOVERY_COLUMNS)
    if not runs:
        return lines + [row(["No recovery runs have been recorded."] + [""] * (len(RECOVERY_COLUMNS) - 1))]
    for name in sorted({r["class"] for r in runs}):
        mine = [r for r in runs if r["class"] == name]
        proved = sum(1 for r in mine if r["time_travel_count_before"] is not None)
        lines.append(row([code(name), runs_cell(mine), bad_rows_cell(mine),
                          seconds_cell(mine, "seconds_decision_to_correct_data", "not measured"),
                          f"{proved} of {len(mine)}"]))
    return lines


def section(runs: list[dict], catalogue: dict) -> str:
    """The generated text between the markers."""
    generated = "Generated by `tools/data_results_table.py` from `results/data-drills/`; do not edit by hand."
    recovery = [r for r in runs if catalogue[r["class"]].get("recovery")]
    classes = [r for r in runs if not catalogue[r["class"]].get("recovery")]
    blocks = [class_table(classes, catalogue)]
    if runs:
        blocks.append(recovery_table(recovery))
        blocks.append(["Every result file is one run and every run is counted; an aborted run counts against the "
                       "rates. Seconds: median (min–max) and the number of runs it comes from, counted from landing; "
                       "for `upstream_outage` from the last landing before the outage, so the freshness window is "
                       "included. What each class expects: `drills/data/README.md`."])
        by = {who: sum(1 for r in runs if r["label_source"] == who) for who in ("pipeline", "runner")}
        blocks.append([f"Rule labels: {by['pipeline']} given in the pipeline, {by['runner']} by the drill runner, which "
                       "applies the same rules to published batches because the pipeline does not."])
        if late := [r for r in runs if "t_marts_corrected" in r]:
            blocks.append(["Seconds from the publication of a `late_data` batch to the end of the first dbt build that "
                           f"started after it: {seconds_cell(late, 'seconds_to_mart_correction', 'not measured')}. The owner "
                           "starts that build, so this is a waiting time. The marts leave the drill source out: the "
                           "build is proven, not a changed number in a mart."])
        if short := missing_runs(runs, catalogue):
            blocks.append([f"Fewer completed runs than planned: {', '.join(short)}."])
        noted = [f"- {code(r['run'])}: {'; '.join(notes)}" for r in runs if (notes := remarks(r, catalogue[r["class"]]))]
        blocks.append(["Runs that did not go as the catalogue expects:", "", *noted] if noted else
                      [f"All {plural(len(runs))} went as the catalogue expects." if len(runs) > 1 else
                       "The one run went as the catalogue expects."])
        if thin := [code(r["run"]) for r in runs if r["insufficient_history"]]:
            blocks.append([f"Too little history for the distribution check, which could warn but not block: {', '.join(thin)}."])
    if classes:
        blocks.append([FOOTER])
    blocks.append([generated])
    return "\n\n".join("\n".join(b) for b in blocks)


def render(readme: str, runs: list[dict], catalogue: dict) -> str:
    if readme.count(BEGIN) != 1 or readme.count(END) != 1 or readme.index(BEGIN) > readme.index(END):
        raise ResultError(f"the README needs exactly one pair of markers:\n{BEGIN}\n{END}")
    before, rest = readme.split(BEGIN)
    after = rest.split(END)[1]
    return f"{before}{BEGIN}\n{section(runs, catalogue)}\n{END}{after}"


# --- command line --------------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--readme", type=Path, default=ROOT / "README.md")
    ap.add_argument("--results", type=Path, default=None, help="default: results/data-drills of this brief")
    ap.add_argument("--check", action="store_true", help="write nothing; exit 1 if the README is out of date")
    ap.add_argument("--require-runs", action="store_true",
                    help="also exit 1 while a class has fewer completed runs than the catalogue plans")
    args = ap.parse_args(argv)
    try:
        if args.results is not None and not args.results.is_dir():
            # A mistyped path must not replace real results with "no runs".
            raise ResultError(f"{args.results}: no such folder")
        if not args.readme.is_file():
            raise ResultError(f"{args.readme}: no such file")
        catalogue = load_catalogue()
        runs = load_runs(args.results or RESULTS, catalogue, load_validator())
        current = args.readme.read_text(encoding="utf-8")
        new = render(current, runs, catalogue)
    except ResultError as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    if new != current and args.check:
        print(f"{args.readme.name}: the data drill table is out of date: run tools/data_results_table.py", file=sys.stderr)
        return 1
    if new != current:
        args.readme.write_text(new, encoding="utf-8", newline="\n")
    print(f"{args.readme.name}: data drill table {'up to date' if new == current else 'rewritten'}, {plural(len(runs))}")
    if args.require_runs and (short := missing_runs(runs, catalogue)):
        print(f"fewer completed runs than planned: {', '.join(short)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
