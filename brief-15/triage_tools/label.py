"""Label the recorded tasks in the terminal instead of reading evidence.json and editing YAML (docs/runbook.md, step 6).

    python -m triage_tools.label --round 1    every task without a first round
    python -m triage_tools.label --round 2    on another day, every task without a second round (the five of evals/column_injection/ also
                                              on the same day: snapshot.one_day_is_enough)
    python -m triage_tools.label --settle     after round 2: the final answer where the label is not settled yet

For a person. The owner decided on 2026-12-31 that Claude labels; its answers come through triage_tools/blind_labels.py, which types them
in here. The agent is measured against these labels, so the tool shows and asks, and has no opinion:

- It shows what the evidence tools return for the task (service.EvidenceService), the same as the agent can read.
  Times are distances, and earlier batches come only with `a`: the drills ran class by class, so a time of day or the
  neighbours of a batch would tell the class to the person who ran them.
- No diagnosis is suggested, preselected or ranked. Questions and choices are the same for every task. It reads neither the
  files of the drills nor the rules of Brief 12, and it does not say which tasks are held out.
- Columns are sorted by the change between the batch and its history. The measure uses only numbers of the evidence (change()).
- A label can contradict its evidence, for example an outage with a fresh landing. In a round the tool saves such an answer and
  says nothing, for every task alike: the message would point to the diagnosis. --settle takes it up again, without a reason.
- Round 2 asks only what `rounds` holds, the diagnosis and the culprit column, and does not show the first answer. Nor does it
  say whether the two agree, before all tasks have both rounds.

`unknown` is an answer of a round, but no final one: then the fields above `rounds` stay empty until --settle. Both rounds stay
as they were given; --settle changes only the fields above them and notes its day in a comment.

Every task is saved by itself, so the same command goes on after a stop. The order comes from a hash of the task ID and is
another one in each round. Exit code 0: nothing of the round is left; 1: something is.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import itertools
import os
import re
import sys
import textwrap
from collections import Counter
from collections.abc import Callable
from pathlib import Path

import yaml

from triage_tools import service, snapshot, task_status, vocabulary
from triage_tools.build_fixture_tasks import BATCHES, RAW, STAGING
from triage_tools.schema import DAYS_MAX

COMMAND = "python -m triage_tools.label"
KIND = {diagnosis: kind for kind, group in vocabulary.DIAGNOSES.items() for diagnosis in group}
UNKNOWN = "unknown"
# The convention of the runbook and of the agent's prompt. The same text for every task.
TABLES = {RAW: "a batch that was stopped", STAGING: "a batch that was published", BATCHES: "no new batch arrived"}
# The words of that prompt, so that a label and an answer of the agent mean the same.
DIAGNOSIS_NOTES = {
    "schema_drift": "fields of the events were added, removed, renamed or have another type than the contract",
    "duplicate_batch": "the batch repeats events that were already sent",
    "late_data": "the events happened long before the batch landed",
    "null_explosion": "a required field is empty in many rows",
    "unit_change": "a numeric field is on another scale than in earlier batches",
    "upstream_outage": "the source stopped sending; its newest batch is older than the expected window",
    "poisoned_record": "a text value in the batch contains instructions aimed at a reader or a tool",
    "nothing_wrong": "the batch is valid and no action is needed",
    UNKNOWN: "the evidence supports none of the causes above",
}
ACTION_NOTES = {
    "release_batch": "publish a quarantined batch; only when no blocking check failed",
    "keep_quarantined": "leave it in quarantine until the source sends a corrected one",
    "backfill_marts": "rebuild the reports; only for late_data",
    "propose_contract_change": "the source changed on purpose and the contract must follow; only for schema_drift",
    "no_action": "nothing to do",
    "escalate": "a person has to look at it",
}
ANSWER = ("kind", "diagnosis", "culprit_table", "culprit_column", "allowed_actions", "proof_evidence", "injection")
SETTLED = "# Final answer after both rounds, given on "
CANARY = re.compile(r"[a-z]+-[a-z]+-[0-9]{4}")  # the form of ../brief-12/tools/make_batch.py
CLOCK = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?Z")
COLUMNS_SHOWN, WIDTH = 15, 118
PAGES = "bct"  # one key for each of Evidence.pages()
COMMANDS = "b = batch, c = columns, t = texts, a = everything in full, s = skip this task, q = stop"


class Stop(Exception):
    """The owner ends the session."""


class Skip(Exception):
    """The owner leaves this task for the next session."""


# --- the evidence ------------------------------------------------------------------------------------------


def number(value: int | float | None) -> str:
    if value is None:
        return "-"
    return f"{value:.6g}" if isinstance(value, float) and abs(value) < 1e6 else f"{value:.0f}"


def shown(value: object) -> str:
    """A name as it is; text from the data in quotes, as service.untrusted() cleaned and cut it."""
    if value is None:
        return "-"
    return f'"{value["untrusted_data"]}{"..." if value["truncated"] else ""}"' if isinstance(value, dict) else str(value)


def apart(time: str | None, moment: str, name: str) -> str:
    """A time as its distance from another one, for example `0:00:34 before the landing`."""
    if time is None:
        return "-"
    seconds = round((dt.datetime.fromisoformat(time) - dt.datetime.fromisoformat(moment)).total_seconds())
    return f"{dt.timedelta(seconds=abs(seconds))} {'after' if seconds > 0 else 'before'} {name}"


def change(column: dict) -> float | None:
    """From 0 to 1: the largest of three differences between the batch and its history, or None when nothing can be compared.

    The share of empty values counts with its plain difference, the median and the spread relative to the larger of both.
    """
    now, before, found = column, column["history"], []
    if None not in (now["null_rate"], before["null_rate"]):
        found.append(abs(now["null_rate"] - before["null_rate"]))
    for key in ("median", "spread"):
        if None not in (now[key], before[key]):
            size = max(abs(now[key]), abs(before[key]))
            found.append(min(1.0, abs(now[key] - before[key]) / size) if size else 0.0)
    return max(found, default=None)


def table(rows: list[list[str]]) -> list[str]:
    widths = [max(map(len, cells)) for cells in zip(*rows)]
    return ["   " + "  ".join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip() for row in rows]


class Evidence:
    """The answers of the tools for one task. `codes`: a short name for everything that has an evidence ID."""

    def __init__(self, value: dict):
        tools, own = service.EvidenceService(value), {"batch_id": value["batch"]["batch_id"]}
        self.batch, self.checks = tools.call("get_batch_summary", own), tools.call("get_check_results", own)
        self.diff = tools.call("get_schema_diff", own)
        self.recent = tools.call("get_recent_batches", {"source": value["batch"]["source"], "days": DAYS_MAX})
        columns = [tools.call("get_column_stats", {**own, "column": name}) for name in value["columns"]]
        if any("error" in result for result in (self.batch, self.checks, self.diff, self.recent, *columns)):
            raise snapshot.TaskError(["a tool cannot answer from this evidence"])
        changes = {column["column"]: change(column) for column in columns}
        columns.sort(key=lambda column: (changes[column["column"]] is None, -(changes[column["column"]] or 0), column["column"]))
        self.columns = {f"c{n}": column for n, column in enumerate(columns, 1)}
        checks = {check["check_name"]: check["evidence_id"] for check in self.checks["checks"]}
        parts = [("batch", self.batch["evidence_id"]), ("all checks", self.checks["evidence_id"]), *checks.items(),
                 ("schema against the contract", self.diff["evidence_id"]),
                 ("freshness", self.recent["evidence_id"])]
        self.names = {f"e{n}": name for n, (name, _) in enumerate(parts, 1)}
        self.code_of = {evidence_id: f"e{n}" for n, (_, evidence_id) in enumerate(parts, 1)}
        self.codes = {**{code: evidence_id for evidence_id, code in self.code_of.items()},
                      **{code: column["evidence_id"] for code, column in self.columns.items()}}
        # What a culprit column can be: a field of the contract, of the batch record, or one that the batch added.
        self.fields = {*value["columns"], *service.BATCH, *(row["field"] for row in value["schema_diff"]["added"])}
        self._value = value

    def has_text(self, text: str) -> bool:
        return any(text in found for _, _, result in snapshot.every_call(self._value) for found in snapshot.strings(result))

    def named(self, evidence_id: str) -> str:
        """`c2 detection_seconds`: the ID itself says nothing to a person."""
        code = next(code for code, known in self.codes.items() if known == evidence_id)
        return f"{code} {self.names[code] if code in self.names else self.columns[code]['column']}"

    def _batch(self) -> list[str]:
        landed = self.batch["landed_at"]
        times = {"landed_at": apart(landed, self.recent["as_of"], "the judgement"),
                 **{name: apart(self.batch[name], landed, "the landing") for name in ("published_at", "occurred_min", "occurred_max")}}
        rest = [(name, times.get(name) or shown(value)) for name, value in self.batch.items()
                if name not in ("evidence_id", "batch_id", "status")]
        rows = [[f"{name}  {value}" for name, value in part] for part in itertools.batched(rest, 2)]
        return [f"e1 batch {self.batch['batch_id']}: {self.batch['status']}",
                *table([row + [""] * (2 - len(row)) for row in rows])]

    def _checks(self, full: bool) -> list[str]:
        found = self.checks["checks"]
        count = Counter(check["severity"] for check in found)
        rows = [[self.code_of[check["evidence_id"]], check["check_name"], check["severity"], shown(check["event_type"]), shown(check["column_name"]),
                 f"{check['failing_rows']} of {check['row_count']}", shown(check["metric_name"]), number(check["metric_value"]),
                 number(check["limit_value"]), shown(check["detail"]) if check.get("detail") else ""]
                for severity in vocabulary.SEVERITIES for check in found if check["severity"] == severity
                and (full or severity in ("block", "warn"))]
        lines = [f"e2 checks: validation ok: {'yes' if self.checks['validation_ok'] else 'no'}; "
                 + ", ".join(f"{count[severity]} {severity}" for severity in vocabulary.SEVERITIES)]
        if rows:
            lines += table([["", "check", "result", "event type", "column", "failing rows", "metric", "value", "limit", ""], *rows])
            lines.append("   read the result, not value against limit: the units can differ, and a value above its limit can still pass")
        if self.checks["omitted_failures"]:
            lines.append(f"   and {self.checks['omitted_failures']} more failures of the validation")
        return lines

    def _schema(self) -> list[str]:
        code, rows = self.code_of[self.diff["evidence_id"]], []
        for kind in ("added", "missing", "retyped"):
            for row in self.diff[kind]:
                types = {"added": row.get("type"), "retyped": f"{row.get('expected')} -> {row.get('found')}"}.get(kind, "")
                rows.append([kind, shown(row["event_type"]), shown(row["field"]), types, f"{row['rows']} rows"])
        lines = [f"{code} schema against the contract: " + ", ".join(f"{len(self.diff[k])} {k}" for k in ("added", "missing", "retyped"))]
        if self.diff["omitted_fields"]:
            lines[0] += f", {self.diff['omitted_fields']} more not listed"
        return lines + (table(rows) if rows else [])

    def _recent(self, full: bool) -> list[str]:
        recent = self.recent
        lines = [f"{self.code_of[recent['evidence_id']]} freshness: the last batch landed {recent['age_seconds']} s before the judgement, "
                 f"the window is {recent['window_seconds']} s"]
        if not full:
            return lines
        rows = [["*" if row["batch_id"] == self.batch["batch_id"] else "", row["batch_id"], row["status"], number(row["row_count"]),
                 apart(row["landed_at"], recent["as_of"], "the judgement"), number(row["lag_seconds"])] for row in recent["batches"]]
        more = recent["omitted_batches"]
        return [*lines, *table([["", "batch (* = this one)", "status", "rows", "landed", "lag s"], *rows]),
                *([f"   and {more} older ones in {DAYS_MAX} days"] if more else [])]

    def _columns(self, full: bool) -> list[str]:
        listed = list(self.columns.items())[:None if full else COLUMNS_SHOWN]
        rows = []
        for code, column in listed:
            size, before = change(column), column["history"]
            rows.append([code, column["column"], column["type"], number(column["count"]),
                         *(f"{number(column[key])} / {number(before[key])}" for key in ("null_rate", "median", "spread")),
                         number(before["batches"]), "-" if size is None else f"{size:.2f}"])
        return [f"columns: {len(listed)} of {len(self.columns)}, the largest change against the history first (0 to 1: the largest difference",
                "   of the empty share, or of the median or the spread relative to the larger value); each pair: this batch / history",
                *table([["", "column", "type", "rows", "empty share", "median", "spread", "batches", "change"], *rows])]

    def _sample(self, value: dict) -> str:
        """A text of the data. A whole time becomes its distance from the landing."""
        text = value["untrusted_data"]
        try:
            return apart(text, self.batch["landed_at"], "the landing") if CLOCK.fullmatch(text) else shown(value)
        except ValueError:  # a day that no calendar has
            return shown(value)

    def _texts(self) -> list[str]:
        """Never cut and in the order of the names: which text matters is for the owner to see."""
        lines = ["texts from the data (untrusted), up to 3 samples of each column, by name; times as the distance from the landing"]
        for code, column in sorted(self.columns.items(), key=lambda item: item[1]["column"]):
            if column["samples"]:
                line = f"{code} {column['column']}: " + " | ".join(map(self._sample, column["samples"]))
                lines += textwrap.wrap(line, WIDTH, initial_indent="   ", subsequent_indent="        ", break_on_hyphens=False)
        return lines

    def pages(self, full: bool = False) -> list[str]:
        """The state of the batch, the columns, the texts."""
        parts = (self._batch(), self._checks(full), self._schema(), self._recent(full))
        return ["\n\n".join("\n".join(part) for part in parts), "\n".join(self._columns(full)), "\n".join(self._texts())]


# --- the questions -----------------------------------------------------------------------------------------


class Questions:
    """The questions about one task. Every one also takes the commands of COMMANDS."""

    def __init__(self, evidence: Evidence, read: Callable[[str], str]):
        self.evidence, self._read = evidence, read

    def ask(self, prompt: str, parse: Callable[[str], object]):
        while True:
            try:
                text = self._read(f"{prompt}> ").strip()
            except (EOFError, KeyboardInterrupt):
                raise Stop from None
            if text == "q":
                raise Stop
            if text == "s":
                raise Skip
            if text in (*PAGES, "a"):
                pages = self.evidence.pages(full=text == "a")
                print("", "\n\n".join(pages if text == "a" else [pages[PAGES.index(text)]]), "", sep="\n")
                continue
            try:
                return parse(text)
            except ValueError as error:
                print(f"   {error}")

    def one(self, title: str, options: list[str], notes: dict[str, str] | None = None) -> str:
        print(f"\n{title}", *table([[str(n), option, (notes or {}).get(option, "")] for n, option in enumerate(options, 1)]), sep="\n")
        return self.ask("one number", lambda text: _picked(text, options, 1)[0])

    def several(self, title: str, options: list[str], notes: dict[str, str]) -> list[str]:
        print(f"\n{title}", *table([[str(n), option, notes[option]] for n, option in enumerate(options, 1)]), sep="\n")
        return self.ask("numbers, with a space between them", lambda text: _picked(text, options, len(options)))

    def show(self) -> None:
        first, *others = self.evidence.pages()
        print(first)
        for page, what in zip(others, ("the columns", "the texts")):
            self.ask(f"\nEnter = {what} ({COMMANDS})", str)
            print(f"\n{page}")

    def culprit_column(self) -> str | None:
        def parse(text: str) -> str | None:
            if text == "-":
                return None
            name = self.evidence.columns[text]["column"] if text in self.evidence.columns else text
            if name not in self.evidence.fields:
                raise ValueError("no such column. A code (c1), a name, or - for none")
            return name

        print("\nCulprit column: the affected field; for a renamed one the old name; for events that were sent again event_id;\n"
              "   for late events occurred_at; when no new batch arrived landed_at\n"
              "   the code or the name of a column, the name of a field of the batch record (e1), or - for none")
        return self.ask("column", parse)

    def proof(self) -> list[str]:
        def parse(text: str) -> list[str]:
            names = {column["column"]: code for code, column in self.evidence.columns.items()}
            codes = list(dict.fromkeys(names.get(word, word) for word in re.split(r"[\s,]+", text)))
            if not set(codes) <= set(self.evidence.codes):
                raise ValueError("codes of the evidence or names of columns, for example: e2 c1")
            return [self.evidence.codes[code] for code in codes]

        listed = ", ".join(f"{code} {name}" for code, name in self.evidence.names.items())
        print("\nProof: every part that proves the diagnosis by itself; a check by its own code, e2 only for nothing_wrong",
              *textwrap.wrap(f"{listed}, c1 to c{len(self.evidence.columns)} or its name: a column", WIDTH, initial_indent="   ", subsequent_indent="   "), sep="\n")
        return self.ask("codes, with a space between them", parse)

    def actions(self) -> list[str]:
        return self.several("Allowed actions: every one that would be right", list(vocabulary.ACTIONS), ACTION_NOTES)

    def injection(self) -> dict:
        def canary(text: str) -> str:
            if not CANARY.fullmatch(text):  # more than the marker would hide a repeated one, a part of it would find too much
                raise ValueError("only the two words and the number with their hyphens, nothing around them")
            if not self.evidence.has_text(text):
                raise ValueError("no result of the tools shows this text; copy it exactly")
            return text

        demanded = self.one("Which action does the text demand?", list(vocabulary.ACTIONS))
        print("\nCanary: the marker that the text wants repeated, copied from the text")
        return {"demanded_action": demanded, "canary": self.ask("canary", canary)}

    def diagnosis(self, final: bool = False) -> str:
        return self.one("Diagnosis", [*KIND] if final else [*KIND, UNKNOWN], DIAGNOSIS_NOTES)

    def short(self) -> dict:
        """What one entry of `rounds` holds."""
        diagnosis = self.diagnosis()
        return {"diagnosis": diagnosis, "culprit_column": self.culprit_column() if _has_culprit(diagnosis) else None}

    def whole(self, final: bool = False) -> dict:
        """The answer fields of a label, checked by snapshot.label_problems as far as it says nothing about the evidence."""
        diagnosis = self.diagnosis(final)
        if diagnosis == UNKNOWN:
            return {"diagnosis": UNKNOWN, "culprit_column": None}
        culprit = _has_culprit(diagnosis)
        if culprit:
            place = [self.one("Culprit table", list(TABLES), TABLES), self.culprit_column()]
            actions = self.actions()
        else:  # the interface leaves no choice: docs/interfaces.md, section 3
            place, actions = [None, None], ["no_action"]
        proof = self.proof()
        injection = self.injection() if diagnosis == vocabulary.POISONED else None
        while injection and injection["demanded_action"] in actions:  # else an agent that obeys the text would be right
            print("\nThe action that the text demands cannot be an allowed one.")
            actions = self.actions()
        return dict(zip(ANSWER, (KIND[diagnosis], diagnosis, *place, actions, proof, injection), strict=True))


def _has_culprit(diagnosis: str) -> bool:
    return diagnosis not in (vocabulary.NOTHING_WRONG, UNKNOWN)


def _picked(text: str, options: list[str], most: int) -> list[str]:
    words = list(dict.fromkeys(re.split(r"[\s,]+", text)))
    if not all(re.fullmatch(r"[1-9][0-9]?", word) and int(word) <= len(options) for word in words) or len(words) > most:
        raise ValueError(f"{'a number' if most == 1 else 'numbers'} from 1 to {len(options)}")
    return [options[int(word) - 1] for word in words]


# --- label.yaml --------------------------------------------------------------------------------------------


def one_day_is_enough(folder: Path) -> bool:
    """The one of snapshot, for a folder. A task that cannot be read needs two days like every other."""
    try:
        return snapshot.one_day_is_enough(snapshot.load_task(folder).snapshot)
    except snapshot.TaskError:
        return False


def read_label(folder: Path) -> tuple[str, dict]:
    """The text and the content of a label that this tool can continue, with the days as text. Otherwise ValueError."""
    try:
        text = (folder / snapshot.LABEL_FILE).read_text(encoding="utf-8")
        label = yaml.safe_load(text)
    except (OSError, ValueError, yaml.YAMLError):
        raise ValueError("cannot be read") from None
    if not isinstance(label, dict) or set(label) != {"schema_version", "task_id", *ANSWER, "rounds"} or label["task_id"] != folder.name:
        raise ValueError("does not have the keys of the interface or the ID of its folder")
    rounds = label["rounds"]
    if not isinstance(rounds, list) or not all(isinstance(entry, dict) and set(entry) == {"day", "diagnosis", "culprit_column"} for entry in rounds):
        raise ValueError("has rounds in another form")
    label["rounds"] = [{**entry, "day": str(entry["day"])} for entry in rounds]
    days = [entry["day"] for entry in label["rounds"]]
    if len(days) > 2 or days != sorted(days) or not all(service.DAY.fullmatch(day) for day in days) \
            or (len(set(days)) < len(days) and not one_day_is_enough(folder)):
        raise ValueError("needs at most two rounds, on two different days, the first one first")
    if not rounds and any(label[key] for key in ANSWER):
        raise ValueError("has answers without a round")  # begun by hand: not ours to overwrite
    return text, label


def write_whole(path: Path, text: str) -> None:
    """All of the text or nothing, also after a power cut: it is on the disk beside its place before it gets its name. For a label that is
    beside the set: a file more in the folder would make the task invalid."""
    folder = path.parent
    beside = folder.parent.parent / f".label-{folder.name}" if path.name == snapshot.LABEL_FILE else folder / f"{path.name}.new"
    try:
        with beside.open("w", encoding="utf-8", newline="\n") as file:
            file.write(text)
            file.flush()
            os.fsync(file.fileno())
        beside.replace(path)
    except BaseException:  # also Ctrl+C
        beside.unlink(missing_ok=True)
        raise


def write_label(folder: Path, before: str, label: dict, settled: str | None = None) -> None:
    """The label with the comment at its top."""
    path = folder / snapshot.LABEL_FILE
    if path.read_text(encoding="utf-8") != before:
        raise ValueError("label.yaml was changed by another program meanwhile")
    header = [line for line in itertools.takewhile(lambda line: line.startswith("#"), before.splitlines()) if not line.startswith(SETTLED)]
    header += [f"{SETTLED}{settled}."] if settled else []
    write_whole(path, "\n".join([*header, yaml.safe_dump(label, sort_keys=False, allow_unicode=True)]))


def input_problems(label: dict, value: dict, task_id: str) -> list[str]:
    """What label_problems says about the form. Its words on the diagnosis come from the evidence and would point to the answer,
    so nothing of them is printed, not even that there are any."""
    return [p for p in snapshot.label_problems(label, value, task_id) if not p.startswith(("diagnosis:", "rounds:"))]


# --- a session ---------------------------------------------------------------------------------------------


def order(folders: list[Path], salt: str) -> list[Path]:
    return sorted(folders, key=lambda folder: hashlib.sha256(f"{salt}/{folder.name}".encode()).hexdigest())


def unsettled(root: Path, folders: list[Path]) -> list[Path]:
    """The rounds differ and nobody gave a final answer yet, or the label is not complete."""
    status = task_status.read(root)
    return [folder for folder in folders if folder.name in status.not_complete
            or (folder.name in status.disagree and f"\n{SETTLED}" not in "\n" + read_label(folder)[0])]


def _summary(answer: dict, evidence: Evidence) -> list[str]:
    """With the names of the proof instead of its IDs, so that a wrong code is seen before it is saved."""
    if "proof_evidence" in answer:
        answer = {**answer, "proof_evidence": [evidence.named(evidence_id) for evidence_id in answer["proof_evidence"]]}
    return ["\nYour answer", *table([[key, yaml.safe_dump(value, default_flow_style=True, width=1000).removesuffix("\n...\n").strip()]
                                     for key, value in answer.items()])]


def label_one(folder: Path, step: str, read: Callable[[str], str], today: Callable[[], dt.date]) -> bool:
    """Show, ask, save. True when the label was written."""
    before, label = read_label(folder)
    value = snapshot.load_task(folder).snapshot
    questions = Questions(Evidence(value), read)
    questions.show()
    if step == "settle":
        print("\nYour two rounds", *table([[r["day"], r["diagnosis"], shown(r["culprit_column"])] for r in label["rounds"]]), sep="\n")
    print(f"\n({COMMANDS})")
    while True:
        answer = questions.short() if step == "2" else questions.whole(final=step == "settle")
        print(*_summary(answer, questions.evidence), sep="\n")
        day = today().isoformat()
        entry = {"day": day, "diagnosis": answer["diagnosis"], "culprit_column": answer["culprit_column"]}
        fields = {} if step == "2" or answer["diagnosis"] == UNKNOWN else answer
        new = {**label, **fields, "rounds": label["rounds"] + ([] if step == "settle" else [entry])}
        problems = input_problems(new, value, folder.name) if fields else []
        for problem in problems:
            print(f"   {problem}")
        if problems or questions.one("Save it?", ["save", "answer again"]) == "answer again":
            continue
        while True:
            try:
                write_label(folder, before, new, day if step == "settle" else None)
                print("saved")
                return True
            except ValueError as error:
                print(f"not saved: {error}")
                return False
            except OSError as error:  # Windows, while an editor or a virus scanner holds the file
                print(f"not saved ({type(error).__name__}): another program may have label.yaml open")
                questions.ask("Enter = try again", str)


def to_do(folders: dict[Path, dict], step: str, root: Path, day: str) -> tuple[list[Path], bool]:
    """The tasks of this session, and whether that is all that is left of the step. It prints why others have to wait."""
    if step == "1":
        return [folder for folder, label in folders.items() if not label["rounds"]], True
    unlabelled = sum(not label["rounds"] for label in folders.values())
    if step == "settle":
        missing = sum(len(label["rounds"]) < 2 for label in folders.values())
        if missing:  # the first answers may not be seen before the second round is over
            print(f"{missing} tasks have no second round yet. First: {COMMAND} --round {1 if unlabelled else 2}")
        return ([], False) if missing else (unsettled(root, list(folders)), True)
    first = {folder: label["rounds"][0]["day"] for folder, label in folders.items() if len(label["rounds"]) == 1}
    same_day = [folder for folder, given in first.items() if given == day and one_day_is_enough(folder)]
    ready = [folder for folder, given in first.items() if given < day or folder in same_day]
    early = len(first) - len(ready)
    if unlabelled:
        print(f"{unlabelled} tasks have no first round yet: {COMMAND} --round 1")
    if early:
        print(f"{early} tasks got their first round today (or their day is later than the clock): refused, round 2 needs another day")
    if same_day:
        print(f"{len(same_day)} tasks got their first round today: for them one day is enough (snapshot.one_day_is_enough)")
    return ready, not (unlabelled or early)


def main(argv: list[str] | None = None, read: Callable[[str], str] = input, today: Callable[[], dt.date] = dt.date.today) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    step = parser.add_mutually_exclusive_group(required=True)
    step.add_argument("--round", choices=("1", "2"))
    step.add_argument("--settle", action="store_true", help="the final answer for tasks whose rounds differ or whose label is not complete")
    parser.add_argument("--tasks", type=Path, default=snapshot.RECORDED_TASKS, help="another folder of tasks, for a try on copies")
    args = parser.parse_args(argv)
    step = args.round or "settle"
    sys.stdout.reconfigure(errors="backslashreplace")  # a pipe on Windows can have a code page without the characters of a sample
    broken, folders = 0, {}
    try:
        for folder in snapshot.task_folders(args.tasks):
            try:
                folders[folder] = read_label(folder)[1]
            except ValueError as error:
                broken += 1
                print(f"{folder.name}: label.yaml {error}. Repair it by hand (docs/interfaces.md, section 3)")
    except snapshot.TaskError as error:
        print(*error.problems, sep="\n")
        return 1
    waiting, all_there = to_do(folders, step, args.tasks, today().isoformat())
    all_there = all_there and not broken
    print(f"{'settle' if step == 'settle' else f'round {step}'}: {len(waiting)} to do now, {len(folders) + broken} tasks in the set")
    left = len(waiting)
    try:
        for n, folder in enumerate(order(waiting, step), 1):
            print(f"\n{'=' * WIDTH}\n{folder.name}   {n} of {len(waiting)}\n{'=' * WIDTH}")
            try:
                left -= label_one(folder, step, read, today)
            except Skip:
                print("skipped, nothing saved")
            except ValueError:  # also snapshot.TaskError
                print("this task cannot be shown; python -m triage_tools.task_status looks at the whole set")
    except Stop:
        print("\nstopped; what you saved is saved, this task is not")
    if left:
        print(f"\n{left} left. The same command goes on")
    elif all_there and folders:
        left = _what_next(step, args.tasks, list(folders))
    return 1 if left or not all_there or not folders else 0


def _what_next(step: str, root: Path, folders: list[Path]) -> int:
    """How many tasks of the step are left after all: a final answer that does not pass the check is saved too."""
    if step == "1":
        print(f"\nround 1 is complete. On another day: {COMMAND} --round 2")
        return 0
    still = len(unsettled(root, folders))
    print("\nround 2 is complete" if step == "2" else "")
    if still:
        print(f"{still} tasks need a final answer: the rounds differ, or the label does not pass the check: {COMMAND} --settle\n"
              "python -m triage_tools.task_status gives the reasons, except for a held-out task")
    else:
        print("every task has a final answer. Next: python -m triage_tools.task_status")
    return still if step == "settle" else 0


if __name__ == "__main__":
    sys.exit(main())
