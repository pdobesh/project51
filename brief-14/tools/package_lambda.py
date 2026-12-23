"""Build the zips of the Lambda functions of infra/14-serve (Brief 14, PLAN.md A7 and O7).

    python -m tools.package_lambda metric boundary --download     CI: fetch the pinned wheels with pip, then build
    python -m tools.package_lambda metric --wheels <folder>       build from wheels that are already there
    python -m tools.package_lambda boundary                       needs no wheel
    python -m tools.package_lambda sql --download                 arm F only: the stack needs it when sql_target_enabled is true

Run in brief-14/ with the packages of requirements-ci.txt installed. Writes build/lambda/<function name>.zip and
prints the source_code_hash Terraform will see. No AWS access.

What is inside:
  rl-data-tool-metric    gateway/functions/metric/, semantic/{model,compile}.py, semantic/rl_semantic.yaml, and the
                         packages of requirements-lambda.txt (sqlglot, PyYAML)
  rl-data-tool-sql       gateway/functions/sql/{handler,guard}.py and all that is in the zip above, whose code it shares
  rl-data-fn-boundary    gateway/functions/boundary/ and nothing else
boto3 is not inside: the runtime has it.

The same commit has to give the same bytes on every computer, because the plan and the apply run in two jobs and
each builds the zip again; another byte would be another source_code_hash and the saved plan would fail. So:
  - names are sorted, the time stamp and the mode are fixed, line ends of our files are LF;
  - the files are stored and not compressed, because two zlib versions may compress differently. The metric zip is
    about 4 MB, far under the 50 MB of a direct upload;
  - the wheels are always the ones for Lambda (arm64 Linux, Python 3.12), whatever computer builds the zip. Each
    wheel must have a hash of requirements-lambda.txt, also when pip did not fetch it.

Only .py files are taken from a wheel. PyYAML's wheel also has a compiled parser, which the function does not use:
yaml.safe_load is pure Python, and yaml works without the extension.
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
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
OUT_DIR = REPO / "build" / "lambda"
WHEELS_DIR = OUT_DIR / "wheels"
REQUIREMENTS = REPO / "requirements-lambda.txt"

FUNCTIONS = {"metric": "rl-data-tool-metric", "sql": "rl-data-tool-sql", "boundary": "rl-data-fn-boundary"}  # folder -> Lambda function name
OWN_FILES = {
    "metric": (
        "gateway/__init__.py",
        "gateway/functions/__init__.py",
        "gateway/functions/metric/__init__.py",
        "gateway/functions/metric/athena.py",
        "gateway/functions/metric/budget.py",
        "gateway/functions/metric/errors.py",
        "gateway/functions/metric/handler.py",
        "gateway/functions/metric/switch.py",
        "semantic/__init__.py",
        "semantic/compile.py",
        "semantic/model.py",
        "semantic/rl_semantic.yaml",
    ),
    "boundary": (
        "gateway/__init__.py",
        "gateway/functions/__init__.py",
        "gateway/functions/boundary/__init__.py",
        "gateway/functions/boundary/handler.py",
    ),
}
OWN_FILES["sql"] = (
    *OWN_FILES["metric"],
    "gateway/functions/sql/__init__.py",
    "gateway/functions/sql/guard.py",
    "gateway/functions/sql/handler.py",
)
NOT_PACKAGED = {"gateway/functions/sql/tool_schema.py"}  # writes the tool schema; runs in the repository only
THIRD_PARTY = {"metric": {"pyyaml": "yaml", "sqlglot": "sqlglot"}, "boundary": {}}  # distribution -> package folder
THIRD_PARTY["sql"] = THIRD_PARTY["metric"]

OWN_PACKAGES = {"gateway", "semantic"}
RUNTIME_PACKAGES = {"boto3", "botocore"}  # in the Lambda runtime
NOT_REACHED = {"jsonschema"}  # semantic/model.py imports it for the full check, which the handler skips

PYTHON_VERSION = "3.12"
# Every manylinux name a wheel for the runtime (Amazon Linux 2023, glibc 2.34) can carry, one by one: whether pip
# derives the older names from the newest depends on its version.
PLATFORMS = ("manylinux_2_34_aarch64", "manylinux_2_28_aarch64", "manylinux_2_17_aarch64", "manylinux2014_aarch64")

DATE_TIME = (1980, 1, 1, 0, 0, 0)
MODE = 0o100644  # a regular file, rw-r--r--


class PackageError(Exception):
    pass


def requirements(path: Path = REQUIREMENTS) -> dict[str, tuple[str, frozenset[str]]]:
    """Distribution name -> (version, allowed SHA-256 of its files)."""
    text = re.sub(r"\\\n\s*", " ", path.read_text(encoding="utf-8").replace("\r\n", "\n"))
    out = {}
    for line in text.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        name, _, rest = line.partition("==")
        version, *hashes = rest.split()
        if not hashes or not all(re.fullmatch(r"--hash=sha256:[0-9a-f]{64}", h) for h in hashes):
            raise PackageError(f"{path.name}: {name} has no hash, or something that is not a hash")
        out[_normalized(name)] = (version, frozenset(h.removeprefix("--hash=sha256:") for h in hashes))
    return out


def _normalized(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name.strip()).lower()


def download(folder: Path) -> None:
    """Fetch the pinned wheels for the Lambda runtime with pip, which checks their hashes too."""
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.glob("*.whl"):  # a wheel of an earlier pin would stay beside the new one
        old.unlink()
    command = [sys.executable, "-m", "pip", "download", "--quiet", "--disable-pip-version-check",
               "--require-hashes", "--no-deps", "--only-binary", ":all:",
               "--implementation", "cp", "--python-version", PYTHON_VERSION, "--abi", "cp" + PYTHON_VERSION.replace(".", "")]
    for platform in PLATFORMS:
        command += ["--platform", platform]
    if subprocess.run([*command, "--dest", str(folder), "-r", str(REQUIREMENTS)], check=False).returncode != 0:
        raise PackageError("pip could not download the pinned wheels")


def third_party(function: str, wheels: Path | None, pins: dict[str, tuple[str, frozenset[str]]]) -> dict[str, bytes]:
    """The .py files of the third-party packages of one function, out of checked wheels."""
    packages = THIRD_PARTY[function]
    if not packages:
        return {}
    if set(packages) != set(pins):
        raise PackageError(f"{REQUIREMENTS.name} pins {sorted(pins)}, the function needs {sorted(packages)}")
    if wheels is None:
        raise PackageError(f"{function} needs the wheels of {REQUIREMENTS.name}: use --download or --wheels")
    files: dict[str, bytes] = {}
    for distribution, package in packages.items():
        version, hashes = pins[distribution]
        found = [
            path for path in sorted(wheels.glob("*.whl"))
            if (_normalized(path.name.split("-")[0]), path.name.split("-")[1]) == (distribution, version)
        ]
        if len(found) != 1:
            raise PackageError(f"{len(found)} wheels of {distribution} {version} in the wheel folder, expected one")
        data = found[0].read_bytes()
        if hashlib.sha256(data).hexdigest() not in hashes:
            raise PackageError(f"{found[0].name} does not have a hash of {REQUIREMENTS.name}")
        files.update(_wheel_files(data, found[0].name, package))
    return files


def _wheel_files(data: bytes, wheel: str, package: str) -> dict[str, bytes]:
    files = {}
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for name in archive.namelist():
            if not name.startswith(f"{package}/") or name.endswith(("/", ".so", ".pyd", "/py.typed")):
                continue
            if ".." in name.split("/") or "\\" in name:
                raise PackageError(f"{wheel}: {name!r} is not a plain path")
            if not name.endswith(".py"):
                # A data file may be needed at run time. Decide about it, do not lose it in silence.
                raise PackageError(f"{wheel}: {name} is neither Python code nor a file known to be unused")
            files[name] = archive.read(name)
    if f"{package}/__init__.py" not in files:
        raise PackageError(f"{wheel} does not hold the package {package}")
    return files


def own(function: str) -> dict[str, bytes]:
    """Our files of one function, with LF line ends whatever the checkout has."""
    return {name: (REPO / name).read_bytes().replace(b"\r\n", b"\n") for name in OWN_FILES[function]}


def check_imports(name: str, data: bytes, files: dict[str, bytes], packages: set[str]) -> None:
    """Refuse an import that the unpacked zip cannot serve. An import inside a function may also name a package
    of the runtime, or one the function never reaches."""
    tree = ast.parse(data.decode("utf-8"), filename=name)
    at_top = {id(node) for node in tree.body}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                raise PackageError(f"{name} has a relative import; this check reads absolute ones only")
            modules = [node.module or ""]
            # `from package import module`: the module is a file of its own.
            if node.module and f"{node.module.replace('.', '/')}/__init__.py" in files:
                modules += [f"{node.module}.{alias.name}" for alias in node.names if _is_module(f"{node.module}.{alias.name}")]
        else:
            continue
        for module in modules:
            top = module.split(".")[0]
            if top in OWN_PACKAGES:
                path = module.replace(".", "/")
                served = f"{path}.py" in files or f"{path}/__init__.py" in files
            else:
                served = top in sys.stdlib_module_names or top in packages or (id(node) not in at_top and top in RUNTIME_PACKAGES | NOT_REACHED)
            if not served:
                raise PackageError(f"{name} imports {module}, which is not in the zip")


def _is_module(module: str) -> bool:
    path = REPO / module.replace(".", "/")
    return path.with_suffix(".py").is_file() or (path / "__init__.py").is_file()


def check_semantic_file() -> None:
    """The full check of the semantic file. The function loads it with check_shape=False and relies on this."""
    from semantic import model

    try:
        model.load()
    except model.SemanticError as err:
        raise PackageError(f"the semantic file is not valid: {err}") from None


def entries(function: str, wheels: Path | None = None, pins: dict[str, tuple[str, frozenset[str]]] | None = None) -> dict[str, bytes]:
    """Zip entry name -> content, checked."""
    if function not in FUNCTIONS:
        raise PackageError(f"unknown function {function!r}; known: {', '.join(sorted(FUNCTIONS))}")
    files = own(function)
    for name, data in files.items():
        if name.endswith(".py"):
            check_imports(name, data, files, set(THIRD_PARTY[function].values()))
    if "semantic/rl_semantic.yaml" in files:
        check_semantic_file()
    if THIRD_PARTY[function]:
        files.update(third_party(function, wheels, requirements() if pins is None else pins))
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
    parser.add_argument("functions", nargs="+", choices=sorted(FUNCTIONS), metavar="function", help=" or ".join(sorted(FUNCTIONS)))
    parser.add_argument("--out", type=Path, default=OUT_DIR, help="folder of the zips (default build/lambda)")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--download", action="store_true", help="fetch the pinned wheels with pip into build/lambda/wheels")
    source.add_argument("--wheels", type=Path, help="folder with the wheels of requirements-lambda.txt")
    args = parser.parse_args(argv)
    try:
        if args.download:
            download(WHEELS_DIR)
        wheels = WHEELS_DIR if args.download else args.wheels
        built = {name: write_zip(entries(name, wheels)) for name in dict.fromkeys(args.functions)}
    except PackageError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    args.out.mkdir(parents=True, exist_ok=True)
    for name, data in built.items():
        (args.out / f"{FUNCTIONS[name]}.zip").write_bytes(data)
        print(f"wrote {FUNCTIONS[name]}.zip ({len(data)} bytes)")
        print(f"source_code_hash {source_code_hash(data)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
