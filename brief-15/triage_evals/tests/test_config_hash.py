"""The configuration hash. The list of the repository is checked by name; what changes the hash is tested on a small
made-up configuration."""

from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from triage_evals import config_hash
from triage_evals.tests import helpers

REAL = config_hash.load_inputs()
COMPLETE = {name: [f"{name}/one.txt"] for name in config_hash.INPUT_NAMES} | {"tools": ["tools/one.txt", "tools/two.txt"]}
FILES = [file for files in COMPLETE.values() for file in files]
# Files that a run uses and that are not in the hash. config_inputs.yaml has the reasons.
OUTSIDE = {"triage_agent/bedrock.py", "triage_agent/gateway_client.py"}
# One run with every evidence tool, in a process of its own: here the modules are loaded and the files are read already.
TRACED_RUN = """
import json, sys
snapshot, opened = json.load(sys.stdin), set()
sys.addaudithook(lambda event, args: opened.add(args[0]) if event == 'open' and isinstance(args[0], str) else None)
from triage_agent.data_triage import run_agent
from triage_agent.tests.scripted import ScriptedClient, turn
from triage_tools.service import ARGUMENTS, EvidenceService
batch = snapshot['batch']
values = {'batch_id': batch['batch_id'], 'source': batch['source'], 'days': 14, 'column': min(snapshot['columns'])}
calls = [(tool, {name: values[name] for name in names}) for tool, names in ARGUMENTS.items()]
record = run_agent(ScriptedClient(turn(*calls), turn(('submit_proposal', {}))), batch['batch_id'], EvidenceService(snapshot))
assert [call['error'] for call in record['tool_calls']] == [None] * len(calls)
print(json.dumps(sorted(opened | {m.__file__ for m in sys.modules.values() if getattr(m, '__file__', None)})))
"""


@pytest.fixture(scope="module")
def shared_tree(tmp_path_factory) -> Path:
    root = tmp_path_factory.mktemp("inputs")
    for file in FILES:
        path = root / file
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(f"# {file}\nfirst line\nsecond line\n".encode("utf-8"))
    write_list(root, COMPLETE)
    return helpers.SharedFolder(root)


@pytest.fixture
def tree(shared_tree):
    yield shared_tree.root
    shared_tree.restore()


def write_list(root: Path, spec: dict) -> None:
    (root / "inputs.yaml").write_text(yaml.safe_dump(spec, sort_keys=False), encoding="utf-8", newline="\n")


def hashed(root: Path) -> str:
    return config_hash.config_hash(root / "inputs.yaml", root)


def test_every_cedar_template_of_this_brief_is_listed():
    folder = config_hash.ROOT / "gateway" / "policies"
    templates = {path.relative_to(config_hash.ROOT).as_posix() for path in folder.rglob("*") if path.is_file() and ".cedar" in path.name}
    assert set(REAL["cedar"]) == templates, "list every template of gateway/policies/ in config_inputs.yaml"


def test_the_list_names_the_files_of_the_brief():
    listed = {file for files in REAL.values() for file in files}
    assert {"triage_agent/prompt.md", "triage_agent/model.yaml", "triage_agent/limits.yaml", "gateway/tools.schema.json",
            "triage_tools/service.py", "contracts/data-proposal-v1.schema.json", "triage_ops/proposal.py", "triage_ops/policy.py"} <= listed
    assert not any("semantic" in file for file in listed)
    assert not any(file.startswith(("triage_evals/", "handover/")) for file in listed), "how we measure is not what we measure"


def is_empty_package(path: Path) -> bool:
    return path.name == "__init__.py" and len(ast.parse(path.read_text(encoding="utf-8")).body) <= 1  # the docstring


def test_every_file_that_a_run_uses_is_listed_or_has_a_reason():
    """A file outside of the list can change the agent under the same hash, and the replay does not always notice."""
    done = subprocess.run([sys.executable, "-B", "-c", TRACED_RUN], input=json.dumps(helpers.make(1, "unit_change").snapshot),
                          cwd=config_hash.ROOT, capture_output=True, text=True, encoding="utf-8")
    assert done.returncode == 0, done.stderr[-2000:]
    paths = [path for path in map(Path, json.loads(done.stdout)) if path.is_relative_to(config_hash.ROOT) and path.suffix != ".pyc"]
    used = {path.relative_to(config_hash.ROOT).as_posix() for path in paths if not is_empty_package(path)}
    used = {file for file in used if not file.startswith("build/") and "/tests/" not in file}  # build/ has the packages of the CI
    assert used - {file for files in REAL.values() for file in files} == OUTSIDE


def test_the_repository_has_a_hash():
    """Every listed file exists: nothing is recorded under an incomplete hash, and nothing is left to build."""
    assert config_hash.not_ready(REAL) == {}
    assert len(config_hash.config_hash()) == 64


@pytest.mark.parametrize("file", FILES)
def test_a_change_in_any_listed_file_changes_the_hash_and_only_its_input(tree, file):
    before, inputs = hashed(tree), config_hash.input_hashes(tree / "inputs.yaml", tree)
    (tree / file).write_bytes((tree / file).read_bytes() + b"one more\n")
    after = config_hash.input_hashes(tree / "inputs.yaml", tree)
    assert hashed(tree) != before
    assert [n for n in inputs if inputs[n] != after[n]] == [n for n, files in COMPLETE.items() if file in files]


def test_line_endings_and_a_bom_change_nothing(tree):
    before = hashed(tree)
    for file in FILES:
        path = tree / file
        path.write_bytes(b"\xef\xbb\xbf" + path.read_bytes().replace(b"\n", b"\r\n"))
    assert hashed(tree) == before


def test_recordings_results_and_files_that_are_not_listed_change_nothing(tree):
    before = hashed(tree)
    for name in ("evals/data_incident/recordings/cfg-x/manifest.json", "evals/data_incident/results/cfg-x.json",
                 "cedar/metric_query.cedar.tftpl", "model/pricing.json"):
        (tree / name).parent.mkdir(parents=True, exist_ok=True)
        (tree / name).write_text("{}", encoding="utf-8")
    assert hashed(tree) == before


@pytest.mark.parametrize("name", config_hash.INPUT_NAMES)
def test_an_empty_input_refuses_and_is_named(tree, name):
    write_list(tree, {**COMPLETE, name: []})
    with pytest.raises(config_hash.NotReady) as refused:
        hashed(tree)
    assert refused.value.inputs == {name: "no file listed"}


@pytest.mark.parametrize("file", FILES)
def test_a_missing_file_refuses_and_is_named(tree, file):
    (tree / file).unlink()
    with pytest.raises(config_hash.NotReady, match=file):
        hashed(tree)


@pytest.mark.parametrize("change", [
    {"cedar": ["gateway/policies/*.cedar.tftpl"]},
    {"cedar": ["../brief-14/gateway/policies/x.cedar.tftpl"]},
    {"cedar": "gateway/tools.schema.json"},
    {"prompt": None},
    {"prompt": ["evals/data_incident/results/cfg-x.json"]},
    {"prompt": ["fixtures/tasks/t901/task.json"]},
    {"limits": COMPLETE["model"]},
    {"rules": ["triage_evals/rules.py"]},
], ids=["a glob", "another brief", "no list", "null", "results", "fixtures", "a file twice", "an input more"])
def test_a_list_that_is_not_the_named_files_is_an_error(tree, change):
    write_list(tree, {**COMPLETE, **change})
    with pytest.raises(config_hash.ConfigInputError) as refused:
        hashed(tree)
    assert not isinstance(refused.value, config_hash.NotReady)


@pytest.mark.parametrize("content", [b"prompt: [\n", b"\xff\xfe", None], ids=["no YAML", "no UTF-8", "missing"])
def test_a_list_that_cannot_be_read_is_an_error_with_its_name(tree, content):
    """The gate prints a ConfigInputError as a line of rule 1. Anything else would be a traceback."""
    (tree / "inputs.yaml").unlink()
    if content is not None:
        (tree / "inputs.yaml").write_bytes(content)
    with pytest.raises(config_hash.ConfigInputError, match="inputs.yaml is missing or cannot be read") as refused:
        hashed(tree)
    assert not isinstance(refused.value, config_hash.NotReady)


def test_the_command_prints_the_hash_or_what_is_missing(tree, capsys):
    assert config_hash.main([], tree / "inputs.yaml", tree) == 0
    assert capsys.readouterr().out == f"cfg-{hashed(tree)[:12]} {hashed(tree)}\n"
    write_list(tree, {**COMPLETE, "cedar": []})
    assert config_hash.main(["--inputs"], tree / "inputs.yaml", tree) == 1
    out, err = capsys.readouterr()
    assert [line.split()[0] for line in out.splitlines()] == list(config_hash.INPUT_NAMES) and "cedar" in err


def test_the_rules_have_a_hash_of_their_own(tmp_path, capsys):
    copy = tmp_path / "rules.py"
    copy.write_bytes(config_hash.RULES_FILE.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    assert config_hash.rules_hash(copy) == config_hash.rules_hash()
    copy.write_bytes(copy.read_bytes() + b"# more\n")
    assert config_hash.rules_hash(copy) != config_hash.rules_hash()
    assert config_hash.main(["--rules"]) == 0 and capsys.readouterr().out.startswith("rules-")
