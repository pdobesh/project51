"""gateway/package_lambda.py: a reproducible zip that runs on its own."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from gateway import package_lambda as pkg

FOLDER = "gateway/functions/evidence"


@pytest.fixture(scope="module")
def built() -> bytes:
    return pkg.write_zip(pkg.entries("evidence"))


# A stand-in for the boto3 of the runtime. It answers the switch and one query about one batch.
ALONE = """
import json, sys, types
from types import SimpleNamespace as NS
BATCH = {"batch_id": "a1b2c3d4e5f60718", "source": "synthetic_drills", "dt": "2026-12-22", "row_count": "7", "bytes": "2362", "status": "published",
         "landed_at": "2026-12-22 09:30:10.000", "published_at": None, "occurred_min": None, "occurred_max": None, "rows_inserted": "7",
         "rows_existing": "0", "label": "unit_change"}
cells = lambda row: {"Data": [{} if cell is None else {"VarCharValue": cell} for cell in row]}
client = NS(
    get_parameters=lambda Names: {"Parameters": [{"Name": Names[0], "Value": "true"}]},
    start_query_execution=lambda **arguments: {"QueryExecutionId": "q-1"},
    get_query_execution=lambda QueryExecutionId: {"QueryExecution": {"Status": {"State": "SUCCEEDED"}}},
    get_query_results=lambda QueryExecutionId, MaxResults: {"ResultSet": {"Rows": [cells(BATCH), cells(BATCH.values())]}})
boto3, botocore, config = types.ModuleType("boto3"), types.ModuleType("botocore"), types.ModuleType("botocore.config")
boto3.client = lambda name, config: client
config.Config = lambda **settings: settings
sys.modules.update({"boto3": boto3, "botocore": botocore, "botocore.config": config})
from gateway.functions.evidence.handler import lambda_handler

context = NS(client_context=NS(custom={"bedrockAgentCoreToolName": "evidence___get_batch_summary"}), get_remaining_time_in_millis=lambda: 60000)
body = lambda_handler({"batch_id": BATCH["batch_id"]}, context)
own = sorted(m.__file__ for n, m in sys.modules.items() if n.split(".")[0] in ("gateway", "triage_tools") and getattr(m, "__file__", None))
print(json.dumps({"body": body, "own": own}))
"""


def test_the_handler_answers_from_the_zip_alone(built, tmp_path):
    """A fresh Python with the standard library and the unpacked zip: -I ignores the working folder and the PYTHON*
    variables, -S leaves out site-packages."""
    with zipfile.ZipFile(io.BytesIO(built)) as archive:
        archive.extractall(tmp_path)
    done = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", f"import sys\nsys.path.insert(0, {str(tmp_path)!r})\n{ALONE}"],
                          capture_output=True, encoding="utf-8", check=False, cwd=tmp_path, timeout=100)
    assert done.returncode == 0, done.stderr
    log, found = map(json.loads, done.stdout.splitlines())
    assert found["body"]["evidence_id"] == "ev:batch:a1b2c3d4e5f60718" and found["body"]["row_count"] == 7
    assert log["query_ids"] == ["q-1"] and "unit_change" not in done.stdout
    assert len(found["own"]) >= 10 and all(Path(name).is_relative_to(tmp_path) for name in found["own"]), "a module came from outside the zip"


def test_the_zip_holds_our_own_files_only(built):
    names = zipfile.ZipFile(io.BytesIO(built)).namelist()
    assert names == sorted(pkg.FILES["evidence"])
    assert {path.relative_to(pkg.REPO).as_posix() for path in (pkg.REPO / FOLDER).glob("*.py")} <= set(names), "a module of the function is missing"
    assert not [name for name in names if "test" in name or "fixtures" in name or "label" in name]


def test_two_builds_are_identical_and_fixed_in_time_and_mode(built):
    assert pkg.write_zip(pkg.entries("evidence")) == built
    for info in zipfile.ZipFile(io.BytesIO(built)).infolist():
        assert (info.date_time, info.external_attr >> 16, info.create_system, info.compress_type) == (
            (1980, 1, 1, 0, 0, 0), 0o100644, 3, zipfile.ZIP_STORED), info.filename


def test_the_same_files_give_the_same_hash_on_every_computer():
    """The number is the one of ../brief-14/tools/tests/test_package_lambda.py, computed on Windows. CI runs on Linux."""
    data = pkg.write_zip({"b/x.py": b"x = 1\n", "a.yaml": b"k: v\n", "b/__init__.py": b""})
    assert hashlib.sha256(data).hexdigest() == "ae7a4b3a333922fbd2ef8084ed0a13137ee26e81f0de8f39853d8bbad0a10c7c"


def test_a_crlf_checkout_gives_the_same_zip(built, monkeypatch):
    real = Path.read_bytes
    monkeypatch.setattr(Path, "read_bytes", lambda self: real(self).replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    assert pkg.write_zip(pkg.entries("evidence")) == built


@pytest.mark.parametrize("source, message", [
    ("import yaml\n", "imports yaml"),
    ("import boto3\n", "imports boto3"),  # at the top it would run on every import, also in CI without it
    ("def f():\n    import jsonschema\n", "imports jsonschema"),
    ("from triage_tools import snapshot\n", "imports triage_tools.snapshot"),
    ("from triage_tools.leak import find\n", "imports triage_tools.leak"),
    ("from . import service\n", "relative import"),
])
def test_an_import_the_zip_cannot_serve_is_refused(source, message):
    files = dict.fromkeys(pkg.FILES["evidence"], b"")
    with pytest.raises(pkg.PackageError, match=message):
        pkg.check_imports("x.py", source.encode(), files)


def test_imports_the_zip_or_the_runtime_serves_are_allowed():
    source = b"from __future__ import annotations\nimport json\nfrom triage_tools import service\ndef f():\n    from botocore.config import Config\n"
    pkg.check_imports("x.py", source, dict.fromkeys(pkg.FILES["evidence"], b""))


def test_a_missing_file_stops_the_build(monkeypatch, tmp_path, capsys):
    monkeypatch.setitem(pkg.FILES, "evidence", ("triage_tools/service.py", "triage_tools/gone.py"))
    assert pkg.main(["evidence", "--out", str(tmp_path / "out")]) == 2
    assert "triage_tools/gone.py" in capsys.readouterr().err and not (tmp_path / "out").exists()


def test_the_command_writes_the_zip_and_prints_the_hash_of_terraform(built, tmp_path, capsys):
    assert pkg.main(["evidence", "--out", str(tmp_path)]) == 0
    assert (tmp_path / "rl-data-tool-evidence.zip").read_bytes() == built
    printed = capsys.readouterr().out
    assert f"source_code_hash {base64.b64encode(hashlib.sha256(built).digest()).decode()}\n" in printed and str(tmp_path) not in printed
