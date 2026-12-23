"""Decide inside the job `evals-data` whether a change needs the replay (after Brief 10, evals/changed.py).

    python -m triage_evals.changed --base <sha>      prints relevant=true|false, for $GITHUB_OUTPUT

The workflow has no path filter: a filtered required check stays pending on a pull request that touches nothing
relevant. The job always runs, and this only saves the replay for a change that cannot reach the result.

Fail safe: when the changed files cannot be known (no base, all zeros for a new branch, a base that is not in
the clone, no git), the change is relevant.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from fnmatch import fnmatchcase
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Relative to the root of the repository; "*" also crosses "/". All of brief-15/, because sorting its files into
# relevant and not relevant could be wrong and saves only seconds.
RELEVANT = (
    "brief-15/*",
    "brief-12/ops/diagnose_rules.py",  # configurations A and D run it
    ".github/workflows/evals-data.yml",
    ".gitattributes",
    ".python-version",
)


def changed_files(base: str | None, head: str = "HEAD", cwd: Path = ROOT) -> list[str] | None:
    """Files changed since the merge base of `base` and `head`; None when that cannot be known.

    --no-renames: a file that moves out of brief-15/ must still show its old path. -z: git puts a name with
    other than ASCII characters in quotes otherwise, and a quoted name matches no pattern.
    """
    if not base or set(base) == {"0"} or base.startswith("-"):
        return None
    command = ["git", "diff", "--name-only", "--no-renames", "-z", f"{base}...{head}", "--"]
    try:
        done = subprocess.run(command, cwd=cwd, capture_output=True, check=True)
    except (OSError, subprocess.CalledProcessError):
        return None
    return [name for name in done.stdout.decode("utf-8", errors="replace").split("\0") if name]


def relevant(files: list[str] | None) -> bool:
    return files is None or any(fnmatchcase(file, pattern) for file in files for pattern in RELEVANT)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", nargs="?", const="", default="")
    args = parser.parse_args(argv)
    print(f"relevant={'true' if relevant(changed_files(args.base)) else 'false'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
