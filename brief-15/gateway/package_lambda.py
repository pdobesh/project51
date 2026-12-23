"""Build the zip of the Lambda function of infra/15-triage (docs/interfaces.md, section 8).

    python -m gateway.package_lambda evidence

Run in brief-15/. Writes build/lambda/rl-data-tool-evidence.zip and prints the source_code_hash Terraform will see.
No AWS access, no download: the function needs our own files and the standard library, and boto3 comes with the
runtime.

The same commit has to give the same bytes on every computer: the plan and the apply run in two jobs, each builds the
zip again, and another byte would be another source_code_hash. So the names are sorted, the time stamp and the mode
are fixed, line ends are LF, and the files are stored and not compressed, because two zlib versions may compress
differently. The pattern is ../brief-14/tools/package_lambda.py.
"""

from __future__ import annotations

import argparse
import ast
import base64
import hashlib
import io
import sys
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
OUT_DIR = REPO / "build" / "lambda"

FUNCTIONS = {"evidence": "rl-data-tool-evidence"}  # folder -> Lambda function name
FILES = {
    "evidence": (
        "contracts/event-fields.json",
        "gateway/functions/__init__.py",
        "gateway/functions/evidence/__init__.py",
        "gateway/functions/evidence/handler.py",
        "gateway/functions/evidence/sections.py",
        "gateway/functions/evidence/switch.py",
        "triage_tools/__init__.py",
        "triage_tools/assemble.py",
        "triage_tools/athena_reader.py",
        "triage_tools/readers.py",
        "triage_tools/schema.py",
        "triage_tools/service.py",
        "triage_tools/vocabulary.py",
    ),
}
RUNTIME_PACKAGES = {"boto3", "botocore"}  # in the Lambda runtime

DATE_TIME = (1980, 1, 1, 0, 0, 0)
MODE = 0o100644  # a regular file, rw-r--r--


class PackageError(Exception):
    pass


def check_imports(name: str, data: bytes, files: dict[str, bytes]) -> None:
    """Refuse an import that the unpacked zip cannot serve. Only an import inside a function may name a package of the
    runtime: at the top it would run in every test, and CI has no boto3."""
    tree = ast.parse(data.decode("utf-8"), filename=name)
    at_top = {id(node) for node in tree.body}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                raise PackageError(f"{name} has a relative import; this check reads absolute ones only")
            # `from package import module`: the module is a file of its own.
            modules = [node.module, *(f"{node.module}.{alias.name}" for alias in node.names if _is_module(f"{node.module}.{alias.name}"))]
        else:
            continue
        for module in modules:
            top, path = module.split(".")[0], module.replace(".", "/")
            if (REPO / top).is_dir():
                served = f"{path}.py" in files or f"{path}/__init__.py" in files
            else:
                served = top in sys.stdlib_module_names or (id(node) not in at_top and top in RUNTIME_PACKAGES)
            if not served:
                raise PackageError(f"{name} imports {module}, which is not in the zip")


def _is_module(module: str) -> bool:
    path = REPO / module.replace(".", "/")
    return path.with_suffix(".py").is_file() or (path / "__init__.py").is_file()


def entries(function: str) -> dict[str, bytes]:
    """Zip entry name -> content, checked, with LF line ends whatever the checkout has."""
    missing = [name for name in FILES[function] if not (REPO / name).is_file()]
    if missing:
        raise PackageError(f"not in the repository: {', '.join(missing)}")
    files = {name: (REPO / name).read_bytes().replace(b"\r\n", b"\n") for name in FILES[function]}
    for name, data in files.items():
        if name.endswith(".py"):
            check_imports(name, data, files)
    return files


def write_zip(files: dict[str, bytes]) -> bytes:
    """The files as a zip that depends on their names and contents only."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as archive:
        for name in sorted(files):
            info = zipfile.ZipInfo(name, date_time=DATE_TIME)
            info.create_system = 3  # Unix, so the mode below is read as one, and the same on Windows
            info.external_attr = MODE << 16
            archive.writestr(info, files[name])
    return buffer.getvalue()


def source_code_hash(data: bytes) -> str:
    """Base64 of the SHA-256, as Terraform's filebase64sha256()."""
    return base64.b64encode(hashlib.sha256(data).digest()).decode("ascii")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("function", choices=sorted(FUNCTIONS))
    parser.add_argument("--out", type=Path, default=OUT_DIR, help="folder of the zip (default build/lambda)")
    args = parser.parse_args(argv)
    try:
        data = write_zip(entries(args.function))
    except PackageError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / f"{FUNCTIONS[args.function]}.zip").write_bytes(data)
    print(f"wrote {FUNCTIONS[args.function]}.zip ({len(data)} bytes)")
    print(f"source_code_hash {source_code_hash(data)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
