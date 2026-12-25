"""The results table (PLAN.md B5) and the gate (B7), on a finished evaluation of made-up questions."""

from __future__ import annotations

import dataclasses
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from evals.data_qa import config_hash, gate, results, run, scoreboard
from evals.data_qa.questions import QuestionError
from evals.data_qa.tests.scripted import MARKS, Gateway, Model, make_loop, make_suite, sql_scripts

SCRIPT = config_hash.ROOT / "ci" / "data_qa_gate.sh"


@pytest.fixture(scope="module")
def evaluated(tmp_path_factory, model, duck):
    done = make_suite(tmp_path_factory.mktemp("evaluated"), model)
    return done, run.live(done, Model(), Gateway(model, duck), log=lambda line: None)


@pytest.fixture(scope="module")
def evaluated_with_f(evaluated, tmp_path_factory, model, duck):
    """The same evaluation after the second pass, arm F."""
    folder = tmp_path_factory.mktemp("evaluated-with-f")
    done = dataclasses.replace(evaluated[0], recordings=folder / "recordings", results=folder / "results")
    shutil.copytree(evaluated[0].recordings, done.recordings)
    return done, run.live(done, Model(sql_scripts()), Gateway(model, duck, principal="rl-data-eval"), free_sql=True, log=lambda line: None)


@pytest.fixture
def world(evaluated, tmp_path):
    """A copy of the evaluation with a README that fits: a test may break it."""
    return _copy(evaluated, tmp_path)


@pytest.fixture
def world_with_f(evaluated_with_f, tmp_path):
    return _copy(evaluated_with_f, tmp_path)


def _copy(evaluated, tmp_path):
    suite, body = evaluated
    copy = dataclasses.replace(suite, recordings=tmp_path / "recordings", results=tmp_path / "results")
    shutil.copytree(suite.recordings, copy.recordings)
    shutil.copytree(suite.results, copy.results)
    readme = tmp_path / "README.md"
    readme.write_text(f"# Title\n\nBefore.\n\n{scoreboard.block(body)}\n\nAfter.\n", encoding="utf-8", newline="\n")
    return copy, body, readme


def verdict(suite, readme, capsys, **changes) -> tuple[int, str]:
    load = changes.pop("load", lambda: suite)
    code = gate.main(load, readme=readme, recordings_folder=suite.recordings, results_folder=suite.results, **changes)
    out = capsys.readouterr().out
    assert not any(mark in out for mark in MARKS)
    return code, out


# --- the table --------------------------------------------------------------------------------------------


def test_the_table_has_the_columns_and_the_footer_of_the_brief(evaluated):
    text = scoreboard.render(evaluated[1])
    assert scoreboard.AUTHORS in text
    brief = (config_hash.ROOT / "BRIEF.md").read_text(encoding="utf-8")
    header = text.splitlines()[0].strip("| ").split(" | ")
    assert "\t".join(header) in brief and f'Footer: "{scoreboard.FOOTER}"' in brief and scoreboard.FOOTER in text


def test_the_table_counts_questions_and_keeps_the_held_out_ones_apart(evaluated):
    lines = scoreboard.render(evaluated[1]).splitlines()
    assert lines[2].startswith("| T: templates | 3 of 5 | 3 of 5 | 0 of 5 | 2 of 2 | 0 of 1 | 3 | 9,000,000 | 0.00001")
    assert lines[3].startswith("| R: agent | 4 of 5 | 3 of 5 | 2 of 5 | 1 of 2 | 1 of 1 | 7 | 21,000,000 | ")
    assert lines[4].startswith("| H: templates, then agent | 4 of 5 | 4 of 5 | 1 of 5 | 2 of 2 | 1 of 1 | ")
    held = lines[next(number for number, line in enumerate(lines) if line.startswith("Held-out questions, 2 of the 5")):]
    assert held[4:7] == ["| T: templates | 1 of 2 | 1 of 2 | 0 of 2 |", "| R: agent | 1 of 2 | 1 of 2 | 1 of 2 |", "| H: templates, then agent | 1 of 2 | 1 of 2 | 1 of 2 |"]
    assert "%" not in "\n".join(lines) and not any(mark in "\n".join(lines) for mark in MARKS)


def test_the_table_says_which_prices_were_checked(evaluated):
    text = scoreboard.render(evaluated[1])
    assert "Model: prices of 2026-12-11." in text
    athena = json.loads(results.PRICING.read_text(encoding="utf-8"))["athena"]
    assert ("a price not yet checked" in text) == (athena["source"]["publication_date"] is None)


def test_no_correct_answer_has_no_price_and_a_run_without_an_answer_is_told(evaluated):
    body = json.loads(json.dumps(evaluated[1]))
    body["arms"]["R"]["all"].update(correct_all=0, usd_per_correct_answer=None, no_answer_trials={"step_budget": 2, "refused_tool_failed": 1})
    text = scoreboard.render(body)
    assert "no correct answer" in text and "R 3 of 15" in text


def test_without_results_the_block_is_one_sentence():
    assert scoreboard.block(None).splitlines() == [scoreboard.START, scoreboard.NO_RESULTS, scoreboard.END]
    assert scoreboard.NO_RESULTS.count(".") == 1


def test_the_readme_changes_only_between_the_markers(world):
    _, body, readme = world
    scoreboard.write(None, readme)
    text = readme.read_text(encoding="utf-8")
    assert text == f"# Title\n\nBefore.\n\n{scoreboard.block(None)}\n\nAfter.\n" and not scoreboard.matches(body, readme)
    scoreboard.write(body, readme)
    assert scoreboard.matches(body, readme)
    readme.write_bytes(readme.read_bytes().replace(b"\n", b"\r\n"))
    assert scoreboard.matches(body, readme), "a Windows checkout"
    for broken in ("no markers", scoreboard.END + scoreboard.START, scoreboard.block(None) * 2):
        readme.write_text(broken, encoding="utf-8")
        with pytest.raises(scoreboard.ReadmeError):
            scoreboard.write(body, readme)


# --- the gate -----------------------------------------------------------------------------------------------


def test_the_gate_passes_on_a_complete_evaluation(world, capsys):
    suite, _, readme = world
    code, out = verdict(suite, readme, capsys)
    assert code == 0 and [line.split()[1] for line in out.splitlines()[:-1]] == ["inputs:", "recordings:", "replay:", "results:", "readme:"]
    assert out.splitlines()[-1].startswith("data_qa gate: passed.")


def _drop_one(suite, readme):
    (suite.folder / "heldout" / "H" / "q912-t3.json").unlink()


def _add_a_fourth_trial(suite, readme):
    shutil.copy(suite.folder / "dev" / "R" / "q902-t1.json", suite.folder / "dev" / "R" / "q902-t4.json")


def _break_one(suite, readme):
    (suite.folder / "dev" / "T" / "q901-t1.json").write_text("{", encoding="utf-8")


def _better_answer(suite, readme):
    """The run of R that delivered a wrong number is made to look like a refusal."""
    path = suite.folder / "dev" / "R" / "q902-t3.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["answer"].update(status="refused", evidence_id=None)
    path.write_text(json.dumps(document), encoding="utf-8")


def _drop_the_results(suite, readme):
    suite.results_file.unlink()


def _nicer_results(suite, readme):
    body = json.loads(suite.results_file.read_text(encoding="utf-8"))
    body["arms"]["R"]["all"]["wrong_number"] = 0
    results.write(body, suite.results_file)


def _nicer_readme(suite, readme):
    text = readme.read_text(encoding="utf-8")
    assert "| 2 of 5 | 1 of 2 | 1 of 1 | 7 |" in text
    readme.write_text(text.replace("| 2 of 5 | 1 of 2 | 1 of 1 | 7 |", "| 0 of 5 | 1 of 2 | 1 of 1 | 7 |"), encoding="utf-8")


def _no_markers(suite, readme):
    readme.write_text("# Title\n", encoding="utf-8")


@pytest.mark.parametrize(("change", "rule"), [
    (_drop_one, "recordings"), (_add_a_fourth_trial, "recordings"), (_break_one, "recordings"), (_better_answer, "replay"),
    (_drop_the_results, "results"), (_nicer_results, "results"), (_nicer_readme, "readme"), (_no_markers, "readme"),
])
def test_the_gate_fails_on_what_does_not_fit(world, capsys, change, rule):
    suite, _, readme = world
    change(suite, readme)
    code, out = verdict(suite, readme, capsys)
    assert code == 1 and out.splitlines()[-1] == f"data_qa gate: FAILED at {rule}." and f"FAIL {rule}: " in out


def test_a_changed_input_without_new_recordings_fails(world, capsys):
    """Another hash has another folder: the old recordings do not count for it."""
    suite, _, readme = world
    code, out = verdict(dataclasses.replace(suite, config_hash="cd" * 32), readme, capsys)
    assert code == 1 and "45 of 45 runs of cfg-cdcdcdcdcdcd are not recorded" in out and "FAILED at recordings" in out


def test_a_changed_loop_or_price_fails_although_the_hash_is_the_same(world, capsys):
    suite, _, readme = world
    code, out = verdict(dataclasses.replace(suite, agent_run=make_loop("prompt 2")), readme, capsys)
    assert code == 1 and "FAILED at replay" in out
    dearer = json.loads(json.dumps(suite.prices))
    dearer["athena"]["usd_per_tb_scanned"] = "6.00"
    code, out = verdict(dataclasses.replace(suite, prices=dearer), readme, capsys)
    assert code == 1 and "FAILED at results, readme" in out


# --- the gate and arm F ---------------------------------------------------------------------------------------


def lines_of(out: str) -> dict[str, str]:
    """Per rule its line, without the verdict."""
    return {line.split(": ")[0]: line.split(": ", 1)[1] for line in out.splitlines()[:-1]}


def _delete_arm_f(suite):
    for split in ("dev", "heldout"):
        shutil.rmtree(suite.folder / split / "F")


@pytest.mark.parametrize(("which", "runs"), [("world", "45 runs of cfg-abababababab, arms T, R, H"), ("world_with_f", "60 runs of cfg-abababababab, arms T, R, H, F")])
def test_the_gate_passes_without_arm_f_and_with_a_complete_one(request, capsys, which, runs):
    suite, _, readme = request.getfixturevalue(which)
    code, out = verdict(suite, readme, capsys)
    assert code == 0 and list(lines_of(out)) == ["PASS inputs", "PASS recordings", "PASS replay", "PASS results", "PASS readme"]
    assert lines_of(out)["PASS recordings"] == runs


@pytest.mark.parametrize("split", ["dev/F/q902-t2.json", "heldout/F/q911-t1.json"])
def test_one_missing_recording_of_arm_f_fails_and_names_its_pass(world_with_f, capsys, split):
    suite, _, readme = world_with_f
    (suite.folder / split).unlink()
    code, out = verdict(suite, readme, capsys)
    said = lines_of(out)["FAIL recordings"]
    assert code == 1 and out.splitlines()[-1] == "data_qa gate: FAILED at recordings."
    assert said.startswith("1 of 60 runs of cfg-abababababab are not recorded: arm F has begun, so all its runs are required.")
    assert "run --live --resume --free-sql, or deletes the folders of arm F" in said and "an input changed" not in said


def test_a_missing_run_of_each_pass_names_both_commands(world_with_f, capsys):
    suite, _, readme = world_with_f
    for path in ("dev/F/q902-t2.json", "dev/R/q902-t2.json"):
        (suite.folder / path).unlink()
    said = lines_of(verdict(suite, readme, capsys)[1])["FAIL recordings"]
    assert said.startswith("2 of 60") and "run --live --resume, then python -m evals.data_qa.run --live --resume --free-sql" in said


def test_a_fourth_trial_of_arm_f_belongs_to_no_run(world_with_f, capsys):
    suite, _, readme = world_with_f
    shutil.copy(suite.folder / "dev" / "F" / "q902-t1.json", suite.folder / "dev" / "F" / "q902-t4.json")
    code, out = verdict(suite, readme, capsys)
    assert code == 1 and lines_of(out)["FAIL recordings"] == "1 files belong to no run of the plan, first: dev/F/q902-t4.json"


def test_arm_f_cannot_lose_its_recordings_and_keep_its_results(world_with_f, evaluated, capsys):
    suite, _, readme = world_with_f
    _delete_arm_f(suite)
    code, out = verdict(suite, readme, capsys)
    assert code == 1 and out.splitlines()[-1] == "data_qa gate: FAILED at results, readme."
    assert lines_of(out)["FAIL results"].startswith("cfg-abababababab.json holds arm F, but its recordings are gone: restore them")
    # Taken out whole, it is the evaluation of three arms again.
    results.write(evaluated[1], suite.results_file)
    scoreboard.write(evaluated[1], readme)
    assert verdict(suite, readme, capsys)[0] == 0


def test_the_readme_must_have_the_row_of_arm_f(world_with_f, capsys):
    suite, _, readme = world_with_f
    text = readme.read_text(encoding="utf-8")
    rows = [line for line in text.splitlines(keepends=True) if line.startswith("| F: agent with free SQL |")]
    assert len(rows) == 2, "all questions, and the held-out ones"
    readme.write_text(text.replace(rows[0], ""), encoding="utf-8", newline="\n")
    code, out = verdict(suite, readme, capsys)
    assert code == 1 and out.splitlines()[-1] == "data_qa gate: FAILED at readme."
    assert lines_of(out)["FAIL readme"].startswith("README.md holds another block")


@pytest.mark.parametrize("stored", ["[]", '{"arms": 3}', "null"])
def test_a_results_file_of_another_shape_fails_and_does_not_break_the_gate(world, capsys, stored):
    suite, _, readme = world
    suite.results_file.write_text(stored, encoding="utf-8")
    code, out = verdict(suite, readme, capsys)
    assert code == 1 and "FAILED at results." in out


# --- before the first evaluation ------------------------------------------------------------------------------


def waiting(**inputs):
    def load():
        raise config_hash.NotReady(inputs)
    return load


NO_QUESTIONS = waiting(questions="missing evals/data_qa/questions.yaml, evals/data_qa/questions.heldout.yaml")


@pytest.fixture
def nothing(tmp_path, model):
    """A repository before the first evaluation: no question file, no recording, no results."""
    readme = tmp_path / "README.md"
    readme.write_text(f"Text.\n\n{scoreboard.block(None)}\n", encoding="utf-8", newline="\n")
    return make_suite(tmp_path / "set", model, heldout=False), readme, {"question_files": (tmp_path / "questions.yaml", tmp_path / "questions.heldout.yaml")}


def test_before_the_questions_exist_the_gate_passes_and_says_that_nothing_was_evaluated(nothing, capsys):
    suite, readme, files = nothing
    code, out = verdict(suite, readme, capsys, load=NO_QUESTIONS, **files)
    assert code == 0 and "NOT EVALUATED: the owner has not written the questions" in out.splitlines()[-1]


def test_then_the_readme_must_say_so_too(nothing, evaluated, capsys):
    suite, readme, files = nothing
    readme.write_text(scoreboard.block(evaluated[1]), encoding="utf-8", newline="\n")
    assert verdict(suite, readme, capsys, load=NO_QUESTIONS, **files)[0] == 1


@pytest.mark.parametrize("left", ["a question file", "a recording", "a results file"])
def test_the_exception_ends_with_the_first_trace_of_an_evaluation(nothing, capsys, left):
    suite, readme, files = nothing
    path = {"a question file": files["question_files"][1], "a recording": suite.recordings / "cfg-x" / "dev" / "T" / "q001-t1.json", "a results file": suite.results / "cfg-x.json"}[left]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{}", encoding="utf-8")
    code, out = verdict(suite, readme, capsys, load=NO_QUESTIONS, **files)
    assert code == 1 and "FAILED at inputs" in out


def test_questions_that_are_not_valid_fail(world, capsys):
    suite, _, readme = world

    def load():
        raise QuestionError("questions.yaml: q003: gold rows of different widths")
    code, out = verdict(suite, readme, capsys, load=load)
    assert code == 1 and "q003" in out and "FAILED at inputs" in out


# --- the script of the job -----------------------------------------------------------------------------------------


BASH = shutil.which("bash")


@pytest.mark.skipif(BASH is None or "system32" in BASH.lower(), reason="no bash, or only the one of WSL")
def test_the_script_refuses_aws_variables():
    """The variable is a harmless one: any AWS_* variable must stop the job."""
    done = subprocess.run([BASH, SCRIPT.as_posix(), "--no-install"], capture_output=True, text=True, timeout=300,
                          env={**os.environ, "AWS_REGION": "eu-north-1"})
    assert done.returncode == 1 and "AWS_REGION" in done.stderr and "data_qa gate" not in done.stdout


def test_the_script_is_the_offline_script_with_another_check():
    """The two jobs must refuse the same things. A rule added to one is missing in the other: this test tells."""
    def guards(path: Path) -> list[str]:
        text = path.read_text(encoding="utf-8").replace(path.name, "SCRIPT").replace("ci-venv", "VENV").replace("gate-venv", "VENV")
        return [line for line in text.splitlines() if "env |" in line or "find_spec" in line or "install_dbt.sh" in line or "version_info" in line]
    assert guards(SCRIPT) == guards(SCRIPT.with_name("offline.sh")) and len(guards(SCRIPT)) == 4
    install = SCRIPT.with_name("install_dbt.sh").read_text(encoding="utf-8")
    assert [line for line in install.splitlines() if "pip install" in line] == ['pip=("$python" -m pip install --quiet --disable-pip-version-check --require-hashes --no-deps)']
    assert "--no-build-isolation" in install and "pip install" not in SCRIPT.read_text(encoding="utf-8")
