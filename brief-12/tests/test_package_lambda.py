"""tools/package_lambda.py: reproducible zips that hold what the functions need and nothing else.

Nothing is downloaded or installed. The third-party packages are a fake folder in the layout that
`pip install --target` leaves behind, with the names and versions of lambdas/requirements-validate.txt.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from tools import package_lambda as pkg

REQUIREMENTS = pkg.ROOT / pkg.VENDORED["validate"]
PINS = pkg.pins(REQUIREMENTS)
ELF_ARM64 = b"\x7fELF\x02\x01\x01" + b"\0" * 9 + b"\x03\x00\xb7\x00" + b"\0" * 8
ELF_X86 = ELF_ARM64.replace(b"\xb7", b"\x3e")

PACKAGE_FILES = {
    "attr/__init__.py": b"", "attr/__init__.pyi": b"", "attr/py.typed": b"", "attrs/__init__.py": b"",
    "jsonschema/__init__.py": b"x = 1\r\n", "jsonschema/tests/test_cli.py": b"", "jsonschema/benchmarks/issue.json": b"{}",
    "jsonschema/__pycache__/__init__.cpython-312.pyc": b"\0",
    "jsonschema_specifications/schemas/draft202012/vocabularies/core": b"{}",
    "jsonschema_specifications/__init__.py": b"", "referencing/__init__.py": b"",
    "rpds/__init__.py": b"", "rpds/rpds.cpython-312-aarch64-linux-gnu.so": ELF_ARM64,
    "typing_extensions.py": b"", "yaml/__init__.py": b"", "yaml/_yaml.cpython-312-aarch64-linux-gnu.so": ELF_ARM64,
    "bin/jsonschema": b"#!/somewhere/python",
}
PACKED = {  # what of it belongs into the zip
    "attr/__init__.py", "attrs/__init__.py", "jsonschema/__init__.py",
    "jsonschema_specifications/schemas/draft202012/vocabularies/core", "jsonschema_specifications/__init__.py",
    "referencing/__init__.py", "rpds/__init__.py", "rpds/rpds.cpython-312-aarch64-linux-gnu.so",
    "typing_extensions.py", "yaml/__init__.py", "yaml/_yaml.cpython-312-aarch64-linux-gnu.so",
}


def write_tree(root: Path, files: dict[str, bytes]) -> Path:
    for name, data in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(data)
    return root


def fill_vendor(folder: Path) -> Path:
    metadata = {f"{name.replace('-', '_')}-{version}.dist-info/RECORD": b"" for name, version in PINS.items()}
    return write_tree(folder, PACKAGE_FILES | metadata)


@pytest.fixture(scope="module")
def vendor(tmp_path_factory) -> Path:
    return fill_vendor(tmp_path_factory.mktemp("vendor"))


@pytest.fixture
def small(tmp_path) -> Path:
    """A small repository with one trap of every kind: this brief's folder and the contracts of Brief 11 beside it."""
    return write_tree(tmp_path / "repo" / "brief-12", {
        "lambdas/requirements-validate.txt": REQUIREMENTS.read_bytes(),
        "lambdas/validate/handler.py": b"import json\nimport yaml\nfrom ops.a import x\nfrom . import helper\n\ndef handler(event, context=None):\n    import boto3\n",
        "lambdas/validate/helper.py": b"import jsonschema\n",
        "lambdas/validate/table.json": b"{}\n",
        "lambdas/validate/tests/test_handler.py": b"import pytest\n",
        "lambdas/validate/test_near.py": b"import pytest\n",
        "lambdas/validate/__pycache__/handler.cpython-312.pyc": b"\0\xff",
        "lambdas/validate/.cache/x": b"\xff",
        "lambdas/diagnose/handler.py": b"def handler(event, context=None):\n    from ops import c\n    return c.LABEL\n",
        "ops/__init__.py": b"",
        "ops/a.py": b"import ops.b\nx = 1\n",
        "ops/b.py": b"from .c import LABEL\n",
        "ops/c.py": b"LABEL = 'ok'\n",
        "ops/unused.py": b"import duckdb\n",
        "ops/sql/one.sql": b"SELECT 1\r\n",
        "ops/sql/README.md": b"",
        "ops/migrations/0001.sql": b"",
        "checks/one.sql": b"SELECT 2\n", "checks/limits.yaml": b"schema: 1\n", "checks/README.md": b"",
        "../brief-11/contracts/envelope-v1.schema.json": b"{}\n",
        "../brief-11/contracts/note-v1.schema.json": b"{}\n",
        "../brief-11/contracts/CHANGELOG.md": b"",
    })


SMALL_DIAGNOSE = ["lambdas/diagnose/handler.py", "ops/__init__.py", "ops/c.py"]
SMALL_VALIDATE = {
    "lambdas/validate/handler.py", "lambdas/validate/helper.py", "lambdas/validate/table.json",
    "ops/__init__.py", "ops/a.py", "ops/b.py", "ops/c.py", "ops/sql/one.sql", "checks/one.sql", "checks/limits.yaml",
    "contracts/envelope-v1.schema.json", "contracts/note-v1.schema.json",
}


def names(data: bytes) -> list[str]:
    return zipfile.ZipFile(io.BytesIO(data)).namelist()


def unpack(data: bytes, folder: Path) -> Path:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        archive.extractall(folder)
    return folder


# --- the small tree ------------------------------------------------------------------------------

def test_the_file_list_follows_the_rules(small, vendor):
    assert sorted(pkg.entries("diagnose", root=small)) == SMALL_DIAGNOSE
    files = pkg.entries("validate", vendor, root=small)
    assert set(files) == SMALL_VALIDATE | PACKED
    assert files["ops/sql/one.sql"] == b"SELECT 1\n", "our files have LF"
    assert files["jsonschema/__init__.py"] == b"x = 1\r\n", "a package stays as its wheel has it"


def test_the_contracts_folder_can_be_given(small, vendor, tmp_path):
    folder = write_tree(tmp_path / "contracts", {"envelope-v1.schema.json": b"{}\r\n", "odcs/x.yaml": b"", "x.json": b""})
    files = pkg.entries("validate", vendor, folder, root=small)
    assert {name: data for name, data in files.items() if name.startswith("contracts/")} == {f"contracts/{pkg.ENVELOPE}": b"{}\n"}


def test_contracts_the_function_cannot_use_stop_the_build(tmp_path, monkeypatch, capsys):
    """Also before pip is asked for anything. A folder of payloads alone has no envelope."""
    monkeypatch.setattr(pkg, "fetch_vendor", lambda target, requirements: pytest.fail("the download came first"))
    folder = write_tree(tmp_path / "contracts", {"note-v1.schema.json": b"{}"})
    for path in (folder, tmp_path / "nowhere"):
        assert pkg.main(["validate", "--contracts", str(path), "--out", str(tmp_path / "out")]) == 2
        error = capsys.readouterr().err
        assert "envelope-v1.schema.json is missing in the contracts folder" in error and "--contracts" in error
        assert str(tmp_path) not in error
    write_tree(folder, {pkg.ENVELOPE: b"{}", "note.schema.json": b"{}"})
    assert pkg.main(["validate", "--contracts", str(folder), "--out", str(tmp_path / "out")]) == 2
    assert "note.schema.json in the contracts folder is not named" in capsys.readouterr().err
    assert not (tmp_path / "out").exists()


def test_the_bytes_do_not_depend_on_the_checkout(small, vendor, tmp_path):
    """Another folder, other time stamps, CRLF and files written in another order."""
    other = tmp_path / "other" / small.name
    for path in sorted((p for p in small.parent.rglob("*") if p.is_file()), reverse=True):
        target = other.parent / path.relative_to(small.parent)
        target.parent.mkdir(parents=True, exist_ok=True)
        data = path.read_bytes()
        target.write_bytes(data if b"\xff" in data else data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    for function in pkg.FUNCTIONS:
        first = pkg.write_zip(pkg.entries(function, vendor, root=small))
        assert pkg.write_zip(pkg.entries(function, vendor, root=other)) == first
        for info in zipfile.ZipFile(io.BytesIO(first)).infolist():
            assert (info.date_time, info.external_attr >> 16, info.create_system, info.compress_type) == (
                (1980, 1, 1, 0, 0, 0), 0o100644, 3, zipfile.ZIP_STORED)
        assert names(first) == sorted(names(first))


def test_the_same_files_give_the_same_hash_on_every_computer():
    """The number is the one of Brief 14's tool, computed on Windows; CI runs this on Linux."""
    data = pkg.write_zip({"b/x.py": b"x = 1\n", "a.yaml": b"k: v\n", "b/__init__.py": b""})
    assert hashlib.sha256(data).hexdigest() == "ae7a4b3a333922fbd2ef8084ed0a13137ee26e81f0de8f39853d8bbad0a10c7c"


@pytest.mark.parametrize(("name", "source", "message"), [
    ("lambdas/diagnose/handler.py", b"import requests\ndef handler(event, context): ...\n", "imports requests, which is not in the zip"),
    ("lambdas/diagnose/handler.py", b"def handler(event, context):\n    import yaml\n", "imports yaml, which is not in the zip"),
    ("lambdas/diagnose/handler.py", b"import ops.gone\ndef handler(event, context): ...\n", "imports ops.gone, which does not exist"),
    ("lambdas/diagnose/handler.py", b"from lambdas.validate import helper\ndef handler(event, context): ...\n", "belongs to another function"),
    ("lambdas/diagnose/handler.py", b"def main(event, context): ...\n", "has no function handler"),
    ("lambdas/diagnose/handler.py", b"def handler(:\n", "line 1: not valid Python"),
    ("ops/c.py", b"from ops import unused\n", "ops/unused.py imports duckdb"),
    ("ops/c.py", b"x = '\xff'\n", "ops/c.py is not UTF-8 text"),
])
def test_a_source_the_zip_cannot_serve_stops_the_build(small, name, source, message):
    (small / name).write_bytes(source)
    with pytest.raises(pkg.PackageError, match=re.escape(message)):
        pkg.entries("diagnose", root=small)


@pytest.mark.parametrize("gone", ["lambdas/validate/handler.py", "ops/sql/one.sql", "checks/limits.yaml",
                                  "../brief-11/contracts/envelope-v1.schema.json"])
def test_a_missing_part_stops_the_build(small, vendor, gone):
    (small / gone).unlink()
    with pytest.raises(pkg.PackageError):
        pkg.entries("validate", vendor, root=small)


# --- the third-party packages --------------------------------------------------------------------

def test_a_package_that_is_not_for_arm64_linux_is_refused(small, tmp_path):
    folder = fill_vendor(tmp_path / "vendor")
    native = folder / "rpds" / "rpds.cpython-312-aarch64-linux-gnu.so"
    native.write_bytes(ELF_X86)
    with pytest.raises(pkg.PackageError, match="not compiled for arm64"):
        pkg.entries("validate", folder, root=small)
    native.unlink()
    (folder / "rpds" / "rpds.cp312-win_amd64.pyd").write_bytes(b"MZ")
    with pytest.raises(pkg.PackageError, match="not compiled for arm64"):
        pkg.entries("validate", folder, root=small)


def test_packages_other_than_the_pinned_ones_are_refused(small, tmp_path):
    folder = fill_vendor(tmp_path / "vendor")
    (folder / f"pyyaml-{PINS['pyyaml']}.dist-info").rename(folder / "pyyaml-1.0.dist-info")
    (folder / "extra-1.0.dist-info").mkdir()
    with pytest.raises(pkg.PackageError, match="extra, pyyaml"):
        pkg.entries("validate", folder, root=small)
    with pytest.raises(pkg.PackageError, match="needs the packages of"):
        pkg.entries("validate", root=small)


def test_the_pins_are_the_ones_the_tests_run_with():
    """No hash of its own: every version and every hash is also in requirements-ci.txt."""
    text = REQUIREMENTS.read_text(encoding="utf-8")
    ci = (pkg.ROOT / "requirements-ci.txt").read_text(encoding="utf-8")
    assert set(PINS) == {"attrs", "jsonschema", "jsonschema-specifications", "pyyaml", "referencing", "rpds-py", "typing-extensions"}
    for name, version in PINS.items():
        block = re.search(rf"^{name}=={re.escape(version)} \\\n((?:    --hash=\S+(?: \\)?\n)+)", ci, re.M)
        assert block, f"{name} {version} is not what requirements-ci.txt pins"
        mine = re.search(rf"^# (\S+)\n{name}=={re.escape(version)} \\\n    --hash=(sha256:[0-9a-f]{{64}})\n", text, re.M)
        assert mine and mine[2] in block[1], f"{name}: the hash is not in requirements-ci.txt"
        assert mine[1].startswith(f"{name.replace('-', '_')}-{version}-")
        assert mine[1].endswith("-py3-none-any.whl") or ("-cp312-cp312-" in mine[1] and pkg.PLATFORM in mine[1])
    direct = [line for line in (REQUIREMENTS.with_suffix(".in")).read_text(encoding="utf-8").splitlines() if not line.startswith("#")]
    assert direct == [f"jsonschema=={PINS['jsonschema']}", f"pyyaml=={PINS['pyyaml']}"]


@pytest.mark.parametrize("line", ["pyyaml==1.0\n", "pyyaml>=1.0 --hash=sha256:" + "0" * 64 + "\n", "pyyaml==1.0 --hash=md5:abc\n"])
def test_a_requirement_without_a_version_or_a_sha256_is_refused(tmp_path, line):
    (tmp_path / "r.txt").write_text(line, encoding="utf-8")
    with pytest.raises(pkg.PackageError, match="pyyaml.* is not pinned"):
        pkg.pins(tmp_path / "r.txt")


def test_pip_is_asked_for_the_lambda_wheels_with_hashes(tmp_path, monkeypatch):
    """pip is not started: the test reads the command."""
    seen = []
    monkeypatch.setattr(pkg.subprocess, "run", lambda command, check: seen.append(command) or subprocess.CompletedProcess(command, 0))
    pkg.fetch_vendor(tmp_path, REQUIREMENTS)
    command = " ".join(seen[0][1:])
    assert command.startswith("-m pip install ")
    assert {"--require-hashes", "--no-deps", "--only-binary=:all:"} <= set(seen[0])
    assert "--python-version 3.12 --platform manylinux2014_aarch64 --target" in command
    monkeypatch.setattr(pkg.subprocess, "run", lambda command, check: subprocess.CompletedProcess(command, 1))
    with pytest.raises(pkg.PackageError, match="pip could not install"):
        pkg.fetch_vendor(tmp_path, REQUIREMENTS)


# --- the real tree -------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def contracts() -> Path:
    """What Brief 11 has published, the default of the tool."""
    return pkg.ROOT / pkg.CONTRACTS


@pytest.fixture(scope="module")
def real(vendor, contracts) -> dict[str, bytes]:
    return {function: pkg.write_zip(pkg.entries(function, vendor, contracts)) for function in pkg.FUNCTIONS}


def test_the_real_zips_hold_what_the_functions_need(real, contracts):
    assert names(real["diagnose"]) == ["lambdas/diagnose/handler.py", "ops/__init__.py", "ops/diagnose_rules.py"]

    def on_disk(pattern: str) -> set[str]:
        return {path.relative_to(pkg.ROOT).as_posix() for path in pkg.ROOT.glob(pattern)}

    packed = set(names(real["validate"]))
    own = {name for name in packed if name.split("/")[0] in ("lambdas", "ops", "checks", "contracts")}
    assert packed - own == PACKED
    data = on_disk("ops/sql/*.sql") | on_disk("checks/*.sql") | {"checks/limits.yaml"} | {f"contracts/{p.name}" for p in contracts.glob("*.schema.json")}
    assert data | on_disk("lambdas/validate/*.py") | {"ops/__init__.py", "ops/render_check.py", "ops/render_sql.py"} <= own
    assert own <= data | on_disk("lambdas/validate/**/*") | on_disk("ops/*.py")
    assert not own & {"ops/duckdb_harness.py", "ops/diagnose_rules.py", "ops/drill_event.py"}, "a module nobody imports"


def test_the_real_zips_hold_no_tests_and_no_caches_and_are_small(real):
    for data in real.values():
        assert not [name for name in names(data) if re.search(r"(^|/)((tests?|__pycache__)/|(test_[^/]*|conftest)\.py$)|\.pyc$", name)]
        assert len(data) < 5_000_000  # without the two compiled modules, which add a few MB


def run_unpacked(tree: Path, code: str, *flags: str) -> dict:
    """Lambda unpacks the zip, so the test does it too. -I ignores the working folder and PYTHON* variables."""
    done = subprocess.run([sys.executable, "-I", "-B", *flags, "-c", code, str(tree)], capture_output=True, text=True, check=False, cwd=tree)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_the_diagnose_function_runs_from_its_zip_alone(real, tmp_path):
    """-S leaves out site-packages: there is the standard library and the zip."""
    tree = unpack(real["diagnose"], tmp_path / "task")
    body = run_unpacked(tree, """
import json, sys
sys.path.insert(0, sys.argv[1])
from lambdas.diagnose.handler import handler
finding = {"source": "synthetic_drills", "last_landed_at": "2026-12-23T10:00:00Z", "age_seconds": "7200", "window_seconds": "600"}
print(json.dumps({"answer": handler({"freshness": finding}, None),
                  "files": [m.__file__ for n, m in sys.modules.items() if n.split(".")[0] in ("lambdas", "ops") and getattr(m, "__file__", None)]}))
""", "-S")
    assert set(body["answer"]) == {"label", "table", "column", "rule"}
    assert len(body["files"]) == len(names(real["diagnose"]))
    assert all(Path(name).resolve().is_relative_to(tree.resolve()) for name in body["files"])


def test_the_validate_function_finds_its_files_in_its_zip(real, tmp_path):
    """The packages are fakes, so the real ones of the test environment stand in for them."""
    tree = unpack(real["validate"], tmp_path / "task")
    for name in {packed.split("/")[0] for packed in PACKED}:
        shutil.rmtree(tree / name) if (tree / name).is_dir() else (tree / name).unlink()
    body = run_unpacked(tree, """
import json, sys
from pathlib import Path
sys.path.append(sys.argv[1])
from lambdas.validate import handler, validator
from ops import render_check, render_sql
payloads = validator.load_contracts(Path(sys.argv[1]) / "contracts").payloads
print(json.dumps({"callable": callable(handler.handler), "limits": render_check.load_limits()["schema"],
                  "sql": len(list(render_sql.SQL_DIR.glob("*.sql"))), "payloads": [name for name, _ in payloads],
                  "files": [handler.__file__, render_check.__file__, render_sql.__file__]}))
""")
    assert body["callable"] and body["limits"] == 1
    assert {"data_drill_run", "synthetic_note"} <= set(body["payloads"])
    assert body["sql"] == len(list((pkg.ROOT / "ops" / "sql").glob("*.sql")))
    assert all(Path(name).resolve().is_relative_to(tree.resolve()) for name in body["files"])


# --- the command line ----------------------------------------------------------------------------

def run(capsys, *argv) -> tuple[int, str, str]:
    status = pkg.main([str(part) for part in argv])
    captured = capsys.readouterr()
    return status, captured.out, captured.err


def test_build_and_check(vendor, contracts, real, tmp_path, capsys):
    out = tmp_path / "out"
    folders = ("--vendor", vendor, "--contracts", contracts, "--out", out)
    status, printed, _ = run(capsys, "--check", *folders)
    assert (status, printed.count("it does not exist"), out.exists()) == (1, 2, False)

    status, printed, error = run(capsys, *folders)
    assert (status, error) == (0, "")
    for function, name in pkg.FUNCTIONS.items():
        data = (out / f"{name}.zip").read_bytes()
        assert data == real[function]
        assert f"{name}.zip written: {len(data)} bytes" in printed
        assert hashlib.sha256(data).hexdigest() in printed
        assert base64.b64encode(hashlib.sha256(data).digest()).decode() in printed
    assert str(tmp_path) not in printed
    assert run(capsys, "--check", *folders)[0] == 0


def test_check_names_what_differs(real, tmp_path, capsys):
    path = tmp_path / "rl-data-fn-diagnose.zip"
    files = pkg.entries("diagnose")
    changed = {name: data for name, data in files.items() if name != "ops/__init__.py"} | {"ops/diagnose_rules.py": b"", "extra.py": b""}
    path.write_bytes(pkg.write_zip(changed))
    before = path.read_bytes()
    status, printed, _ = run(capsys, "diagnose", "--check", "--out", tmp_path)
    assert status == 1
    assert "ops/__init__.py is missing; extra.py does not belong there; ops/diagnose_rules.py has another content" in printed
    assert path.read_bytes() == before, "--check writes nothing"

    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    assert "the files are the same, but not their order" in run(capsys, "diagnose", "--check", "--out", tmp_path)[1]
    path.write_bytes(b"no zip")
    assert "not a readable zip" in run(capsys, "diagnose", "--check", "--out", tmp_path)[1]


def test_without_contracts_the_published_ones_are_packed(vendor, tmp_path, capsys):
    assert run(capsys, "validate", "--vendor", vendor, "--out", tmp_path)[0] == 0
    packed = {name for name in names((tmp_path / "rl-data-fn-validate.zip").read_bytes()) if name.startswith("contracts/")}
    published = (pkg.ROOT.parent / "brief-11" / "contracts").glob("*.schema.json")
    assert packed == {f"contracts/{path.name}" for path in published}


def test_validate_without_a_vendor_folder_asks_pip_and_diagnose_does_not(vendor, contracts, tmp_path, monkeypatch, capsys):
    asked = []

    def fake_fetch(target: Path, requirements: Path) -> None:
        asked.append(requirements)
        shutil.copytree(vendor, target, dirs_exist_ok=True)

    monkeypatch.setattr(pkg, "fetch_vendor", fake_fetch)
    assert run(capsys, "diagnose", "--out", tmp_path)[0] == 0
    assert asked == []
    assert run(capsys, "validate", "--contracts", contracts, "--out", tmp_path)[0] == 0
    assert asked == [REQUIREMENTS]


def test_an_error_leaves_no_zip_behind(tmp_path, capsys):
    status, _, error = run(capsys, "--vendor", tmp_path, "--out", tmp_path / "out")
    assert (status, "does not hold what requirements-validate.txt pins" in error) == (2, True)
    assert not (tmp_path / "out").exists()
    with pytest.raises(SystemExit):
        pkg.main(["unknown"])


def test_the_zips_are_ignored_by_git():
    ignored = (pkg.ROOT.parent / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert {"build/", "*.zip"} <= set(ignored)


def test_a_zip_too_large_for_a_direct_upload_is_refused(monkeypatch):
    monkeypatch.setattr(pkg, "MAX_BYTES", 10)
    with pytest.raises(pkg.PackageError, match="Lambda takes at most"):
        pkg.write_zip({"a": b""})
