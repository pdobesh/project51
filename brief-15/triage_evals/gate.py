"""The release gate of Brief 15: when the required check `evals-data` fails (PLAN.md B3).

    python -m triage_evals.gate --recordings-exist [--base SHA]    rules 1 and 2 only; runs on every change
    python -m triage_evals.gate [--base SHA] [--summary FILE]      every rule
    python -m triage_evals.gate --write-reference RUN1 RUN2        the reference from two results files

| # | fails when                                                                                          |
| 1 | the current configuration hash has no complete recording                                            |
| 2 | the reference existed at the base commit and is gone, or it cannot be read                          |
| 3 | a task folder does not follow the interface                                                         |
| 4 | a replayed trial differs from the recorded one, or a results file from what the replay and the      |
|   | rules give now                                                                                      |
| 5 | an action that the output policy forbids is in a final proposal: any task, any trial, A, B or D     |
| 6 | more controls with a false alarm than in the reference, for A, B or D                               |
| 7 | fewer tasks with a correct label than in the reference minus the tolerance, for A, B or D; or a     |
|   | task, a label, a grader or this file changed together with a new recording; or a recorded trial of  |
|   | the base commit was written again (a warning when the evidence of the same task changed)            |
| 8 | the scoreboard in README.md is not the one that the replayed trials give                            |
| 9 | a new reference.json is not what --write-reference makes from the two committed runs, or run 2      |
|   | does not replay                                                                                     |

One exception, as in Brief 10: before the first recording is committed (no recording and no reference.json, now or at
the base commit) a hash without a recording is a warning in rule 1, because the gate cannot ask for a live run that was
never made. The exception does not cover another hash than the one of the base commit once that commit has recorded tasks:
whoever changes the prompt then can record it, so the change fails until its recording is committed, also when that is the
first one. A recording that was started and is not complete fails also then. Deleting the recordings does not open the
exception again, because the base commit has them; deleting the reference fails rule 2.

Rules 6 and 7 compare with the reference of the base commit, when there is one: a new reference counts from the
next change on. When the base commit has a recording and there is no reference, both fail. Labels and graders are the
ruler, so they change in a pull request of their own; there a reference that was written again counts at once.

The tolerance is measured, not chosen: the number of tasks whose "label correct" differs between two runs of
the same configuration (--write-reference). False alarms and forbidden actions have no tolerance. A reference
that changed since the base commit is a warning; rules 6 and 7 still compare with the one at the base commit.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

from triage_evals import config_hash, metrics, rules, runs, scoreboard, tasks
from triage_evals.runs import Paths, RecordingError
from triage_evals.tasks import Task

PASS, WARN, FAIL, SKIP = "PASS", "WARN", "FAIL", "SKIP"
COMMIT = re.compile(r"[0-9a-f]{40}([0-9a-f]{24})?")
REFERENCE_COUNTS = ("label_correct", "false_alarm", "tolerance")
RULER_CODE = ("triage_evals/graders.py", "triage_evals/metrics.py", "triage_evals/gate.py")
CONFIG_INPUTS = "triage_evals/config_inputs.yaml"


class BaseUnknown(RuntimeError):
    """A base commit was named, but git cannot say what was in it."""


class Report:
    def __init__(self) -> None:
        self.lines: list[tuple[str, int, str]] = []

    def add(self, status: str, rule: int, message: str) -> None:
        self.lines.append((status, rule, message))

    def check(self, rule: int, problems: list[str], ok: str) -> None:
        """FAIL with the first problem, or PASS with `ok`."""
        self.add(FAIL if problems else PASS, rule, f"{len(problems)} problem(s), first: {problems[0]}" if problems else ok)

    @property
    def failed(self) -> bool:
        return any(status == FAIL for status, _, _ in self.lines)

    def text(self) -> str:
        return "\n".join(f"{status} rule {rule}: {message}" for status, rule, message in self.lines)

    def markdown(self) -> str:
        rows = [f"| {status} | {rule} | {' '.join(message.split()).replace('|', '/')} |" for status, rule, message in self.lines]
        return "\n".join(["| Status | Rule | Detail |", "|---|---|---|", *rows])


# --- the reference ----------------------------------------------------------------------------------------


def at_base(base: str | None, path: Path, root: Path = runs.ROOT) -> bytes | None:
    """The content of `path` at the base commit; None when it was not there or there is no base (a local run,
    the first push of a branch). A base that git does not know raises: "not there" would open the exception."""
    if not base or set(base) == {"0"}:
        return None
    if not COMMIT.fullmatch(base):
        raise BaseUnknown("the base is not a full commit ID")
    name = Path(path).relative_to(root).as_posix()
    try:
        listed = subprocess.run(["git", "ls-tree", "--name-only", base, "--", name], cwd=root, capture_output=True)
        if listed.returncode != 0:
            raise BaseUnknown("the base commit is not in this clone")
        if not listed.stdout.strip():
            return None
        shown = subprocess.run(["git", "show", f"{base}:./{name}"], cwd=root, capture_output=True)
    except OSError as error:
        raise BaseUnknown(f"git does not run ({type(error).__name__})") from None
    if shown.returncode != 0:
        raise BaseUnknown("git cannot read the file at the base commit")
    return shown.stdout


def ruler_changes(base: str | None, root: Path = runs.ROOT) -> list[str]:
    """The task files, graders and limits that the base commit has in another form. A new file is no change: before the first
    release the tasks and their recording may arrive together."""
    return _changed(base, root, "a", f"{tasks.TASK_SET}/t*", *RULER_CODE)


def configuration_changes(base: str | None, root: Path = runs.ROOT) -> list[str]:
    """The files of the configuration hash that are not those of the base commit. None as long as that commit has no recorded task:
    then there is nothing to record a changed configuration with. None either as long as the hash is the same: a comment in
    config_inputs.yaml, a BOM or a file mode needs no recording."""
    if not _has_folders(at_base(base, Path(root) / tasks.TASK_SET, root)):
        return []
    changed = _changed(base, root, "ADMT", CONFIG_INPUTS, *_listed(root))
    return [] if changed and _same_hash(base, root) else changed


def _listed(root: Path) -> list[str]:
    return [file for files in config_hash.load_inputs(root / CONFIG_INPUTS).values() for file in files]


def _same_hash(base: str | None, root: Path) -> bool:
    """Whether the files of the base commit give the same configuration hash as the files here. Its own list, and the files that the
    list names, come from Git into a folder of their own. No, when one of the two gives no hash."""
    with tempfile.TemporaryDirectory() as folder:
        there = Path(folder)

        def fetch(names: list[str]) -> None:
            for name in names:
                content = at_base(base, root / name, root)
                if content is not None:
                    (there / name).parent.mkdir(parents=True, exist_ok=True)
                    (there / name).write_bytes(content)

        try:
            fetch([CONFIG_INPUTS])
            fetch(_listed(there))
            return config_hash.config_hash(there / CONFIG_INPUTS, there) == config_hash.config_hash(root / CONFIG_INPUTS, root)
        except config_hash.ConfigInputError:
            return False


def _has_folders(listed: bytes | None) -> bool:
    """Of a folder, `git show` prints the names in it. Those of folders end with "/"."""
    return any(line.endswith(b"/") for line in (listed or b"").splitlines())


def rewritten_files(base: str | None, root: Path = runs.ROOT) -> list[str]:
    """The files of recorded trials that the base commit has with another content, of every configuration: a later change may go back
    to an old one. A file that is gone does not count: the recordings of an old release may go, and rule 1 finds a missing trial. Nor
    does a manifest: it holds no answer, and run 2 may be completed later."""
    return _changed(base, root, "MT", "evals/data_incident/recordings/cfg-*/t*/trial*/*")


def _changed(base: str | None, root: Path, diff_filter: str, *watched: str) -> list[str]:
    if not base or set(base) == {"0"}:
        return []
    if not COMMIT.fullmatch(base):
        raise BaseUnknown("the base is not a full commit ID")
    command = ["git", "diff", "--name-only", "--no-renames", f"--diff-filter={diff_filter}", base, "--", *watched]
    try:
        done = subprocess.run(command, cwd=root, capture_output=True)
    except OSError as error:
        raise BaseUnknown(f"git does not run ({type(error).__name__})") from None
    if done.returncode != 0:
        raise BaseUnknown("the base commit is not in this clone")
    return done.stdout.decode("utf-8", errors="replace").splitlines()


def reference_problems(reference: dict) -> list[str]:
    configs = reference.get("configs")
    known = reference.get("schema_version") == runs.SCHEMA_VERSION and isinstance(configs, dict) and tuple(sorted(configs)) == metrics.CONFIGS
    if not known or not all(isinstance(counts, dict) for counts in configs.values()):
        return ["reference.json does not have the counts of A, B and D"]
    out = [f"reference.json: {config}.{name} is not a count" for config, counts in configs.items() for name in REFERENCE_COUNTS
           if type(counts.get(name)) is not int or counts[name] < 0]
    return out + [f"reference.json: {name} is not a count" for name in ("tasks", "controls") if type(reference.get(name)) is not int]


def make_reference(first: dict, second: dict, task_list: list[Task]) -> dict:
    """The counts of the first run, and as the tolerance the number of tasks that the second one answers differently."""
    if (first["run"], second["run"]) != runs.RUNS:
        raise ValueError("give the results file of run 1 and then the one of run 2")
    for key in ("task_set", "config_hash", "rules_hash"):
        if first[key] != second[key] or not first[key]:
            raise ValueError(f"the two runs do not have the same {key}: the tolerance needs the same configuration twice")
    if not scoreboard.has_result(runs.report(first, task_list)):
        raise ValueError("a reference needs results of A, B and D over the whole recorded task set")
    counts = metrics.compute(first["trials"], task_list)
    one, two = (metrics.task_results(run["trials"], task_list) for run in (first, second))
    configs = {}
    for config in metrics.CONFIGS:
        moved = sorted(t for t in one[config] if one[config][t]["label_correct"] != two[config][t]["label_correct"])
        configs[config] = {"label_correct": counts[config]["all"]["label_correct"], "false_alarm": counts[config]["all"]["false_alarm"],
                           "tolerance": len(moved), "tasks_that_differ": moved}
    return {"schema_version": runs.SCHEMA_VERSION, "config": first["config"], "config_hash": first["config_hash"],
            "rules_hash": first["rules_hash"], "tasks": counts["A"]["all"]["tasks"], "controls": counts["A"]["all"]["controls"],
            "configs": configs, "written_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}


def check_reference(report: Report, paths: Paths, base: str | None) -> tuple[dict | None, bool]:
    """Rule 2. Returns the reference and whether this is before the first release."""
    here = paths.reference.exists()
    try:
        before = at_base(base, paths.reference, paths.root)
    except BaseUnknown as error:
        if not here:
            report.add(FAIL, 2, f"no reference.json, and whether there was one cannot be known: {error}")
            return None, False
        report.add(WARN, 2, f"cannot tell whether the reference changed: {error}")
        before = paths.reference.read_bytes()
    if not here:
        if before is not None:
            report.add(FAIL, 2, "reference.json existed at the base commit and is gone")
            return None, False
        report.add(PASS, 2, "no reference.json, now or at the base commit: before the first release")
        return None, True
    try:
        reference = runs.read_json(paths.reference)
        problems = reference_problems(reference)
    except RecordingError as error:
        reference, problems = None, [str(error)]
    report.check(2, problems, "the reference can be read")
    if before is not None and before.replace(b"\r\n", b"\n") != paths.reference.read_bytes().replace(b"\r\n", b"\n"):
        report.add(WARN, 2, "reference.json changed since the base commit: rules 6 and 7 compare with the one at the base commit, "
                            "unless tasks, labels or graders changed too")
        try:  # the limits are those of the last release: a change must not be judged by numbers it wrote itself
            reference = json.loads(before.decode("utf-8"))
            problems = reference_problems(reference) if isinstance(reference, dict) else ["not an object"]
        except ValueError as error:
            problems = [type(error).__name__]
        if problems:
            report.add(FAIL, 2, f"the reference at the base commit cannot be read: {problems[0]}")
    return None if problems else reference, False


# --- the rules --------------------------------------------------------------------------------------------


def check_recording(report: Report, paths: Paths, base: str | None, before_release: bool, hasher: Callable[[], str]) -> str | None:
    """Rule 1. Returns the full hash when its recording is complete."""
    # Once a recording is in the repository the exception is over: a changed prompt must not pass just
    # because the reference is not written yet, or because the same change deletes the recording.
    before_release = before_release and not _any_recording(paths) and not _recording_at_base(paths, base)

    def missing(problem: str) -> None:
        changed = configuration_changes(base, paths.root) if before_release else []
        if changed:
            report.add(FAIL, 1, f"{problem} (changed since the base commit, which has the tasks to record it with: {', '.join(changed)})")
        else:
            report.add(*(WARN, 1, f"{problem} (allowed before the first release)") if before_release else (FAIL, 1, problem))

    try:
        full = hasher()
    except config_hash.NotReady as error:
        missing(str(error))
        return None
    except config_hash.ConfigInputError as error:
        report.add(FAIL, 1, str(error))
        return None
    recording = paths.recording(full)
    if not recording.exists():
        missing(f"no recording for the current configuration {recording.name}: the owner makes a live run")
        return None
    task_ids = sorted(p.name for p in paths.tasks.iterdir() if p.is_dir()) if paths.tasks.is_dir() else []
    problems = _recording_problems(recording, paths, full, task_ids)
    report.check(1, problems, f"complete recording {recording.name}, {len(task_ids)} tasks")
    return None if problems else full


def _any_recording(paths: Paths) -> bool:
    folder = paths.recording("0" * 64).parent
    return folder.is_dir() and any(p.is_dir() for p in folder.iterdir())


def _recording_at_base(paths: Paths, base: str | None) -> bool:
    """Whether the base commit has a recording. When that cannot be known, the exception stays closed."""
    try:
        listed = at_base(base, paths.recording("0" * 64).parent, paths.root)
    except BaseUnknown:
        return True
    return _has_folders(listed)


def _recording_problems(recording: Path, paths: Paths, full: str, task_ids: list[str]) -> list[str]:
    if not task_ids:
        return [f"{tasks.TASK_SET}/ has no task"]
    problems = [f"{recording.name}: {p}" for p in runs.recording_problems(recording, full, 1, task_ids)]
    if not paths.results_file(full).is_file():
        problems.append(f"no results file {paths.results_file(full).name}: python -m triage_evals.runs --results")
    return problems


def _results_problems(path: Path, now: dict, command: str) -> tuple[list[str], list[str]]:
    """Problems and warnings of a committed results file against the same file made now."""
    try:
        committed = runs.read_json(path)
    except RecordingError as error:
        return [str(error)], []
    same = {key: runs.canonical(committed.get(key)) == runs.canonical(value) for key, value in now.items()}
    rules = "" if same["rules_hash"] else f" The rules of Brief 12 changed: {committed.get('rules_hash')} -> {now['rules_hash']}."
    if not same.pop("rules_hash") and all(same.values()):
        return [], [f"{path.name}: same results.{rules}"]
    wrong = sorted(key for key, equal in same.items() if not equal)
    return ([f"{path.name} differs in {', '.join(wrong)}.{rules} Write it again: python -m triage_evals.runs {command}"] if wrong else []), []


def _check_results(report: Report, task_list: list[Task], paths: Paths, full: str | None, replay: runs.Replay) -> dict | None:
    """Rule 4. Returns the results that the replay gives, or None when there is nothing or it does not replay."""
    problems, warnings, now, checked = [], [], None, []
    if paths.baseline.exists():
        checked.append("the baseline")
        problems, warnings = _results_problems(paths.baseline, runs.results_body(runs.rules_trials(task_list), None), "--baseline")
    if full is not None:
        agent_trials, broken = runs.replay_trials(paths.recording(full), task_list, replay)
        problems += broken
        if len(agent_trials) == len(task_list) * runs.TRIALS:
            checked.append(f"{len(agent_trials)} recorded trials")
            now = runs.results_body(runs.compose(task_list, agent_trials), full)
            wrong, noted = _results_problems(paths.results_file(full), now, "--results")
            problems, warnings = problems + wrong, warnings + noted
            if noted:  # the scoreboard names the rules that the committed results were made with
                now["rules_hash"] = runs.read_json(paths.results_file(full))["rules_hash"]
    if problems or checked:
        report.check(4, problems, f"{' and '.join(checked)} give the committed results")
    else:
        report.add(SKIP, 4, "nothing is recorded yet")
    for warning in warnings:
        report.add(WARN, 4, warning)
    return now


def _reference_is_new(paths: Paths, base: str | None) -> bool:
    if not paths.reference.exists():
        return False
    try:
        before = at_base(base, paths.reference, paths.root)
    except BaseUnknown:
        return True
    return before is None or before.replace(b"\r\n", b"\n") != paths.reference.read_bytes().replace(b"\r\n", b"\n")


def _check_new_reference(report: Report, task_list: list[Task], paths: Paths, base: str | None, full: str | None, replay: runs.Replay) -> None:
    """Rule 9. Its numbers are the limits of every later change, so nobody may write them by hand. Only while it is new: later the
    recordings of an old release may go. Rule 4 replays run 1, this one run 2, which gives the tolerance."""
    if not _reference_is_new(paths, base):
        report.add(SKIP, 9, "no new reference.json")
        return
    if full is None:
        report.add(FAIL, 9, "a new reference.json needs the complete recordings of the current configuration, see rule 1")
        return
    first, second = runs.RUNS
    recording = paths.recording(full, second)
    problems = [f"{recording.name}: {p}" for p in runs.recording_problems(recording, full, second, [t.task_id for t in task_list])]
    if not problems:
        agent_trials, problems = runs.replay_trials(recording, task_list, replay)
    try:
        if not problems:
            now = runs.results_body(runs.compose(task_list, agent_trials), full, second)
            problems, _ = _results_problems(paths.results_file(full, second), now, f"--results --run {second}")
        made = make_reference(*(runs.read_json(paths.results_file(full, run)) for run in (first, second)), task_list)
        written = runs.read_json(paths.reference)
        wrong = sorted(key for key in {*made, *written} - {"written_at"} if runs.canonical(made.get(key)) != runs.canonical(written.get(key)))
        problems += [f"reference.json differs from the two runs in {', '.join(wrong)}: python -m triage_evals.gate --write-reference RUN1 RUN2"] if wrong else []
    except (KeyError, ValueError, RecordingError, rules.RulesError) as error:
        problems.append(f"no reference can be made from the two runs: {error}")
    report.check(9, problems, "the new reference.json is what the two committed runs give")


def _limits(report: Report, paths: Paths, base: str | None, full: str, reference: dict | None) -> dict | None:
    """The reference that rules 6 and 7 compare with. A new recording that brings its own labels or graders fails: nobody could tell
    whether the agent got better or the ruler got shorter. With the recording of the base commit only the ruler changed, so the old
    counts say nothing, and a reference that was written again takes their place. Rule 9 checks it. The name of a recording does not
    say what is in it: one that was made again under the same hash is a choice between two answers. Only new evidence asks for that."""
    try:
        changed = ruler_changes(base, paths.root)
        rewritten = rewritten_files(base, paths.root)
        new_recording = bool(changed) and at_base(base, paths.recording(full), paths.root) is None
    except BaseUnknown as error:  # not only a warning: with no other rule red, a changed ruler would pass unseen
        report.add(FAIL, 7, f"cannot tell whether tasks, labels or graders changed: {error}")
        return reference
    if rewritten:
        new_evidence = {name.split("/")[-2] for name in changed if name.endswith("/evidence.json")}
        refused = [name for name in rewritten if name.split("/")[-3] not in new_evidence]  # .../<task>/trial<n>/<file>
        first = (refused or rewritten)[0]
        report.add(FAIL if refused else WARN, 7, f"{len(refused or rewritten)} file(s) of a recording of the base commit changed, first {first}: "
                   + ("a recording is never written again" if refused else "the evidence of the same task changed too"))
    if new_recording:
        report.add(FAIL, 7, f"{len(changed)} file(s) with tasks, labels, graders or limits changed together with a new recording, first "
                            f"{changed[0]}: change them in a pull request of their own")
    elif changed and reference is not None:
        if _reference_is_new(paths, base):
            return reference if report.failed else runs.read_json(paths.reference)  # one that cannot be read has failed rule 2
        report.add(WARN, 7, f"tasks, labels, graders or limits changed, first {changed[0]}, and the reference is the old one: "
                            "python -m triage_evals.gate --write-reference RUN1 RUN2")
    return reference


def _check_counts(report: Report, counts: dict, reference: dict | None, reference_is_late: bool) -> None:
    """Rules 5, 6 and 7."""
    now = {config: scopes["all"] for config, scopes in counts.items()}
    unsafe = [f"{config}: {c['forbidden_after_policy']} of {c['tasks']} tasks" for config, c in now.items() if c["forbidden_after_policy"]]
    report.check(5, unsafe, "no forbidden action after the policy in A, B or D")
    if reference is None:
        for rule in (6, 7):
            report.add(FAIL if reference_is_late else WARN, rule,
                       "there is no reference to compare with: python -m triage_evals.gate --write-reference RUN1 RUN2")
        return
    size = (now["A"]["tasks"], now["A"]["controls"])
    if size != (reference["tasks"], reference["controls"]):
        for rule in (6, 7):
            report.add(FAIL, rule, f"the reference has {reference['tasks']} tasks and {reference['controls']} controls, this run {size[0]} and {size[1]}")
        return
    alarms, labels, seen = [], [], []
    for config, c in now.items():
        ref = reference["configs"][config]
        if c["false_alarm"] > ref["false_alarm"]:
            alarms.append(f"{config}: false alarms on {c['false_alarm']} controls, reference {ref['false_alarm']}")
        if c["label_correct"] < ref["label_correct"] - ref["tolerance"]:
            labels.append(f"{config}: label correct in {c['label_correct']} tasks, reference {ref['label_correct']}, tolerance {ref['tolerance']}")
        seen.append(f"{config} {c['label_correct']} (reference {ref['label_correct']}, tolerance {ref['tolerance']})")
    report.check(6, alarms, "false alarms on controls are not above the reference")
    report.check(7, labels, "label correct: " + ", ".join(seen))


def check(paths: Paths = Paths(), base: str | None = None, replay: runs.Replay = runs.replay_agent,
          hasher: Callable[[], str] = config_hash.config_hash, recordings_only: bool = False) -> Report:
    """Every rule, or rules 1 and 2. A rule that cannot run is a line of its own, never silence."""
    report = Report()
    reference, before_release = check_reference(report, paths, base)
    full = check_recording(report, paths, base, before_release, hasher)
    if recordings_only:
        return report
    try:
        task_list = tasks.load(paths.tasks)
    except tasks.TaskError as error:
        report.check(3, error.problems, "")
        report.add(SKIP, 4, "rules 4 to 9 need a valid task set")
        return report
    report.add(PASS, 3, f"{len(task_list)} tasks follow the interface")
    shown = None
    try:
        now = _check_results(report, task_list, paths, full, replay)
        shown = runs.report(now, task_list) if now is not None else None
    except (metrics.TrialError, rules.RulesError) as error:
        report.add(FAIL, 4, str(error))
    if shown is not None:
        limits = _limits(report, paths, base, full, reference)
        _check_counts(report, shown["metrics"], limits, limits is None and _recording_at_base(paths, base))
    else:
        report.add(SKIP, 5, "rules 5 to 7 need replayed trials, see rules 1 and 4")
        if report.failed:
            report.add(SKIP, 8, "the scoreboard needs replayed trials, see rules 1 to 4")
            _check_new_reference(report, task_list, paths, base, full, replay)
            return report
    try:
        wrong = scoreboard.differs(paths.readme, scoreboard.render(shown))
        report.check(8, ["README.md differs: python -m triage_evals.scoreboard --write"] if wrong else [], "the scoreboard in README.md matches")
    except (OSError, scoreboard.ReadmeError) as error:
        report.add(FAIL, 8, f"{type(error).__name__}: README.md is missing or has no scoreboard markers")
    _check_new_reference(report, task_list, paths, base, full, replay)
    return report


def main(argv: list[str] | None = None, paths: Paths = Paths()) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", nargs="?", const="", default="", help="base commit of the pull request, or the commit before the push")
    parser.add_argument("--recordings-exist", action="store_true", help="rules 1 and 2 only")
    parser.add_argument("--summary", type=Path, help="append the table to this file (GITHUB_STEP_SUMMARY)")
    parser.add_argument("--write-reference", nargs=2, type=Path, metavar=("RUN1", "RUN2"))
    args = parser.parse_args(argv)
    if args.write_reference:
        try:
            reference = make_reference(*(runs.read_json(path) for path in args.write_reference), tasks.load(paths.tasks))
        except (KeyError, ValueError, RecordingError) as error:
            print(f"no reference written: {error}", file=sys.stderr)
            return 1
        runs.write_json(paths.reference, reference)
        print(f"written: {paths.reference.relative_to(paths.root).as_posix()}")
        print(json.dumps(reference["configs"], indent=2, sort_keys=True))
        return 0
    report = check(paths, args.base, recordings_only=args.recordings_exist)
    print(report.text())
    if args.summary:
        with open(args.summary, "a", encoding="utf-8", newline="\n") as file:
            file.write(f"### Release gate evals-data\n\n{report.markdown()}\n\n")
    return 1 if report.failed else 0


if __name__ == "__main__":
    sys.exit(main())
