"""docs/lineage.md from the manifest of a dbt build: what every model reads. No AWS.

    python -m tools.lineage            write docs/lineage.md from build/dbt-target/manifest.json
    python -m tools.lineage --check    exit 1 if the file differs
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BRIEF = Path(__file__).resolve().parents[1]
MANIFEST = BRIEF / "build" / "dbt-target" / "manifest.json"
PAGE = BRIEF / "docs" / "lineage.md"
KINDS = ("model", "seed", "source")

HEAD = """# Lineage

What every model of the dbt project reads. Written by `python -m tools.lineage` from the manifest of a build; do not edit.
`tests/test_dbt_build.py` fails when this page is out of date.
"""


def nodes(manifest: dict) -> dict[str, tuple[str, str, list[str]]]:
    """name -> (kind, folder, names it reads). Tests and unit tests are left out."""
    found = {}
    everything = {**manifest["nodes"], **manifest["sources"]}
    names = {key: f"{node['source_name']}.{node['name']}" if node["resource_type"] == "source" else node["name"]
             for key, node in everything.items() if node["resource_type"] in KINDS}
    for key, name in names.items():
        node = everything[key]
        folder = node["fqn"][1] if node["resource_type"] == "model" and len(node["fqn"]) > 2 else node["resource_type"]
        reads = sorted(names[other] for other in node.get("depends_on", {}).get("nodes", []) if other in names)
        found[name] = (node["resource_type"], folder, reads)
    return found


def render(manifest: dict) -> str:
    found = nodes(manifest)
    # a source that no model reads says nothing here
    used = {other for _, _, reads in found.values() for other in reads}
    shown = sorted(name for name, (kind, _, _) in found.items() if kind != "source" or name in used)
    ident = {name: name.replace(".", "_") for name in shown}
    lines = [HEAD, "```mermaid", "flowchart LR"]
    lines += [f"  {ident[name]}[\"{name}\"]" for name in shown]
    lines += [f"  {ident[other]} --> {ident[name]}" for name in shown for other in found[name][2]]
    lines += ["```", "", "| Name | Layer | Reads |", "|---|---|---|"]
    for name in sorted(shown, key=lambda item: (found[item][1], item)):
        _, folder, reads = found[name]
        lines.append(f"| `{name}` | {folder} | {', '.join(f'`{other}`' for other in reads) or '-'} |")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write docs/lineage.md from the manifest of a dbt build.")
    parser.add_argument("--manifest", type=Path, default=MANIFEST)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    if not args.manifest.is_file():
        print(f"no manifest at {args.manifest}: run dbt build or dbt parse first", file=sys.stderr)
        return 2
    page = render(json.loads(args.manifest.read_text(encoding="utf-8")))
    if args.check:
        return 0 if PAGE.is_file() and PAGE.read_text(encoding="utf-8") == page else 1
    PAGE.write_text(page, encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
