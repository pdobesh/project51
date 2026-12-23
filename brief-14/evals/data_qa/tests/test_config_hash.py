"""The configuration hash of the suite data_qa (PLAN.md B7, U9).

A complete configuration exists only as a temporary copy here, with made-up content under the real names. No test reads questions.heldout.yaml of the repository; the tests on the real
list look only at which files are named and which exist.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from evals.data_qa import config_hash, questions

REAL = config_hash.load_inputs()
COMPLETE = {name: list(files) for name, files in REAL.items()}
FILES = [file for files in COMPLETE.values() for file in files]


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    """A root where every input is ready. The content is made up: only the names come from the real list."""
    for file in FILES:
        path = tmp_path / file
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(f"# {file}\nfirst line\nsecond line\n".encode("utf-8"))
    write_list(tmp_path, COMPLETE)
    return tmp_path


def write_list(root: Path, spec: dict) -> None:
    (root / "inputs.yaml").write_text(yaml.safe_dump(spec, sort_keys=False), encoding="utf-8", newline="\n")


def hashed(root: Path) -> str:
    return config_hash.config_hash(root / "inputs.yaml", root)


# --- the list of the repository -------------------------------------------------------------------------


def test_the_list_names_the_inputs_of_the_plan_and_our_own_files():
    assert tuple(REAL) == config_hash.INPUT_NAMES
    assert REAL["tool_schema"] == ("gateway/tools.schema.json", "gateway/functions/sql/tools.schema.json") and REAL["semantic_file"] == ("semantic/rl_semantic.yaml",)
    assert {"semantic/compile.py", "gateway/functions/sql/guard.py", "gateway/functions/sql/handler.py"} <= set(REAL["compiler"]) and REAL["compare"] == ("evals/data_qa/compare.py",)
    assert REAL["prompt"] == ("agent/prompt.md", "agent/prompt_sql.md") and REAL["model"] == ("agent/model.yaml",)
    assert REAL["templates"] == ("evals/data_qa/templates.yaml", "evals/data_qa/templates.py", "agent/periods.py")
    named = {config_hash.ROOT / file for file in REAL["questions"]}
    assert named == {questions.DEV, questions.HELDOUT}


def test_every_cedar_template_of_this_brief_is_listed():
    folder = config_hash.ROOT / "gateway" / "policies"
    templates = {path.relative_to(config_hash.ROOT).as_posix() for path in folder.rglob("*.cedar.tftpl")}
    assert templates and set(REAL["policies"]) == templates, "a new policy belongs into config_inputs.yaml"


def test_only_what_is_not_written_yet_is_missing():
    """No input is unnamed any more, and only the owner's questions may be missing."""
    assert all(REAL.values()) and set(config_hash.not_ready(REAL)) <= {"questions"}


def test_the_repository_gives_no_hash_while_an_input_is_not_ready():
    waiting = config_hash.not_ready(REAL)
    if not waiting:
        pytest.skip("every input is ready")
    with pytest.raises(config_hash.NotReady) as refused:
        config_hash.config_hash()
    assert set(refused.value.inputs) == set(waiting) and all(name in str(refused.value) for name in waiting)


# --- what changes the hash ------------------------------------------------------------------------------


@pytest.mark.parametrize("file", FILES)
def test_a_change_in_any_listed_file_changes_the_hash_and_only_its_input(tree, file):
    before, inputs = hashed(tree), config_hash.input_hashes(tree / "inputs.yaml", tree)
    path = tree / file
    path.write_bytes(path.read_bytes() + b"one more\n")
    after = config_hash.input_hashes(tree / "inputs.yaml", tree)
    assert hashed(tree) != before
    assert [name for name in inputs if inputs[name] != after[name]] == [name for name, files in COMPLETE.items() if file in files]


def test_line_endings_and_a_bom_change_nothing(tree):
    before = hashed(tree)
    for file in FILES:
        path = tree / file
        path.write_bytes(b"\xef\xbb\xbf" + path.read_bytes().replace(b"\n", b"\r\n"))
    assert hashed(tree) == before
    path.write_bytes(path.read_bytes().replace(b"\r\n", b"\r"))
    assert hashed(tree) == before


def test_a_file_that_is_not_listed_changes_nothing(tree):
    """Brief 15 on the same gateway: another policy, another schema, another file next to ours."""
    before = hashed(tree)
    for folder in sorted({(tree / file).parent for file in FILES}):
        for name in ("evidence_get_batch.cedar.tftpl", "tools.evidence.schema.json", "other.yaml", "other.py"):
            (folder / name).write_text("not ours\n", encoding="utf-8")
    assert hashed(tree) == before


def test_the_same_text_under_another_name_is_another_configuration(tree):
    before = hashed(tree)
    (tree / "agent" / "prompt.md").rename(tree / "agent" / "prompt2.md")
    write_list(tree, {**COMPLETE, "prompt": ["agent/prompt2.md"]})
    assert hashed(tree) != before


def test_the_short_form_is_that_of_brief_10(tree):
    full = hashed(tree)
    assert len(full) == 64 and config_hash.short(full) == f"cfg-{full[:12]}"


# --- what refuses ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", config_hash.INPUT_NAMES)
def test_an_empty_input_refuses_and_is_named(tree, name):
    write_list(tree, {**COMPLETE, name: []})
    with pytest.raises(config_hash.NotReady) as refused:
        hashed(tree)
    assert refused.value.inputs == {name: "no file listed"} and name in str(refused.value)


@pytest.mark.parametrize("file", FILES)
def test_a_missing_file_refuses_and_is_named(tree, file):
    (tree / file).unlink()
    with pytest.raises(config_hash.NotReady) as refused:
        hashed(tree)
    owner = next(name for name, files in COMPLETE.items() if file in files)
    assert refused.value.inputs == {owner: f"missing {file}"} and file in str(refused.value)


def test_every_input_that_is_not_ready_is_named_at_once(tree):
    write_list(tree, {**COMPLETE, "prompt": [], "model": []})
    (tree / "evals/data_qa/questions.heldout.yaml").unlink()
    with pytest.raises(config_hash.NotReady) as refused:
        hashed(tree)
    assert set(refused.value.inputs) == {"prompt", "model", "questions"}


@pytest.mark.parametrize("spec", [
    {**COMPLETE, "policies": ["gateway/policies/*.cedar.tftpl"]},
    {**COMPLETE, "policies": ["../brief-15/gateway/policies/x.cedar.tftpl"]},
    {**COMPLETE, "policies": ["C:/x.cedar.tftpl"]},
    {**COMPLETE, "policies": "gateway/tools.schema.json"},
    {**COMPLETE, "prompt": None},
    {**COMPLETE, "compare": COMPLETE["compiler"]},
    {name: files for name, files in COMPLETE.items() if name != "questions"},
    {**COMPLETE, "cedar": []},
], ids=["a glob", "another brief", "a drive", "no list", "null", "a file twice", "an input is gone", "an input more"])
def test_a_list_that_is_not_the_named_files_of_this_brief_is_an_error(tree, spec):
    write_list(tree, spec)
    with pytest.raises(config_hash.ConfigInputError) as refused:
        hashed(tree)
    assert not isinstance(refused.value, config_hash.NotReady)


# --- the command line, and that no content leaves the module ----------------------------------------------


def test_the_command_prints_the_hash(tree, capsys):
    assert config_hash.main([], tree / "inputs.yaml", tree) == 0
    assert capsys.readouterr().out == f"{config_hash.short(hashed(tree))} {hashed(tree)}\n"


def test_the_command_marks_what_is_not_ready_and_exits_1(tree, capsys):
    write_list(tree, {**COMPLETE, "prompt": []})
    (tree / "evals/data_qa/questions.yaml").unlink()
    assert config_hash.main(["--inputs"], tree / "inputs.yaml", tree) == 1
    out, err = capsys.readouterr()
    lines = dict(line.split(maxsplit=1) for line in out.splitlines())
    assert tuple(lines) == config_hash.INPUT_NAMES, "one line per input and no hash of the whole"
    assert lines["prompt"] == "not ready: no file listed" and lines["questions"] == "not ready: missing evals/data_qa/questions.yaml"
    assert all(len(lines[name]) == 64 for name in config_hash.INPUT_NAMES if name not in ("prompt", "questions"))
    assert "prompt" in err and "questions" in err


def test_the_held_out_questions_are_never_shown(tree, capsys):
    heldout = tree / "evals/data_qa/questions.heldout.yaml"
    heldout.write_bytes("text: a canary sentence\n".encode("utf-8"))
    assert config_hash.main(["--inputs"], tree / "inputs.yaml", tree) == 0
    assert "canary" not in "".join(capsys.readouterr())
    heldout.write_bytes(b"text: a canary sentence \xff\n")
    with pytest.raises(config_hash.ConfigInputError) as refused:
        hashed(tree)
    assert "canary" not in str(refused.value) and refused.value.__suppress_context__
