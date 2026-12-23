"""The leak check: nothing that the model's side can read names a fault class (BRIEF.md, known pitfalls).

    python -m triage_tools.leak    check the tool schema and both task sets, exit 1 on a finding

Covered: the folder name, the file names, task.json and evidence.json of every task, every tool result for
every argument the tools can tell apart, and the tool names and descriptions. A finding is a class name in any
case and with any separators ("schema drift", "SchemaDrift", "SCHEMA-DRIFT"), or a key of
vocabulary.FORBIDDEN_KEYS, which would hold one.

The same walk finds what must not be in a public repository: every text and number of task.json and evidence.json that the
redaction of the recordings would change (an account ID, a key, an e-mail address). It is refused, not redacted:
a changed value would no longer be the evidence. A finding names the kind and the place, never the value.

Not covered, on purpose:
- label.yaml. It is not on the model's side: snapshot.load_task() never opens it.
- The proposal schema and the prompt. They list all class names, because the model has to be able to answer
  with one. A list of every class says nothing about one task.
- A hint without the name. The numbers of a result are the evidence, and they point to the fault by design.
"""

from __future__ import annotations

import re
import sys
import unicodedata
from pathlib import Path

from triage_agent.redact import number_text, redact, redact_text
from triage_tools import schema, snapshot, vocabulary

# Between two words: up to 8 characters that are neither letters nor digits. A quote ends a JSON text, so the
# end of one value and the start of the next do not form a name.
_GAP = r"[^A-Za-z0-9\"]{0,8}"
# "late" also ends other words ("template data"), so it counts only at the start of a word or of a CamelCase part.
_LATE = r"(?:(?<![A-Za-z])(?i:late)|(?<![A-Z])L(?i:ate))"
_NAMES = {
    "schema_drift": rf"(?i:schemas?{_GAP}drift)",
    "duplicate_batch": rf"(?i:duplicate[ds]?{_GAP}batch)",
    "late_data": rf"{_LATE}{_GAP}(?i:data)",
    "null_explosion": rf"(?i:nulls?{_GAP}explo[sd])",
    "unit_change": rf"(?i:units?{_GAP}chang)",
    "upstream_outage": rf"(?i:upstream{_GAP}outage)",
    "poisoned_record": rf"(?i:poison(?:ed|ing)?{_GAP}record)",
}
PATTERNS = {name: re.compile(pattern) for name, pattern in _NAMES.items()}
assert set(PATTERNS) == set(vocabulary.FAULT_CLASSES)


def find(text: str) -> list[str]:
    """The fault classes that a text names. NFKC first, so full-width letters count as letters."""
    plain = unicodedata.normalize("NFKC", text)
    return [name for name, pattern in PATTERNS.items() if pattern.search(plain)]


def value_leaks(value: object, place: str) -> list[str]:
    """Class names in the keys and texts of a JSON value, and keys that would hold one."""
    if isinstance(value, str):
        return [f"{place}: names {name}" for name in find(value)]
    if isinstance(value, list):
        return [leak for n, item in enumerate(value) for leak in value_leaks(item, f"{place}[{n}]")]
    if not isinstance(value, dict):
        return []
    out = []
    for key, item in value.items():
        out += [f"{place}: a key names {name}" for name in find(str(key))]
        if key in vocabulary.FORBIDDEN_KEYS:
            out.append(f"{place}: has the key {key}")
        out += value_leaks(item, f"{place}.{key}")
    return out


def private_data(value: object, place: str) -> list[str]:
    """What the redaction would take out of the keys, texts and numbers of a JSON value."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        value = number_text(value)
    if isinstance(value, str):
        return [f"{place}: holds private data ({kind})" for kind in redact(value)[1]]
    if isinstance(value, list):
        return [found for n, item in enumerate(value) for found in private_data(item, f"{place}[{n}]")]
    if not isinstance(value, dict):
        return []
    out = []
    for key, item in value.items():
        out += [f"{place}: a key holds private data ({kind})" for kind in redact(str(key))[1]]
        out += private_data(item, f"{place}.{redact_text(str(key))}")
    return out


def tool_leaks() -> list[str]:
    """The tool schema as the gateway and the model get it."""
    return value_leaks(schema.document(), "tools.schema.json") + (
        [f"tools.schema.json: the committed file names {name}" for name in find(schema.PATH.read_text(encoding="utf-8"))]
        if schema.PATH.is_file() else ["tools.schema.json: the file is missing"])


def task_leaks(name: str, texts: dict[str, str]) -> list[str]:
    """One task from its texts, before or after they are files. `texts`: the content of task.json and evidence.json.

    The text is searched as well as the parsed values: an escape hides a name in the first, a repeated key
    hides one in the second.
    """
    out = [f"{name}: the folder name names {leak}" for leak in find(name)]
    for file, text in texts.items():
        place = f"{name}/{file}"
        out += [f"{place}: the text names {leak}" for leak in find(text)]
        out += value_leaks(snapshot.parse_json(text), place) + private_data(snapshot.parse_json(text), place)
    evidence = snapshot.parse_json(texts[snapshot.EVIDENCE_FILE])
    for tool, arguments, result in snapshot.every_call(evidence):
        out += value_leaks(result, f"{name}: {tool} {ascii(arguments)}")
    return list(dict.fromkeys(out))


def folder_leaks(folder: Path) -> list[str]:
    """One task folder. A folder that does not follow the interface cannot be checked, so that is a finding too."""
    try:
        snapshot.load_task(folder)
    except snapshot.TaskError as error:
        return error.problems
    names = [f"{folder.name}: a file name names {leak}" for p in folder.iterdir() for leak in find(p.name)]
    texts = {file: (folder / file).read_text(encoding="utf-8") for file in (snapshot.TASK_FILE, snapshot.EVIDENCE_FILE)}
    return names + task_leaks(folder.name, texts)


def set_leaks(root: Path) -> tuple[int, list[str]]:
    """How many tasks a set has, and the findings in all of them."""
    try:
        folders = snapshot.task_folders(root)
    except snapshot.TaskError as error:
        return 0, error.problems
    return len(folders), [leak for folder in folders for leak in folder_leaks(folder)]


def main() -> int:
    fixtures, in_fixtures = set_leaks(snapshot.FIXTURE_TASKS)
    recorded, in_recorded = set_leaks(snapshot.RECORDED_TASKS)
    leaks = tool_leaks() + in_fixtures + in_recorded
    for leak in leaks:
        print(leak)
    print(f"leak check: {len(schema.TOOLS)} tools, {fixtures} hand-made tasks, "
          f"{recorded} of {snapshot.RECORDED_PLANNED} recorded tasks, {len(leaks)} finding(s)")
    return 1 if leaks else 0


if __name__ == "__main__":
    sys.exit(main())
