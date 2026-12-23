"""No fault class name in anything that the model's side can read. What is covered and what is not on purpose
(label.yaml, the proposal schema and the prompt, which list all names so that the model can answer): see
triage_tools/leak.py.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from triage_tools import leak, schema, snapshot, vocabulary
from triage_tools.tests.helpers import IDS, evidence


@pytest.mark.parametrize("name", vocabulary.FAULT_CLASSES)
def test_a_name_is_found_in_every_spelling(name):
    first, second = name.split("_")
    spellings = [f"{first}{gap}{second}" for gap in ("_", " ", "-", "", ".", " / ", "\n", "\u200b", "\u00a0")]
    spellings += [name.upper(), first.title() + second.title(), first + second.title(), f"is{first.title()}{second.title()}Now",
                  f"x_{name}_1", f"{first.upper()} {second}", "".join(c.upper() if n % 2 else c for n, c in enumerate(name)),
                  "".join(chr(ord(c) + 0xFEE0) if c.isalpha() else c for c in name)]
    for text in spellings:
        assert leak.find(text) == [name], ascii(text)


@pytest.mark.parametrize("text", ["duplicated batches", "duplicate batch", "null explosions", "units changed", "poison records"])
def test_other_forms_of_a_name_are_found(text):
    assert len(leak.find(text)) == 1


@pytest.mark.parametrize("text", [
    "template data", "TEMPLATE DATA", "calculate data", "related data", "late_rows", "duplicate_object", "duplicate_event_id", "null_rate",
    "schema", "schema_diff", '"late", "data"', "the community changed", "poisoned", "a late batch", "nothing_wrong", "unknown"])
def test_other_words_are_not_names(text):
    assert leak.find(text) == []


def test_the_tool_schema():
    assert leak.tool_leaks() == []


def test_a_name_in_the_tool_schema_is_found(monkeypatch):
    changed = json.loads(json.dumps(schema.TOOLS))
    changed[0]["inputSchema"]["properties"]["batch_id"]["description"] += " Shows schema drift."
    monkeypatch.setattr(schema, "TOOLS", changed)
    assert leak.tool_leaks() == ["tools.schema.json.tools[0].inputSchema.properties.batch_id.description: names schema_drift"]


def test_the_task_sets(capsys):
    """Every hand-made and every recorded task. The line is printed, so an empty set is not taken for a clean one."""
    counted = {}
    for title, root in (("hand-made", snapshot.FIXTURE_TASKS), ("recorded", snapshot.RECORDED_TASKS)):
        counted[title], leaks = leak.set_leaks(root)
        assert leaks == []
    with capsys.disabled():
        print(f"\nleak test: {counted['hand-made']} hand-made tasks, {counted['recorded']} of {snapshot.RECORDED_PLANNED} recorded tasks checked")
    assert counted["hand-made"] == len(IDS)
    assert leak.main() == 0
    assert f"{counted['recorded']} of 43 recorded tasks, 0 finding(s)" in capsys.readouterr().out


# --- the check itself finds a leak in every place ----------------------------------------------------------------


@pytest.fixture
def folder(tmp_path) -> Path:
    return Path(shutil.copytree(snapshot.FIXTURE_TASKS / "t905", tmp_path / "set" / "t905"))


def write(folder: Path, value: dict) -> None:
    (folder / "evidence.json").write_text(json.dumps(value), encoding="utf-8")


def test_a_clean_copy_has_no_finding(folder):
    assert leak.set_leaks(folder.parent) == (1, [])


def test_a_name_in_a_sample_is_found_in_the_file_and_in_the_result(folder):
    value = evidence("t905")
    value["columns"]["note_text"]["samples"][0] = "Late-Data"
    write(folder, value)
    found = leak.folder_leaks(folder)
    assert "t905/evidence.json.columns.note_text.samples[0]: names late_data" in found
    assert any("get_column_stats" in f and f.endswith("untrusted_data: names late_data") for f in found)


def test_a_name_behind_an_escape_is_found(folder):
    value = evidence("t905")
    value["columns"]["note_text"]["samples"][0] = "SAMPLE"
    text = json.dumps(value).replace("SAMPLE", "unit\\u005fchange")
    assert leak.find(text) == []
    (folder / "evidence.json").write_text(text, encoding="utf-8")
    assert "t905/evidence.json.columns.note_text.samples[0]: names unit_change" in leak.folder_leaks(folder)


def test_private_data_in_a_committed_task_is_found(folder):
    """Also in a key, and the finding does not repeat it."""
    value = evidence("t905")
    value["columns"]["note_text"]["samples"][0] = "account 111122223333."
    value["columns"]["someone@example.com"] = value["columns"]["note_number"]
    found = leak.private_data(value, "x")
    assert found == ["x.columns.note_text.samples[0]: holds private data (account-id)", "x.columns: a key holds private data (email)"]
    del value["columns"]["someone@example.com"]
    write(folder, value)
    assert "t905/evidence.json.columns.note_text.samples[0]: holds private data (account-id)" in leak.folder_leaks(folder)


def test_a_forbidden_key_and_a_strange_folder_are_findings(folder):
    value = evidence("t905")
    value["batch"]["reason"] = "distribution_block"
    write(folder, value)
    assert leak.folder_leaks(folder) == ["t905/evidence.json: batch: unknown key(s) 'reason'"]
    assert leak.value_leaks({"a": [{"label_column": None}]}, "x") == ["x.a[0]: has the key label_column"]
    folder.rename(folder.parent / "late_data_1")
    assert leak.set_leaks(folder.parent) == (0, ["'late_data_1': not a task folder (t and three digits)"])


def test_a_leaking_tool_is_found(folder, monkeypatch):
    """The file is clean and the result is not: the check looks at both."""
    monkeypatch.setattr(snapshot.service.EvidenceService, "_batch_summary", lambda self, arguments: {"evidence_id": "x", "note": "upstream outage"})
    found = leak.folder_leaks(folder)
    assert found and all("get_batch_summary" in f and "names upstream_outage" in f for f in found)


def test_the_label_is_not_checked(folder):
    assert "poisoned_record" in (folder / "label.yaml").read_text(encoding="utf-8")
    assert leak.folder_leaks(folder) == []
