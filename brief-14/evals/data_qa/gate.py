"""The gate of the suite data_qa: a required check in replay mode (Brief 14, PLAN.md B7). No AWS.

    python -m evals.data_qa.gate        run by ci/data_qa_gate.sh; exit 1 when a rule fails

It prints one line per rule and one sentence with the verdict. The rules:

    inputs       every input of the configuration hash exists and the 40 questions are complete
    recordings   the current configuration has a complete recording of every run, and no other file
    replay       every recording replays: the same requests, tool calls and ending
    results      the replay gives exactly the stored results file
    readme       README.md holds the table generated from those results

So a change of the prompt, the model, the tool schema, the semantic file, a policy or any other input of the hash
fails at "recordings" until the owner has run the suite live, and a change of the code outside the hash fails at
"replay" or "results" when it changes what comes out.

Before the first evaluation. The gate is required on every pull request of the shared repository, and the owner
writes the questions. While they do not exist and nothing was ever recorded, there is nothing to check: the gate
passes and says that nothing was evaluated, and the README must say so too. That ends when a question file, a
recording or a results file appears: from then on a missing part fails. The one hole: a pull request that deletes
the questions, all recordings, all results and the table brings that state back. It is not hidden, because the
diff shows it and the verdict says NOT EVALUATED.

Arm F, free SQL, is optional. One file of it makes all its runs required, in the recordings, the results and the
table. Deleting its recordings alone fails at "results". Taking the arm out whole, with new results and a new table,
passes: that is allowed, and the diff shows it.

HELD-OUT: the lines name a held-out question by its ID only.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path

from evals.data_qa import config_hash, questions, recordings, results, run, scoreboard
from evals.data_qa.arms import FREE_SQL
from evals.data_qa.recordings import Slot
from evals.data_qa.run import Suite

FAIL, PASS = "FAIL", "PASS"
Line = tuple[str, str, str]  # (status, rule, message)


def check_suite(suite: Suite, readme: Path) -> list[Line]:
    """The rules after "inputs". A rule that has nothing to look at, because an earlier one failed, is left out."""
    slots = suite.slots
    absent = recordings.missing(slots, suite.folder)
    if absent:
        return [(FAIL, "recordings", f"{len(absent)} of {len(slots)} runs of {suite.config} are not recorded: {_unfinished(absent)}")]
    extra = recordings.strangers(slots, suite.folder)
    if extra:
        return [(FAIL, "recordings", f"{len(extra)} files belong to no run of the plan, first: {extra[0]}")]
    lines = [(PASS, "recordings", f"{len(slots)} runs of {suite.config}, arms {', '.join(suite.arms)}")]
    try:
        body = run.evaluate(suite)
    except recordings.RecordingError as err:
        return [*lines, (FAIL, "recordings", str(err))]
    except recordings.ReplayMismatch as err:
        return [*lines, (FAIL, "replay", str(err))]
    lines.append((PASS, "replay", f"{len(slots)} runs give the recorded endings"))
    try:
        stored = results.read(suite.results_file)
    except ValueError as err:
        return [*lines, (FAIL, "results", str(err))]
    if stored is None:
        lines.append((FAIL, "results", f"{suite.results_file.name} does not exist"))
    elif lost := _arms(stored) - _arms(body):
        lines.append((FAIL, "results", f"{suite.results_file.name} holds arm {', '.join(sorted(lost))}, but its recordings are gone: restore them, or take the arm "
                                       "out for good with python -m evals.data_qa.run --replay --write"))
    elif stored != body:
        lines.append((FAIL, "results", f"{suite.results_file.name} differs from the replay: python -m evals.data_qa.run --replay --write"))
    else:
        lines.append((PASS, "results", f"{suite.results_file.name} is what the replay gives"))
    lines.append(check_readme(body, readme))
    return lines


def _unfinished(absent: list[Slot]) -> str:
    """Why runs are missing, and the command of every pass that is not finished."""
    first, free = any(slot.arm != FREE_SQL for slot in absent), any(slot.arm == FREE_SQL for slot in absent)
    why = (["an input changed or the live run is not finished"] if first else []) + ([f"arm {FREE_SQL} has begun, so all its runs are required"] if free else [])
    commands = ["python -m evals.data_qa.run --live --resume" + more for more, needed in (("", first), (" --free-sql", free)) if needed]
    return f"{', and '.join(why)}. The owner runs {', then '.join(commands)}" + (f", or deletes the folders of arm {FREE_SQL}" if free else "")


def _arms(body: object) -> set[str]:
    """The arms of a results file, which may hold anything."""
    arms = body.get("arms") if isinstance(body, dict) else None
    return set(arms) if isinstance(arms, dict) else set()


def check_readme(body: dict | None, readme: Path) -> Line:
    try:
        if scoreboard.matches(body, readme):
            return PASS, "readme", "the table is generated from these results" if body else "it says that there are no results"
        return FAIL, "readme", "README.md holds another block: python -m evals.data_qa.scoreboard --write"
    except (OSError, scoreboard.ReadmeError) as err:
        return FAIL, "readme", f"{type(err).__name__}: README.md cannot be compared" if isinstance(err, OSError) else str(err)


def ever_evaluated(recordings_folder: Path, results_folder: Path) -> bool:
    return any(folder.is_dir() and any(folder.iterdir()) for folder in (recordings_folder, results_folder))


def main(load: Callable[[], Suite] = run.load_suite, *, readme: Path = scoreboard.README, question_files: tuple[Path, ...] = (questions.DEV, questions.HELDOUT),
         recordings_folder: Path = run.RECORDINGS, results_folder: Path = run.RESULTS) -> int:
    waiting = None
    try:
        suite = load()
    except (config_hash.ConfigInputError, questions.QuestionError, results.PriceError) as err:
        waiting = err
    if waiting is None:
        lines, verdict = [(PASS, "inputs", suite.config), *check_suite(suite, readme)], "the recorded evaluation of this configuration holds"
    elif isinstance(waiting, config_hash.NotReady) and not any(path.is_file() for path in question_files) and not ever_evaluated(recordings_folder, results_folder):
        lines, verdict = [check_readme(None, readme)], f"NOT EVALUATED: the owner has not written the questions and no agent has run, so this check says nothing about quality ({waiting})"
    else:
        lines, verdict = [(FAIL, "inputs", str(waiting))], ""
    for status, rule, message in lines:
        print(f"{status} {rule}: {message}")
    failed = [rule for status, rule, _ in lines if status == FAIL]
    print("data_qa gate: " + (f"FAILED at {', '.join(failed)}." if failed else f"passed. {verdict}."))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
