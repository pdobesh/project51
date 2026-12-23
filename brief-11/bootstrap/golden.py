"""Compare or write the golden files from what Terraform renders. No AWS: the provider is mocked.

    python -m bootstrap.golden --check    exit 1 if a golden file differs
    python -m bootstrap.golden --write    write the files that differ, delete those without a role
    python -m bootstrap.golden --sizes    size of every policy against its IAM limit

Run it from brief-11/, after `terraform init -backend=false` in bootstrap/. When a role differs, the message of
the failed `terraform test` holds the rendered documents; they are taken from there (as in Brief 7).
A golden file is the reviewed statement of what a role may do: read the diff before you commit it.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

from bootstrap import rules

HERE = Path(__file__).resolve().parent
MARKERS = {"Rendered roles: ": rules.GOLDEN, "Rendered managed policies: ": rules.GOLDEN / "managed"}
ONE_FILE_EACH = "Every role and every managed policy has exactly one golden file."
NAME = re.compile(r"rl-data-[a-z0-9-]{1,56}")


def text(document: dict) -> str:
    return json.dumps(document, indent=2, sort_keys=True) + "\n"


def rendered(output: str) -> tuple[dict[Path, dict], list[str]]:
    """The documents that differ, by path, and the messages that are not about golden files."""
    files, others = {}, []
    for line in output.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("type") != "diagnostic":
            continue
        diagnostic = event["diagnostic"]
        detail = diagnostic.get("detail") or ""
        marker = next((m for m in MARKERS if detail.startswith(m)), None)
        if marker:
            documents, _ = json.JSONDecoder().raw_decode(detail[len(marker):])
            for name, document in documents.items():
                if not NAME.fullmatch(name):
                    raise ValueError(f"not a name of ours: {name!r}")
                files[MARKERS[marker] / f"{name}.json"] = document
        elif diagnostic.get("severity") == "error" and detail != ONE_FILE_EACH:
            others.append(f"{diagnostic.get('summary')}: {detail}")
    return files, others


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0], allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--write", action="store_true")
    mode.add_argument("--sizes", action="store_true")
    args = parser.parse_args(argv)
    if args.sizes:
        for size, limit, name in rules.sizes(*rules.load()):
            print(f"{size:>6} of {limit:>6}  {name}")
        return 0

    terraform = shutil.which("terraform")
    if terraform is None:
        print("terraform is not on PATH", file=sys.stderr)
        return 2
    result = subprocess.run([terraform, "test", "-json"], cwd=HERE, capture_output=True, text=True, encoding="utf-8", check=False)
    files, others = rendered(result.stdout)
    if others or (result.returncode and not files and ONE_FILE_EACH not in result.stdout):
        print("\n".join(others) or result.stderr or result.stdout, file=sys.stderr)
        return 1
    if args.write:
        for path, document in sorted(files.items()):
            path.write_text(text(document), encoding="utf-8", newline="\n")
            print(f"wrote {path.name}")
        roles, managed = rules.load()
        attached = {name for role in roles.values() for name in role["managed_policies"]}
        for name in sorted(set(managed) - attached):
            (rules.GOLDEN / "managed" / f"{name}.json").unlink()
            print(f"deleted {name}.json")
        return 0
    for path in sorted(files):
        print(f"differs: {path.name}")
    print("terraform test passed" if result.returncode == 0 else "terraform test failed")
    return 1 if result.returncode else 0


if __name__ == "__main__":
    sys.exit(main())
