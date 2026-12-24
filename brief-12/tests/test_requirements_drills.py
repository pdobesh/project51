"""requirements-drills.txt: the environment of the owner's drill tools, put together from pins that exist already."""

from __future__ import annotations

import ast
import re
import sys
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULES = {"yaml": "pyyaml", "jsonschema": "jsonschema", "boto3": "boto3", "botocore": "botocore"}


def pins(path: Path) -> dict[str, tuple[str, set[str]]]:
    found = re.finditer(r"^([a-z0-9-]+)==(\S+) \\\n((?:    --hash=sha256:[0-9a-f]{64}(?: \\)?\n)+)", path.read_text(encoding="utf-8"), re.M)
    return {m[1]: (m[2], set(re.findall("[0-9a-f]{64}", m[3]))) for m in found}


DRILLS = pins(ROOT / "requirements-drills.txt")
SOURCES = [pins(ROOT / "requirements-ci.txt"), pins(ROOT.parent / "brief-11" / "requirements-aws.txt")]


def test_every_pin_is_one_that_is_tested_or_used_already():
    for name, pin in DRILLS.items():
        there = [source[name] for source in SOURCES if name in source]
        assert there and all(pin == other for other in there), name


def test_nothing_the_packages_need_is_missing():
    """Installed with --no-deps, so a missing package would only show at the first live run."""
    for name in DRILLS.keys() & SOURCES[0].keys():  # the others belong to boto3, which the offline checks must not install
        for need in metadata.requires(name) or []:
            if "extra ==" not in need and not re.search(r"python_version\s*<", need):
                assert re.match("[A-Za-z0-9._-]+", need)[0].lower().replace("_", "-") in DRILLS, f"{name} needs {need}"
    assert SOURCES[1].keys() <= DRILLS.keys()


def test_the_tools_import_nothing_else():
    todo, seen, outside = [ROOT / "tools/data_drill.py", ROOT / "tools/send_batch.py"], set(), set()
    while todo:
        path = todo.pop()
        if path in seen:
            continue
        seen.add(path)
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else \
                [node.module, *(f"{node.module}.{a.name}" for a in node.names)] if isinstance(node, ast.ImportFrom) and node.module else []
            for name in names:
                own = ROOT / (name.replace(".", "/") + ".py")
                top = name.split(".")[0]
                if own.is_file():
                    todo.append(own)
                elif not (ROOT / top).is_dir() and top not in sys.stdlib_module_names:
                    outside.add(top)
    assert {"boto3", "yaml", "jsonschema"} <= outside <= MODULES.keys()
    assert {MODULES[name] for name in outside} <= DRILLS.keys()
