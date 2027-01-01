"""The configuration hash of the suite data_incident, and the hash of Brief 12's rules (PLAN.md U2 and B3).

    python -m triage_evals.config_hash            cfg-<12 hex> and the full SHA-256; exit 1 when it refuses
    python -m triage_evals.config_hash --inputs   the SHA-256 of each input that is ready, and which are not
    python -m triage_evals.config_hash --rules    rules-<12 hex> of ../brief-12/ops/diagnose_rules.py

One SHA-256 over the files that config_inputs.yaml names one by one. The method is the one of Brief 14
(evals/data_qa/config_hash.py): every file is normalised first (UTF-8, CRLF and CR to LF, no BOM), then the
whole is serialised as canonical JSON (sorted keys, no spaces), so Windows and the Linux runner agree.

config_hash() refuses with NotReady while an input is empty or one of its files is missing, and names every
such input, so nothing is recorded under an incomplete hash.

The rules have a hash of their own. Configurations A and D depend on them, but the model's answers do not: a
change in Brief 12 must be visible in the results and must not ask for a new live run.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]  # brief-15/
INPUTS_FILE = Path(__file__).resolve().parent / "config_inputs.yaml"
RULES_FILE = ROOT.parent / "brief-12" / "ops" / "diagnose_rules.py"
INPUT_NAMES = ("prompt", "model", "tools", "proposal_schema", "output_policy", "cedar", "limits")
PREFIX, RULES_PREFIX, SHORT = "cfg-", "rules-", 12
PLAIN_PATH = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*(/[A-Za-z0-9_-][A-Za-z0-9_.-]*)*")  # no glob, no "..", no drive
RECORDED = ("evals/", "fixtures/")


class ConfigInputError(ValueError):
    """config_inputs.yaml is not a list of named files, or a file cannot be read as text."""


class NotReady(ConfigInputError):
    """An input is empty or a file of it is missing. `inputs` maps the input to the reason."""

    def __init__(self, inputs: dict[str, str]):
        self.inputs = inputs
        super().__init__("no configuration hash, inputs not ready: " + "; ".join(f"{name} ({reason})" for name, reason in inputs.items()))


def load_inputs(path: Path = INPUTS_FILE) -> dict[str, tuple[str, ...]]:
    try:
        spec = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, yaml.YAMLError) as error:
        raise ConfigInputError(f"{Path(path).name} is missing or cannot be read ({type(error).__name__})") from None
    if not isinstance(spec, dict) or tuple(spec) != INPUT_NAMES:
        raise ConfigInputError(f"{Path(path).name} must list exactly {', '.join(INPUT_NAMES)}, in that order")
    for name, files in spec.items():
        if not isinstance(files, list) or not all(isinstance(file, str) and PLAIN_PATH.fullmatch(file) for file in files):
            raise ConfigInputError(f"{name}: give a list of plain file paths relative to brief-15/, without a glob")
        if any(file.startswith(RECORDED) for file in files):
            raise ConfigInputError(f"{name}: recorded data is not part of the configuration")
    listed = [file for files in spec.values() for file in files]
    if len(set(listed)) != len(listed):
        raise ConfigInputError("a file is listed twice")
    return {name: tuple(files) for name, files in spec.items()}


def not_ready(spec: dict[str, tuple[str, ...]], root: Path = ROOT) -> dict[str, str]:
    """The inputs that cannot be hashed yet and why. Looks only at which files exist."""
    out = {}
    for name, files in spec.items():
        missing = [file for file in files if not (Path(root) / file).is_file()]
        if not files:
            out[name] = "no file listed"
        elif missing:
            out[name] = "missing " + ", ".join(missing)
    return out


def read_text(path: Path) -> str:
    try:
        text = Path(path).read_bytes().decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ConfigInputError(f"{Path(path).name} is not UTF-8") from None
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _sha(data: object) -> str:
    canonical = json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _content(files: tuple[str, ...], root: Path) -> dict[str, str]:
    return {file: read_text(Path(root) / file) for file in files}


def input_hashes(inputs_file: Path = INPUTS_FILE, root: Path = ROOT) -> dict[str, str]:
    """The SHA-256 of each input that is ready. For the report; a recording uses config_hash()."""
    spec = load_inputs(inputs_file)
    waiting = not_ready(spec, root)
    return {name: _sha(_content(files, root)) for name, files in spec.items() if name not in waiting}


def config_hash(inputs_file: Path = INPUTS_FILE, root: Path = ROOT) -> str:
    """The full SHA-256 of the current configuration, or NotReady."""
    spec = load_inputs(inputs_file)
    waiting = not_ready(spec, root)
    if waiting:
        raise NotReady(waiting)
    return _sha({name: _content(files, root) for name, files in spec.items()})


def rules_hash(path: Path = RULES_FILE) -> str:
    """The full SHA-256 of Brief 12's rules, over the same text that rules.py runs."""
    return hashlib.sha256(read_text(path).encode("utf-8")).hexdigest()


def short(full: str, prefix: str = PREFIX) -> str:
    return f"{prefix}{full[:SHORT]}"


def main(argv: list[str] | None = None, inputs_file: Path = INPUTS_FILE, root: Path = ROOT) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--inputs", action="store_true", help="also print the hash of each input, or why it is not ready")
    parser.add_argument("--rules", action="store_true", help="print the hash of Brief 12's rules instead")
    args = parser.parse_args(argv)
    if args.rules:
        full = rules_hash()
        print(f"{short(full, RULES_PREFIX)} {full}")
        return 0
    if args.inputs:
        hashes, waiting = input_hashes(inputs_file, root), not_ready(load_inputs(inputs_file), root)
        for name in INPUT_NAMES:
            print(f"{name:16s} {hashes[name] if name in hashes else 'not ready: ' + waiting[name]}")
    try:
        full = config_hash(inputs_file, root)
    except NotReady as error:
        print(error, file=sys.stderr)
        return 1
    print(f"{short(full)} {full}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
