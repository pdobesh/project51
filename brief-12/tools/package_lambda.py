#!/usr/bin/env python3
"""Build the zips of the two Lambda functions (PLAN.md D7).

    python tools/package_lambda.py --contracts <folder>    # both zips into build/, pip fetches the pinned wheels
    python tools/package_lambda.py diagnose                # one function; this one needs no contracts and no network
    python tools/package_lambda.py --vendor <folder> ...   # use packages that pip has already put into a folder
    python tools/package_lambda.py --check ...             # exit 1 if a zip in build/ is not what would be built

--contracts is handover/brief-11/contracts when it is not given. That folder holds two proposals and no envelope,
and rl-data-fn-validate is not built without envelope-v1.schema.json: this works once Brief 11 has published it.

What is inside, by rule and not by a list of names:

    rl-data-fn-diagnose    lambdas/diagnose/ and the modules of ops/ it imports, directly or not
    rl-data-fn-validate    the same for lambdas/validate/, then ops/sql/*.sql, checks/*.sql, checks/limits.yaml,
                           the contracts (*.schema.json) as contracts/, and the packages of
                           lambdas/requirements-validate.txt

The paths are the ones of the repository, so a handler finds its files the same way in a test and in Lambda. The
entry points are lambdas.validate.handler.handler and lambdas.diagnose.handler.handler. Tests, caches, type stubs,
scripts and package metadata stay out. boto3 comes with the runtime, and there are no layers. An import that the
zip cannot serve stops the build.

The same sources give the same bytes on every computer: sorted names, one time stamp, one mode, LF in our own
files, always the wheels for arm64 Linux. The files are stored, not compressed, because two zlib versions may
compress differently. Plan and apply can so build the zip twice and get one source_code_hash.

Exit codes: 0 done or equal, 1 --check found a difference, 2 the zip cannot be built. No AWS access.
"""

from __future__ import annotations

import argparse
import ast
import base64
import hashlib
import io
import re
import subprocess
import sys
import tempfile
import zipfile
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FUNCTIONS = {"diagnose": "rl-data-fn-diagnose", "validate": "rl-data-fn-validate"}  # folder in lambdas/ -> function
DATA_FILES = {"diagnose": (), "validate": ("ops/sql/*.sql", "checks/*.sql", "checks/limits.yaml")}
VENDORED = {"validate": "lambdas/requirements-validate.txt"}
CONTRACTS = "handover/brief-11/contracts"  # until Brief 11 publishes its contracts/
ENVELOPE = "envelope-v1.schema.json"
CONTRACT_NAME = re.compile(r"[a-z][a-z0-9_]*-v[1-9][0-9]*\.schema\.json")

OWN_PACKAGES = {"lambdas", "ops"}
RUNTIME_PACKAGES = {"boto3", "botocore"}

PYTHON_VERSION = "3.12"
PLATFORM = "manylinux2014_aarch64"
ELF_AARCH64 = 183  # e_machine of a compiled module for arm64

SKIPPED_FOLDERS = {"__pycache__", "tests", "benchmarks"}
SKIPPED_FILES = re.compile(r"test_.*\.py|conftest\.py|py\.typed|.*\.py[cio]")
SKIPPED_VENDOR = re.compile(r"bin|Scripts|.*\.(?:dist-info|data)")  # metadata and scripts depend on the computer

DATE_TIME = (1980, 1, 1, 0, 0, 0)
MODE = 0o100644  # a regular file, rw-r--r--
MAX_BYTES = 50 * 1024 * 1024  # Lambda takes no larger zip in a direct upload


class PackageError(Exception):
    pass


# --- our own files -------------------------------------------------------------------------------

def _files(folder: Path) -> Iterator[tuple[str, Path]]:
    """Every file below the folder that belongs into a zip, with its path relative to the folder."""
    for path in folder.rglob("*"):
        parts = path.relative_to(folder).parts
        if any(part.startswith(".") or part in SKIPPED_FOLDERS for part in parts) or SKIPPED_FILES.fullmatch(path.name):
            continue
        if path.is_file():
            yield "/".join(parts), path


def _read(root: Path, name: str) -> bytes:
    """One of our text files, with LF whatever the checkout has."""
    data = (root / name).read_bytes().replace(b"\r\n", b"\n")
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        raise PackageError(f"{name} is not UTF-8 text") from None
    return data


def _module_file(root: Path, module: str) -> str | None:
    path = module.replace(".", "/")
    return next((name for name in (f"{path}.py", f"{path}/__init__.py") if (root / name).is_file()), None)


def _imports(name: str, data: bytes) -> Iterator[tuple[str, bool]]:
    """(module, is it surely a module) for every import, also inside functions, relative ones resolved.

    In `from a import b` the b can be a module or a name in a, so a missing file for it is no error."""
    try:
        tree = ast.parse(data, filename=name)
    except SyntaxError as error:
        raise PackageError(f"{name}, line {error.lineno}: not valid Python") from None
    package = name.split("/")[:-1]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from ((alias.name, True) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = package[: len(package) - node.level + 1] if node.level else []
            module = ".".join([*base, *([node.module] if node.module else [])])
            yield module, bool(node.module)
            yield from ((f"{module}.{alias.name}", False) for alias in node.names)


def _code(root: Path, function: str, third_party: set[str]) -> dict[str, bytes]:
    """The whole folder of the function and every module of ops/ it needs."""
    folder = f"lambdas/{function}"
    files = {f"{folder}/{name}": _read(root, f"{folder}/{name}") for name, _ in _files(root / folder)}
    handler = files.get(f"{folder}/handler.py")
    if handler is None:
        raise PackageError(f"{folder}/handler.py is missing")

    waiting = [name for name in files if name.endswith(".py")]
    while waiting:
        name = waiting.pop()
        for module, required in _imports(name, files[name]):
            top = module.split(".")[0]
            if top not in OWN_PACKAGES:
                if required and top not in sys.stdlib_module_names | third_party | RUNTIME_PACKAGES:
                    raise PackageError(f"{name} imports {top}, which is not in the zip")
                continue
            found = _module_file(root, module)
            if found is None:
                if required and not (root / module.replace(".", "/")).is_dir():
                    raise PackageError(f"{name} imports {module}, which does not exist")
                continue
            if found.startswith("lambdas/") and found not in files and found != "lambdas/__init__.py":
                raise PackageError(f"{name} imports {module}, which belongs to another function")
            parents = [f"{'/'.join(found.split('/')[:depth])}/__init__.py" for depth in range(1, found.count("/") + 1)]
            for needed in [found, *(parent for parent in parents if (root / parent).is_file())]:
                if needed not in files:
                    files[needed] = _read(root, needed)
                    waiting.append(needed)

    if not any(isinstance(node, ast.FunctionDef) and node.name == "handler" for node in ast.parse(handler).body):
        raise PackageError(f"{folder}/handler.py has no function handler")
    return files


def _data(root: Path, function: str, contracts: Path | None) -> dict[str, bytes]:
    files = {}
    for pattern in DATA_FILES[function]:
        names = [path.relative_to(root).as_posix() for path in root.glob(pattern) if path.is_file()]
        if not names:
            raise PackageError(f"{pattern}: no such file")
        files.update({name: _read(root, name) for name in names})
    if function == "validate":
        files.update(contract_files(contracts or root / CONTRACTS))
    return files


def contract_files(folder: Path) -> dict[str, bytes]:
    """The contracts of one folder. Without the envelope the function would refuse every batch, so no zip is built."""
    names = [path.name for path in folder.glob("*.schema.json")]
    if ENVELOPE not in names:
        raise PackageError(f"{ENVELOPE} is missing in the contracts folder. Brief 11 publishes it; name its folder with --contracts")
    if wrong := sorted(name for name in names if not CONTRACT_NAME.fullmatch(name)):
        raise PackageError(f"{wrong[0]} in the contracts folder is not named <event type>-v<version>.schema.json")
    return {f"contracts/{name}": _read(folder, name) for name in names}


# --- third-party packages ------------------------------------------------------------------------

def _normalized(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def pins(requirements: Path) -> dict[str, str]:
    """Package -> version of a pinned and hashed requirements file."""
    lines = re.sub(r"\\\r?\n", " ", requirements.read_text(encoding="utf-8")).splitlines()
    out = {}
    for line in lines:
        if not line.strip() or line.startswith("#"):
            continue
        match = re.fullmatch(r"([A-Za-z0-9._-]+)==(\S+)((?:\s+--hash=sha256:[0-9a-f]{64})+)\s*", line)
        if match is None:
            raise PackageError(f"{requirements.name}: {line.split('=')[0].strip()} is not pinned with a SHA-256")
        out[_normalized(match[1])] = match[2]
    return out


def fetch_vendor(target: Path, requirements: Path) -> None:
    """Put the pinned packages for Lambda into an empty folder. pip checks the hashes."""
    command = [sys.executable, "-m", "pip", "install", "--quiet", "--disable-pip-version-check", "--no-input",
               "--require-hashes", "--no-deps", "--no-compile", "--only-binary=:all:", "--implementation", "cp",
               "--python-version", PYTHON_VERSION, "--platform", PLATFORM, "--target", str(target), "-r", str(requirements)]
    if subprocess.run(command, check=False).returncode != 0:
        raise PackageError(f"pip could not install the packages of {requirements.name}")


def vendor_files(vendor: Path, requirements: Path) -> dict[str, bytes]:
    """The files of the packages, byte for byte, after a check that they are the pinned ones for arm64."""
    wanted = pins(requirements)
    present = {}
    for folder in vendor.glob("*.dist-info"):
        name, _, version = folder.name.removesuffix(".dist-info").partition("-")
        present[_normalized(name)] = version
    if present != wanted:
        wrong = sorted(name for name in wanted.keys() | present.keys() if wanted.get(name) != present.get(name))
        raise PackageError(f"the vendor folder does not hold what {requirements.name} pins: {', '.join(wrong)}")

    files = {}
    for name, path in _files(vendor):
        if SKIPPED_VENDOR.fullmatch(name.split("/")[0]):
            continue
        data = path.read_bytes()
        is_arm64 = data.startswith(b"\x7fELF") and int.from_bytes(data[18:20], "little") == ELF_AARCH64
        if name.endswith((".pyd", ".dll", ".dylib")) or (name.endswith(".so") and not is_arm64):
            raise PackageError(f"{name} in the vendor folder is not compiled for arm64 Linux")
        files[name] = data
    return files


# --- the zip -------------------------------------------------------------------------------------

def entries(function: str, vendor: Path | None = None, contracts: Path | None = None, root: Path = ROOT) -> dict[str, bytes]:
    """Name in the zip -> content."""
    if function not in FUNCTIONS:
        raise PackageError(f"unknown function {function!r}; known: {', '.join(sorted(FUNCTIONS))}")
    packages: dict[str, bytes] = {}
    if function in VENDORED:
        if vendor is None:
            raise PackageError(f"{function} needs the packages of {VENDORED[function]}")
        packages = vendor_files(vendor, root / VENDORED[function])
    files = _code(root, function, {name.split("/")[0].removesuffix(".py") for name in packages})
    files.update(_data(root, function, contracts))
    if both := files.keys() & packages.keys():
        raise PackageError(f"{min(both)} is in the repository and in a package")
    return files | packages


def write_zip(files: dict[str, bytes]) -> bytes:
    """A zip that depends on the names and the contents only."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as archive:
        for name in sorted(files):
            info = zipfile.ZipInfo(name, date_time=DATE_TIME)
            info.create_system = 3  # Unix, so the mode below is read as one, and the same on Windows
            info.external_attr = MODE << 16
            archive.writestr(info, files[name])
    data = buffer.getvalue()
    if len(data) > MAX_BYTES:
        raise PackageError(f"the zip has {len(data)} bytes, Lambda takes at most {MAX_BYTES}")
    return data


def differences(existing: bytes, files: dict[str, bytes]) -> list[str]:
    """Why an existing zip is not the one that would be built."""
    try:
        with zipfile.ZipFile(io.BytesIO(existing)) as archive:
            old = {name: archive.read(name) for name in archive.namelist()}
    except zipfile.BadZipFile:
        return ["it is not a readable zip"]
    out = [f"{name} is missing" for name in sorted(files.keys() - old.keys())]
    out += [f"{name} does not belong there" for name in sorted(old.keys() - files.keys())]
    out += [f"{name} has another content" for name in sorted(files.keys() & old.keys()) if files[name] != old[name]]
    return out or ["the files are the same, but not their order, time stamps, modes or compression"]


def _run(functions: list[str], out: Path, contracts: Path | None, vendor: Path | None, check: bool) -> int:
    built = {function: entries(function, vendor, contracts) for function in functions}
    zips = {function: write_zip(files) for function, files in built.items()}  # all or none
    status = 0
    for function, data in zips.items():
        path = out / f"{FUNCTIONS[function]}.zip"
        if check:
            existing = path.read_bytes() if path.is_file() else None
            if existing != data:
                status = 1
                reasons = ["it does not exist"] if existing is None else differences(existing, built[function])
                more = [f"and {len(reasons) - 10} more"] if len(reasons) > 10 else []
                print(f"{path.name} is out of date: " + "; ".join(reasons[:10] + more))
                continue
        else:
            out.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        digest = hashlib.sha256(data)
        print(f"{path.name} {'is up to date' if check else 'written'}: {len(data)} bytes, {len(built[function])} files")
        print(f"  sha256           {digest.hexdigest()}")
        print(f"  source_code_hash {base64.b64encode(digest.digest()).decode('ascii')}")  # Terraform's filebase64sha256()
    return status


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("functions", nargs="*", metavar="function", help="diagnose, validate or both (default: both)")
    parser.add_argument("--out", type=Path, default=ROOT / "build", help="folder of the zips (default: build/)")
    parser.add_argument("--contracts", type=Path, help=f"folder with the contracts (default: {CONTRACTS})")
    parser.add_argument("--vendor", type=Path, help="folder that pip install --target has filled for arm64; without it pip runs now")
    parser.add_argument("--check", action="store_true", help="write nothing, compare the zips in --out with the sources")
    args = parser.parse_args(argv)
    functions = sorted(set(args.functions or FUNCTIONS))
    if unknown := [name for name in functions if name not in FUNCTIONS]:
        parser.error(f"unknown function {unknown[0]!r}; known: {', '.join(sorted(FUNCTIONS))}")
    try:
        if args.vendor or not set(functions) & set(VENDORED):
            return _run(functions, args.out, args.contracts, args.vendor, args.check)
        contract_files(args.contracts or ROOT / CONTRACTS)  # before the download, not after it
        with tempfile.TemporaryDirectory() as folder:
            fetch_vendor(Path(folder), ROOT / VENDORED["validate"])
            return _run(functions, args.out, args.contracts, Path(folder), args.check)
    except PackageError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
