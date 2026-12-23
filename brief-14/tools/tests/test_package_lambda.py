"""tools/package_lambda.py: reproducible zips that run on their own.

Nothing is downloaded. The wheels are fakes, zipped here from the sqlglot and PyYAML that the tests run with, so
the function is imported with the real packages and with nothing else."""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import io
import json
import re
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from tools import package_lambda as pkg

PINS = pkg.requirements()


def fake_wheel(folder: Path, name: str, files: dict[str, bytes]) -> str:
    """Write a wheel and return its SHA-256."""
    path = folder / name
    with zipfile.ZipFile(path, "w") as archive:
        for entry, data in files.items():
            archive.writestr(entry, data)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def installed(package: str) -> dict[str, bytes]:
    root = Path(importlib.util.find_spec(package).origin).parent
    return {f"{package}/{p.relative_to(root).as_posix()}": p.read_bytes() for p in root.rglob("*") if p.is_file() and "__pycache__" not in p.parts}


@pytest.fixture(scope="module")
def wheels(tmp_path_factory) -> tuple[Path, dict]:
    """A folder with the two wheels, and pins that name their hashes."""
    folder = tmp_path_factory.mktemp("wheels")
    yaml_version, sqlglot_version = PINS["pyyaml"][0], PINS["sqlglot"][0]
    hashes = {
        "pyyaml": fake_wheel(folder, f"pyyaml-{yaml_version}-cp312-cp312-manylinux_2_28_aarch64.whl",
                             {**installed("yaml"), "yaml/_yaml.cpython-312-aarch64-linux-gnu.so": b"\x7fELF", "_yaml/__init__.py": b"", "PyYAML.dist-info/RECORD": b""}),
        "sqlglot": fake_wheel(folder, f"sqlglot-{sqlglot_version}-py3-none-any.whl", {**installed("sqlglot"), "sqlglot.dist-info/RECORD": b""}),
    }
    return folder, {name: (PINS[name][0], frozenset({digest})) for name, digest in hashes.items()}


@pytest.fixture(scope="module")
def metric_zip(wheels) -> bytes:
    folder, pins = wheels
    return pkg.write_zip(pkg.entries("metric", folder, pins))


@pytest.fixture(scope="module")
def boundary_zip() -> bytes:
    return pkg.write_zip(pkg.entries("boundary"))


def unpack(data: bytes, folder: Path) -> Path:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        archive.extractall(folder)
    return folder


def run_alone(tree: Path, code: str) -> dict:
    """Run code with the standard library and the unpacked zip only: -I ignores the working folder and PYTHON*
    variables, -S leaves out site-packages. Returns the JSON of the last printed line."""
    done = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", f"import sys\nsys.path.insert(0, {str(tree)!r})\n{code}"],
                          capture_output=True, text=True, check=False, cwd=tree)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


# A stand-in for the boto3 of the runtime. It answers the calls of one successful query.
FAKE_BOTO3 = """
import types
calls = []

class Client:
    def __init__(self, service):
        self.service = service

    def __getattr__(self, operation):
        def call(**arguments):
            calls.append(f"{self.service}.{operation}")
            return ANSWERS[operation]
        return call

ANSWERS = {
    "get_parameters": {"Parameters": [
        {"Name": "/rl/data/agent/enabled", "Value": "true"},
        {"Name": "/rl/data/serve/release", "Value": '{"serve_release_id": "r1", "snapshots": {}}'},
    ]},
    "transact_write_items": {},
    "update_item": {},
    "start_query_execution": {"QueryExecutionId": "q-1"},
    "get_query_execution": {"QueryExecution": {"Status": {"State": "SUCCEEDED"}, "Statistics": {"DataScannedInBytes": 5}}},
    "get_query_results": {"ResultSet": {"Rows": [{"Data": [{"VarCharValue": "drill_runs"}]}, {"Data": [{"VarCharValue": "7"}]}]}},
}
boto3, botocore, config = types.ModuleType("boto3"), types.ModuleType("botocore"), types.ModuleType("botocore.config")
boto3.client = lambda service, config=None: Client(service)
config.Config = lambda **settings: settings
sys.modules.update({"boto3": boto3, "botocore": botocore, "botocore.config": config})
"""


def test_the_metric_handler_answers_from_the_zip_alone(metric_zip, tmp_path):
    tree = unpack(metric_zip, tmp_path)
    body = run_alone(tree, FAKE_BOTO3 + """
import json, os
from types import SimpleNamespace as NS
sys.modules["jsonschema"] = None  # not in the zip, so an import of it must fail here
os.environ["BUDGET_TABLE"] = "rl-data-agent-budget"
from gateway.functions.metric.handler import lambda_handler

def ask(tool, event):
    return lambda_handler(event, NS(client_context=NS(custom={"bedrockAgentCoreToolName": f"metric___{tool}"})))

described = ask("describe_dataset", {})
answered = ask("query_metric", {"metric": "drill_runs", "dimensions": [], "start": "2026-11-01", "end": "2026-11-30", "limit": 50, "session_id": "session-1"})
print(json.dumps({
    "described": len(described["metrics"]), "answered": answered, "calls": calls,
    "files": sorted({getattr(sys.modules[m], "__file__", None) or "" for m in ("yaml", "sqlglot", "semantic.model", "gateway.functions.metric.handler")}),
}))
""")
    assert body["described"] > 0
    assert body["answered"]["rows"] == [[7]]
    assert body["answered"]["evidence_id"] == "ev:athena:q-1"
    assert "dynamodb.transact_write_items" in body["calls"]
    assert all(Path(name).is_relative_to(tree) for name in body["files"]), "a module came from outside the zip"


def test_the_sql_handler_refuses_and_plans_from_the_zip_alone(wheels, tmp_path):
    folder, pins = wheels
    tree = unpack(pkg.write_zip(pkg.entries("sql", folder, pins)), tmp_path)
    body = run_alone(tree, FAKE_BOTO3 + """
import json, os
from types import SimpleNamespace as NS
sys.modules["jsonschema"] = None
os.environ["BUDGET_TABLE"] = "rl-data-agent-budget"
from gateway.functions.sql.handler import lambda_handler

def ask(sql):
    return lambda_handler({"sql": sql, "session_id": "session-1"}, NS(client_context=NS(custom={"bedrockAgentCoreToolName": "sql___run_sql"})))

refused = ask("SELECT drill FROM rl_core.fct_drill_runs")
before = list(calls)
print(json.dumps({"refused": refused["error"], "before": before, "file": sys.modules["gateway.functions.sql.guard"].__file__}))
""")
    assert body["refused"] == "unknown_table" and Path(body["file"]).is_relative_to(tree)
    assert not [call for call in body["before"] if call.startswith(("athena", "dynamodb"))]


def test_the_boundary_handler_runs_from_the_zip_alone(boundary_zip, tmp_path):
    tree = unpack(boundary_zip, tmp_path)
    body = run_alone(tree, FAKE_BOTO3 + """
import json, os
os.environ["LAKE_BUCKET"] = "rl-data-lake-111122223333-eu-north-1"
ANSWERS.update(get_object={}, put_object={}, get_table={})
from gateway.functions.boundary.handler import lambda_handler
print(json.dumps(lambda_handler({}, None)))
""")
    assert body["role"] == "rl-data-tool-metric"
    assert len(body["attempts"]) == 5


def test_the_metric_zip_holds_the_function_the_semantic_layer_and_two_packages(metric_zip):
    names = zipfile.ZipFile(io.BytesIO(metric_zip)).namelist()
    assert names == sorted(names)
    assert {n for n in names if n.split("/")[0] in ("gateway", "semantic")} == set(pkg.OWN_FILES["metric"])
    assert {n.split("/")[0] for n in names} == {"gateway", "semantic", "sqlglot", "yaml"}
    assert all(n.endswith(".py") or n == "semantic/rl_semantic.yaml" for n in names), "a compiled or a metadata file is inside"


def test_the_boundary_zip_holds_the_function_and_the_package_files_only(boundary_zip):
    archive = zipfile.ZipFile(io.BytesIO(boundary_zip))
    assert archive.namelist() == sorted(pkg.OWN_FILES["boundary"])
    assert [n for n in archive.namelist() if archive.read(n)] == ["gateway/functions/boundary/handler.py"]


def test_every_module_of_a_function_folder_is_in_its_zip():
    """A new module of the function must not be forgotten in OWN_FILES."""
    for function, names in pkg.OWN_FILES.items():
        folder = pkg.REPO / "gateway" / "functions" / function
        assert {p.relative_to(pkg.REPO).as_posix() for p in folder.glob("*.py")} - pkg.NOT_PACKAGED <= set(names)


def test_two_builds_are_identical_and_fixed_in_time_and_mode(metric_zip, wheels):
    folder, pins = wheels
    assert pkg.write_zip(pkg.entries("metric", folder, pins)) == metric_zip
    for info in zipfile.ZipFile(io.BytesIO(metric_zip)).infolist():
        assert info.date_time == (1980, 1, 1, 0, 0, 0), info.filename
        assert info.external_attr >> 16 == 0o100644, info.filename
        assert info.create_system == 3, info.filename
        assert info.compress_type == zipfile.ZIP_STORED, info.filename


def test_the_same_files_give_the_same_hash_on_every_computer():
    """The number was computed on Windows; CI runs this on Linux."""
    data = pkg.write_zip({"b/x.py": b"x = 1\n", "a.yaml": b"k: v\n", "b/__init__.py": b""})
    assert hashlib.sha256(data).hexdigest() == "ae7a4b3a333922fbd2ef8084ed0a13137ee26e81f0de8f39853d8bbad0a10c7c"


def test_a_crlf_checkout_gives_the_same_zip(boundary_zip, monkeypatch):
    real = Path.read_bytes
    monkeypatch.setattr(Path, "read_bytes", lambda self: real(self).replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    assert pkg.write_zip(pkg.entries("boundary")) == boundary_zip


def test_the_hash_is_what_terraform_filebase64sha256_gives(boundary_zip):
    assert pkg.source_code_hash(boundary_zip) == base64.b64encode(hashlib.sha256(boundary_zip).digest()).decode()


def test_the_pins_are_the_ones_the_tests_run_with():
    """Same versions and the same hashes as requirements-ci.txt, and exactly the packages the function imports."""
    assert set(PINS) == set(pkg.THIRD_PARTY["metric"])
    ci = (pkg.REPO / "requirements-ci.txt").read_text(encoding="utf-8")
    for name, (version, hashes) in PINS.items():
        block = re.search(rf"^{name}==(\S+) \\\n((?:    --hash=\S+(?: \\)?\n)+)", ci, re.M)
        assert block.group(1) == version, name
        assert set(re.findall(r"sha256:([0-9a-f]{64})", block.group(2))) == hashes, name
    declared = [line.strip() for line in (pkg.REPO / "requirements-lambda.in").read_text(encoding="utf-8").splitlines() if line and not line.startswith("#")]
    assert declared == [f"{name}=={PINS[name][0]}" for name in sorted(PINS)]


def test_a_wheel_with_another_hash_is_refused(wheels):
    folder, pins = wheels
    wrong = {**pins, "sqlglot": (pins["sqlglot"][0], frozenset({"0" * 64}))}
    with pytest.raises(pkg.PackageError, match="sqlglot.* does not have a hash"):
        pkg.entries("metric", folder, wrong)


def test_a_missing_wheel_and_a_missing_folder_are_refused(tmp_path):
    with pytest.raises(pkg.PackageError, match="0 wheels of pyyaml"):
        pkg.entries("metric", tmp_path)
    with pytest.raises(pkg.PackageError, match="use --download or --wheels"):
        pkg.entries("metric")


def test_a_data_file_in_a_wheel_is_not_dropped_in_silence(tmp_path):
    fake_wheel(tmp_path, "x.whl", {"yaml/__init__.py": b"", "yaml/table.json": b"{}"})
    with pytest.raises(pkg.PackageError, match="yaml/table.json"):
        pkg._wheel_files((tmp_path / "x.whl").read_bytes(), "x.whl", "yaml")


@pytest.mark.parametrize("line", ["sqlglot==1.0\n", "sqlglot==1.0 --hash=md5:abc\n"])
def test_a_requirement_without_a_sha256_is_refused(tmp_path, line):
    path = tmp_path / "requirements.txt"
    path.write_text(line, encoding="utf-8")
    with pytest.raises(pkg.PackageError, match="sqlglot has no hash"):
        pkg.requirements(path)


@pytest.mark.parametrize("source, message", [
    ("import requests\n", "imports requests"),
    ("import boto3\n", "imports boto3"),  # at module level it would run on every import, also in CI without it
    ("def f():\n    import requests\n", "imports requests"),
    ("from semantic import tool_schema\n", "imports semantic.tool_schema"),
    ("from semantic.compile import CODES\n", "imports semantic.compile"),
    ("from . import errors\n", "relative import"),
])
def test_an_import_the_zip_cannot_serve_is_refused(source, message):
    files = {"semantic/__init__.py": b"", "semantic/model.py": b""}
    with pytest.raises(pkg.PackageError, match=message):
        pkg.check_imports("x.py", source.encode(), files, {"yaml"})


def test_imports_the_zip_or_the_runtime_serves_are_allowed():
    files = {"semantic/__init__.py": b"", "semantic/model.py": b""}
    source = b"from __future__ import annotations\nimport json, yaml\nfrom semantic import model\ndef f():\n    import boto3, jsonschema\n"
    pkg.check_imports("x.py", source, files, {"yaml"})


def test_an_invalid_semantic_file_stops_the_build(wheels, monkeypatch):
    from semantic import model

    def broken():
        raise model.SemanticError("metrics: no public metric")

    folder, pins = wheels
    monkeypatch.setattr(model, "load", broken)
    with pytest.raises(pkg.PackageError, match="no public metric"):
        pkg.entries("metric", folder, pins)


def test_download_asks_pip_for_the_lambda_wheels_with_hashes(tmp_path, monkeypatch):
    """pip is not started: the test reads the command."""
    seen = []
    monkeypatch.setattr(pkg.subprocess, "run", lambda command, check: seen.append(command) or subprocess.CompletedProcess(command, 0))
    (tmp_path / "old-1.0-py3-none-any.whl").write_bytes(b"")
    pkg.download(tmp_path)
    command = seen[0]
    assert command[1:4] == ["-m", "pip", "download"]
    assert {"--require-hashes", "--no-deps", "--only-binary"} <= set(command)
    assert command[command.index("--python-version") + 1] == "3.12"
    assert all(p.endswith("_aarch64") for p in (command[i + 1] for i, part in enumerate(command) if part == "--platform"))
    assert command[-1] == str(pkg.REQUIREMENTS)
    assert list(tmp_path.glob("*.whl")) == []


def test_a_failed_download_stops_the_build(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(pkg, "WHEELS_DIR", tmp_path / "wheels")
    monkeypatch.setattr(pkg.subprocess, "run", lambda command, check: subprocess.CompletedProcess(command, 1))
    assert pkg.main(["metric", "--download", "--out", str(tmp_path / "out")]) == 2
    assert "could not download" in capsys.readouterr().err
    assert not (tmp_path / "out").exists()


def test_main_writes_the_zip_under_the_function_name(tmp_path, capsys, boundary_zip):
    assert pkg.main(["boundary", "--out", str(tmp_path)]) == 0
    printed = capsys.readouterr().out
    assert (tmp_path / "rl-data-fn-boundary.zip").read_bytes() == boundary_zip
    assert f"source_code_hash {pkg.source_code_hash(boundary_zip)}" in printed
    assert str(tmp_path) not in printed


def test_the_names_are_the_ones_terraform_uses():
    root = pkg.REPO / "infra" / "14-serve"
    text = "".join(p.read_text(encoding="utf-8") for p in sorted(root.glob("*.tf")))
    for function, name in pkg.FUNCTIONS.items():
        assert f'"../../build/lambda/{name}.zip"' in text
        assert f'"gateway.functions.{function}.handler.lambda_handler"' in text
