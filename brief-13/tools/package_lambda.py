"""Build the zip of the search function (the preparation step of the stack infra/13-kb).

    python tools/package_lambda.py                  # writes build/lambda/rl-data-fn-kb-search.zip
    python tools/package_lambda.py --out other.zip

It holds kb/contract.py, search/handler.py and their empty __init__.py, nothing else: boto3 comes with
the Lambda runtime. The same source gives the same bytes on every machine: sorted entries, one fixed
timestamp and mode, and no compression, because zlib versions compress differently. Plan and apply run
on two machines, and the apply of a saved plan fails when the zip has other bytes than the planned one.

It prints the SHA-256 in base64, which is what Terraform's filebase64sha256() gives.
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

ROOT = Path(__file__).resolve().parents[1]  # brief-13/
DEFAULT_OUT = ROOT / "build" / "lambda" / "rl-data-fn-kb-search.zip"
SOURCES = ("kb/__init__.py", "kb/contract.py", "search/__init__.py", "search/handler.py")
OWN_PACKAGES = {"kb", "search"}
DATE_TIME = (1980, 1, 1, 0, 0, 0)
MODE = 0o100644  # a regular file, rw-r--r--


class PackageError(Exception):
    pass


def check_module(name: str, data: bytes) -> None:
    """Refuse a third-party import at module level: it would fail in Lambda, not here."""
    if b"\r" in data:
        raise PackageError(f"{name} has a CR line end; the zip must not depend on the checkout")
    allowed = sys.stdlib_module_names | OWN_PACKAGES
    for node in ast.parse(data, filename=name).body:
        if isinstance(node, ast.Import):
            imported = {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported = {(node.module or "").split(".")[0]}
        else:
            continue
        if extra := imported - allowed:
            raise PackageError(f"{name} imports {', '.join(sorted(extra))} at module level")


def build_zip(root: Path = ROOT) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name in sorted(SOURCES):
            data = (root / name).read_bytes()
            check_module(name, data)
            info = zipfile.ZipInfo(name, date_time=DATE_TIME)
            info.compress_type = zipfile.ZIP_STORED
            info.create_system = 3  # Unix, so the mode below is read as one
            info.external_attr = MODE << 16
            archive.writestr(info, data)
    return buffer.getvalue()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args(argv)
    try:
        data = build_zip()
    except PackageError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_bytes(data)
    print(f"wrote {args.out.name}: {len(data)} bytes, {len(SOURCES)} files")
    print(f"source_code_hash {base64.b64encode(hashlib.sha256(data).digest()).decode('ascii')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
