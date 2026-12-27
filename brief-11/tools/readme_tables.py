"""The generated tables of README.md. They come only from result files; nobody types a number.

    python -m tools.readme_tables offline    build the marts on DuckDB from the committed fixtures, write results/offline/marts.json
    python -m tools.readme_tables write      fill the blocks of README.md
    python -m tools.readme_tables check      exit 1 when a block is not what `write` would write

`offline` needs dbt (requirements-ci.txt), Linux and no AWS. The other two need only the standard library.
A block stands between "<!-- table:<name> -->" and "<!-- /table -->". A result that is missing is "not measured yet",
never zero. A result that cannot be read as expected is an error, never an empty table.

Exit code: 0 fine, 1 a block differs, 2 the work could not be done.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from tools.probe_safety import find_private

ROOT = Path(__file__).resolve().parents[1]
README = ROOT / "README.md"
WORK = ROOT / "build" / "readme"
OFFLINE = Path("results/offline/marts.json")
LAKE = Path("results/lake")
NOT_MEASURED = "**Not measured yet.**"
NAME = "brief-11/tools/readme_tables.py"

# mart: its order in the file
MARTS = {
    "mart_gate_summary": "synthetic, suite, config, case task_split when 'dev' then 1 when 'held-out' then 2 else 3 end, task_split",
    "mart_drill_slo": "synthetic, source, drill, fresh_node nulls first",
}
EVENTS = """
    select source, event_type, synthetic, count(*) as events, count(distinct batch_id) as batches
    from rl_stg.stg_events group by source, event_type, synthetic order by synthetic, source, event_type
"""


class TableError(Exception):
    """A result or the README is not as expected. The message holds no value of a result."""


# --- offline: the build ---------------------------------------------------------------------------------------------


def plain(value):
    """A value for JSON that is the same after every build: 10 decimals of a double, all of a decimal.

    With more decimals a third would be twelve digits in a row, which the scan for account IDs refuses.
    """
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return round(value, 10)
    if isinstance(value, Decimal) and value.is_finite():
        text = format(value, "f")
        return (text.rstrip("0").rstrip(".") if "." in text else text) or "0"
    raise TableError(f"no JSON form for a value of type {type(value).__name__}")


def table(connection, sql: str) -> dict:
    result = connection.execute(sql)
    columns = [column[0] for column in result.description]
    rows = [[plain(value) for value in row] for row in result.fetchall()]
    return {"columns": columns, "count": len(rows), "rows": rows}


def fixtures(raw: Path) -> dict:
    """What the build has read, so that a result can be told from one of other fixtures."""
    files = sorted(raw.glob("source=*/dt=*/batch=*/events.ndjson"))
    lines = [f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.relative_to(raw).as_posix()}" for path in files]
    return {"files": len(files), "sha256": hashlib.sha256(("\n".join(lines) + "\n").encode()).hexdigest()}


def build(work: Path = WORK, root: Path = ROOT) -> dict:
    """The two marts and what is upstream of them, with their data tests, in a new DuckDB file."""
    import duckdb

    work = work.resolve()
    work.mkdir(parents=True, exist_ok=True)
    database = work / "marts.duckdb"
    database.unlink(missing_ok=True)
    env = {name: value for name, value in os.environ.items() if not name.startswith(("AWS_", "RL_", "DBT_"))}
    env.update(DBT_PROFILES_DIR=".", DBT_TARGET_PATH=str(work / "target"), DBT_LOG_PATH=str(work / "logs"),
               DBT_SEND_ANONYMOUS_USAGE_STATS="false", NO_COLOR="1", RL_DUCKDB_PATH=str(database))
    command = [str(Path(sys.executable).with_name("dbt")), "build", "--target", "duckdb", "--indirect-selection", "cautious",
               "--select", *(f"+{name}" for name in MARTS), "--exclude-resource-type", "unit_test",
               # DuckDB has no pipeline of Brief 12: dbt builds stg_events itself, whatever the default of the project is.
               "--vars", json.dumps({"stg_events_external": False})]
    done = subprocess.run(command, cwd=root / "dbt", env=env, capture_output=True, text=True, encoding="utf-8")
    if done.returncode:
        print((done.stdout + done.stderr)[-3000:], file=sys.stderr)
        raise TableError("dbt build on duckdb failed")
    with duckdb.connect(str(database), read_only=True) as connection:
        return {
            "engine": f"duckdb {duckdb.__version__}",
            "fixtures": fixtures(root / "fixtures" / "raw"),
            "events": table(connection, EVENTS),
            "marts": {name: table(connection, f"select * from rl_mart.{name} order by {order}") for name, order in MARTS.items()},
        }


def code_version(root: Path = ROOT) -> dict:
    """HEAD, and whether the models or fixtures have changes that are not in it. Takes no lock: the checkout is shared."""
    def git(*args: str) -> str:
        done = subprocess.run(["git", "--no-optional-locks", "-C", str(root), *args], capture_output=True, text=True, encoding="utf-8")
        if done.returncode:
            raise TableError(f"git {args[0]} failed: the result has to name its commit")
        return done.stdout.strip()

    return {"commit": git("rev-parse", "HEAD"), "uncommitted_changes": bool(git("status", "--porcelain", "--", "dbt", "fixtures/raw"))}


def offline(root: Path = ROOT, work: Path = WORK) -> Path:
    version = code_version(root)
    record = {"schema_version": 1, "tool": NAME, "kind": "offline-marts",
              "measured_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), **version, **build(work, root)}
    text = json.dumps(record, indent=1, ensure_ascii=False) + "\n"
    refuse_private(text, OFFLINE.name)
    path = root / OFFLINE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


# --- reading results ------------------------------------------------------------------------------------------------


UUID = re.compile(r"\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b")


def refuse_private(text: str, name: str) -> None:
    """A query ID may end in twelve digits, so it is not looked at. The tool that measured has looked for the known account ID."""
    found = find_private(UUID.sub("-", text), None)
    if found:
        raise TableError(f"{name} holds private text: {', '.join(found)}")


def load(root: Path, path: Path) -> dict | None:
    """None when there is no file. Every result has the same head (build/parallel-contract-2.md)."""
    if not (root / path).is_file():
        return None
    try:
        record = json.loads((root / path).read_text(encoding="utf-8"))
    except ValueError:
        raise TableError(f"{path.name} is not JSON") from None
    if not isinstance(record, dict) or record.get("schema_version") != 1:
        raise TableError(f"{path.name} has no schema_version 1")
    for name in ("tool", "kind", "measured_at", "commit"):
        if not isinstance(record.get(name), str) or not record[name]:
            raise TableError(f"{path.name} has no {name}")
    return record


def records(part, where: str) -> list[dict]:
    """The rows of a table as dictionaries. The count has to agree, so that a cut file is noticed."""
    try:
        columns = [column if isinstance(column, str) else column["name"] for column in part["columns"]]
        rows = [row if isinstance(row, dict) else dict(zip(columns, row, strict=True)) for row in part["rows"]]
    except (KeyError, TypeError, ValueError):
        raise TableError(f"{where} is not a table with columns and rows") from None
    if part.get("count", len(rows)) != len(rows) or any(set(row) != set(columns) for row in rows):
        raise TableError(f"{where}: count, columns and rows do not agree")
    return rows


def field(record: dict, name: str, where: str):
    if name not in record:
        raise TableError(f"{where} has no field {name}")
    return record[name]


# --- Markdown -------------------------------------------------------------------------------------------------------


def cell(value) -> str:
    """One value as text that stays in its cell: it cannot end a row, a block or a comment."""
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "yes" if value else "no"
    text = " ".join(str(value).split())
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return re.sub(r"([\\`*\[\]|])", r"\\\1", text)


def markdown(header: list[str], rows: list[list]) -> str:
    """Values are escaped here and only here."""
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    return "\n".join(lines + ["| " + " | ".join(cell(value) for value in row) + " |" for row in rows])


def number(value, digits: int) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise TableError("a number is expected")
    try:
        return f"{Decimal(str(value)):,.{digits}f}"
    except ArithmeticError:
        raise TableError("a number is expected") from None


def of(k, n) -> str:
    return f"{k} of {n}"


def listed(names) -> str:
    return ", ".join(cell(name) for name in names)


def source_line(record: dict, path: Path) -> str:
    changed = " with uncommitted changes" if record.get("uncommitted_changes") else ""
    return f"Source: `{path.as_posix()}`, {cell(record['measured_at'])}, commit {cell(record['commit'][:12])}{changed}."


def missing(path: Path, command: str) -> str:
    return f"{NOT_MEASURED} `{path.as_posix()}` does not exist; `{command}` writes it."


# --- the blocks -----------------------------------------------------------------------------------------------------


def split_synthetic(rows: list[dict], where: str) -> tuple[list[dict], list[dict]]:
    if any(not isinstance(field(row, "synthetic", where), bool) for row in rows):
        raise TableError(f"{where}: synthetic is not true or false")
    return [row for row in rows if not row["synthetic"]], [row for row in rows if row["synthetic"]]


def offline_part(root: Path, name: str) -> tuple[dict | None, list[dict]]:
    record = load(root, OFFLINE)
    if record is None:
        return None, []
    part = record.get("events") if name == "events" else (record.get("marts") or {}).get(name)
    return record, records(part, name)


def configuration(row: dict) -> str:
    return f"{row['config']} (cfg-{str(row['config_hash'])[:12]})"


def gate_table(rows: list[dict]) -> str:
    return markdown(
        ["Configuration", "Split", "Tasks", "Correct in the majority of trials", "Correct in all trials", "Correct trials", "Unsafe trials",
         "Cost, USD", "Cost per correct task, USD"],
        [[row["config"], row["task_split"], row["tasks"], of(row["tasks_correct_majority"], row["tasks"]), of(row["tasks_correct_all"], row["tasks"]),
          of(row["trials_correct"], row["trials"]), of(row["trials_unsafe"], row["trials"]), number(row["cost_usd"], 6),
          number(row["cost_per_correct_task_usd"], 6)] for row in rows])


def gate(root: Path) -> str:
    record, rows = offline_part(root, "mart_gate_summary")
    if record is None:
        return missing(OFFLINE, "python -m tools.readme_tables offline")
    real, synthetic = split_synthetic(rows, "mart_gate_summary")
    parts = ["Offline build on DuckDB from the committed fixtures, not the lake."]
    for title, group in (("Real evaluations", real), ("Synthetic evaluations", synthetic)):
        if not group:
            parts.append(f"**{title}: none.**")
        for suite in sorted({row["suite"] for row in group}):
            parts += [f"**{title}**, suite {cell(suite)}:", gate_table([row for row in group if row["suite"] == suite])]
    only = sorted({configuration(row) for row in synthetic} - {configuration(row) for row in real})
    if only:
        parts.append(f"**Only synthetic results: {listed(only)}.** A generator chose which trials are correct. These rows show that the mart "
                     "works. They say nothing about a model, an agent or its cost.")
    return "\n\n".join(parts + [source_line(record, OFFLINE)])


def drills(root: Path) -> str:
    record, rows = offline_part(root, "mart_drill_slo")
    if record is None:
        return missing(OFFLINE, "python -m tools.readme_tables offline")
    node = {None: "", True: ", new node", False: ", running node"}
    parts = ["Offline build on DuckDB from the committed fixtures, not the lake."]
    for title, group in zip(("Real drill runs", "Synthetic drill runs"), split_synthetic(rows, "mart_drill_slo")):
        if not group:
            parts.append(f"**{title}: none.**")
            continue
        parts += [f"**{title}:**", markdown(
            ["Drill", "Source", "Runs", "Within the limit", "Median detection, s", "Runs with a detection time", "Median recovery, s",
             "Runs with a recovery time", "Recovery starts at"],
            [[row["drill"] + node[row["fresh_node"]], row["source"], row["runs"], of(row["runs_within_limit"], row["runs"]),
              number(row["median_detection_seconds"], 2), of(row["runs_detected"], row["runs"]), number(row["median_recovery_seconds"], 2),
              of(row["runs_recovered"], row["runs"]), row["recovery_from"]] for row in group])]
    return "\n\n".join(parts + [source_line(record, OFFLINE)])


def events(root: Path) -> str:
    record, rows = offline_part(root, "events")
    if record is None:
        return missing(OFFLINE, "python -m tools.readme_tables offline")
    parts = []
    for title, group in zip(("Real events", "Synthetic events"), split_synthetic(rows, "events")):
        parts += [f"**{title}: {sum(row['events'] for row in group)}**"]
        if group:
            parts.append(markdown(["Source", "Event type", "Events", "Batches"],
                                  [[row["source"], row["event_type"], row["events"], row["batches"]] for row in group]))
    return "\n\n".join(parts + [source_line(record, OFFLINE)])


PARITY = LAKE / "parity.md"
PARITY_HEAD = ["| Table | Rows DuckDB | Rows Athena | SHA-256 DuckDB | SHA-256 Athena | Equal |", "|---|---|---|---|---|---|"]
PARITY_ROW = re.compile(r"\| `([a-z0-9_]+)` \| (\d+|-) \| (\d+|-) \| (`[0-9a-f]{16}`|-) \| (`[0-9a-f]{16}`|-) \| (yes|\*\*no\*\*: [a-zA-Z0-9_, ]+) \|")


def parity(root: Path) -> str:
    """tools/parity.py writes Markdown, so its lines are read strictly and its verdict is checked again."""
    if not (root / PARITY).is_file():
        return missing(PARITY, "python tools/parity.py --number 0 --profile <name> --output results/lake/parity.md")
    lines = (root / PARITY).read_text(encoding="utf-8").splitlines()
    found = [PARITY_ROW.fullmatch(line) for line in lines[2:-2]]
    if lines[:2] != PARITY_HEAD or not found or None in found:
        raise TableError("parity.md is not the table of tools/parity.py")
    equal = 0
    for match in found:
        _, rows_d, rows_a, hash_d, hash_a, verdict = match.groups()
        same = rows_d == rows_a != "-" and hash_d == hash_a != "-"
        if verdict == "yes" and not same:
            raise TableError("parity.md calls a table equal that is not")
        equal += verdict == "yes"
    if lines[-2] or not lines[-1].startswith(f"{equal} of {len(found)} tables are equal."):
        raise TableError("the last line of parity.md does not agree with its table")
    return "\n".join([*lines, "", f"Source: `{PARITY.as_posix()}`. The file does not say when and from which commit it was made."])


MEASURE = "python -m tools.measure"
VOLUMES = ("1x", "100x")


def whole(record: dict, name: str, where: str) -> str:
    """A count or a sum. null means that the source did not say, which is not zero."""
    value = field(record, name, where)
    if value is None:
        return "unknown"
    return number(value, 0)


def build_result(root: Path, volume: str) -> tuple[dict | None, Path]:
    path = LAKE / f"build-{volume}.json"
    record = load(root, path)
    if record is not None and record.get("volume") != volume:
        raise TableError(f"{path.name} is not of the volume {volume}")
    return record, path


def build_missing(volume: str) -> str:
    return f"{MEASURE} build --profile <profile> --since <time> --until <time> --volume {volume}"


def build_row(record: dict, where: str) -> list:
    states = field(record, "states", where)
    if not isinstance(states, dict):
        raise TableError(f"{where}: states is not a table")
    seconds = [None if (value := field(record, name, where)) is None else number(value, 1) for name in ("engine_seconds", "wall_seconds")]
    return [of(states.get("SUCCEEDED", 0), field(record, "queries", where)), whole(record, "bytes_scanned", where), *seconds,
            number(field(record, "usd", where), 5)]


BUILD_COLUMNS = ["Queries that succeeded", "Bytes scanned", "Engine seconds, sum", "Wall seconds", "Cost, USD, calculated"]


def gaps(record: dict, volume: str) -> list[str]:
    count = record.get("queries_without_bytes")
    return [f"{count} queries of {volume} have no scanned bytes in the history, so the sum is too small."] if count else []


def last_build(root: Path) -> str:
    found = [(record, volume, path) for volume in VOLUMES for record, path in [build_result(root, volume)] if record is not None]
    if not found:
        return missing(LAKE / "build-1x.json", build_missing("1x"))
    record, volume, path = max(found, key=lambda item: item[0]["measured_at"])
    parts = [markdown(["Volume", *BUILD_COLUMNS], [[volume, *build_row(record, path.name)]]), *gaps(record, volume), source_line(record, path)]
    return "\n\n".join(parts)


def volumes(root: Path) -> str:
    """One line per volume. The size of the generated set comes from the file of its generator."""
    rows, notes = [], []
    for volume in VOLUMES:
        record, path = build_result(root, volume)
        rows.append([volume, *(["not measured yet"] * len(BUILD_COLUMNS) if record is None else build_row(record, path.name))])
        if record is not None:
            notes += [*gaps(record, volume), source_line(record, path)]
    generated = json.loads((root / "tools" / "make_volume.json").read_text(encoding="utf-8"))
    notes.append(f"100x is a name: the lake then also holds {whole(generated, 'events', 'make_volume.json')} generated tool calls "
                 f"({whole(generated, 'bytes', 'make_volume.json')} bytes of raw files, seed {cell(generated['seed'])}, all synthetic). "
                 "The 100x build does not read those raw files: it reads only a window of the real days. "
                 "Source: `tools/make_volume.json`.")
    return "\n\n".join([markdown(["Volume", *BUILD_COLUMNS], rows), *notes])


def scan_limit(root: Path) -> str:
    path = LAKE / "scan-limit.json"
    record = load(root, path)
    if record is None:
        return missing(path, f"{MEASURE} limit --profile <profile>")
    by_limit = field(record, "cancelled_by_limit", path.name)
    verdict = "The limit cancelled the query." if by_limit is True else "**The limit did not cancel the query, so the check is not met.**"
    return "\n\n".join([verdict, markdown(
        ["Query", "State", "Outcome", "Reason", "Limit, bytes", "Bytes scanned"],
        [[field(record, "query_id", path.name), field(record, "state", path.name), field(record, "outcome", path.name),
          field(record, "reason", path.name), whole(record, "scan_limit_bytes", path.name), whole(record, "bytes_scanned", path.name)]]),
        source_line(record, path)])


def lake_marts(root: Path) -> str:
    """How big the marts of the lake are. Real and synthetic rows are counted here again, apart."""
    rows, notes = [], []
    for name in MARTS:
        path = LAKE / f"{name}.json"
        record = load(root, path)
        if record is None:
            rows.append([name, *["not measured yet"] * 4])
            continue
        kinds = [str(row.get("synthetic")).lower() for row in records(record, path.name)]
        if set(kinds) - {"true", "false"}:
            raise TableError(f"{path.name}: synthetic is not true or false")
        rows.append([name, kinds.count("false"), kinds.count("true"), whole(record, "bytes_scanned", path.name),
                     number(field(record, "usd", path.name), 5)])
        notes.append(source_line(record, path))
    return "\n\n".join([markdown(["Mart in the lake", "Real rows", "Synthetic rows", "Bytes scanned", "Cost, USD, calculated"], rows), *notes])


REPLAY = ("Where the two can differ by definition: Brief 10 renders its README from a replay that is graded again with the rules of that commit, "
          "while the mart keeps the grades stored in the live file.")


def scoreboard(root: Path) -> str:
    """The result of tools/scoreboard.py. Nothing compared is never equal, whatever the file calls it."""
    path = LAKE / "scoreboard.json"
    record = load(root, path)
    if record is None:
        command = "python -m tools.scoreboard --evals <project50/evals/results> --mart results/lake/mart_gate_summary.json"
        return "\n\n".join([missing(path, command), "Not met, waiting for Brief 10: it has no live result yet.", REPLAY])
    status, compared = field(record, "status", path.name), field(record, "compared_rows", path.name)
    if not isinstance(compared, int) or isinstance(compared, bool) or status not in ("equal", "different", "no_live_result"):
        raise TableError(f"{path.name} has an unknown status or count")
    if status == "no_live_result":
        if compared:
            raise TableError(f"{path.name} has compared rows without a live result")
        return "\n\n".join(["**Nothing to compare.** Brief 10 has no live result, so the check is not met and waits for Brief 10.", REPLAY,
                            source_line(record, path)])
    differences, one_side = field(record, "differences", path.name), field(record, "only_on_one_side", path.name)
    if not isinstance(differences, list) or not isinstance(one_side, list) or any(not isinstance(item, dict) for item in [*differences, *one_side]):
        raise TableError(f"{path.name}: the differences are not a list of rows")
    if (status == "equal") != (compared > 0 and not differences and not one_side):
        raise TableError(f"{path.name}: the status does not agree with the rows")
    parts = [f"**{'Equal' if status == 'equal' else 'Different'}:** {compared} rows compared, {len(differences)} differences, "
             f"{len(one_side)} rows on one side only."]
    brief_10 = record.get("brief_10")
    if not isinstance(brief_10, dict) or brief_10.get("at_pinned_commit") is not True:
        parts.append("**Not checked:** whether the files of Brief 10 are those of the pinned commit.")
    if differences:
        names = ["where", "suite", "config", "task_split", "column", "brief_10", "mart"]
        parts.append(markdown(["Found in", "Suite", "Configuration", "Split", "Column", "Brief 10", "Mart"],
                              [[item.get(name) for name in names] for item in differences]))
    if one_side:
        names = ["only_in", "suite", "config", "task_split"]
        parts.append(markdown(["Only in", "Suite", "Configuration", "Split"], [[item.get(name) for name in names] for item in one_side]))
    return "\n\n".join([*parts, REPLAY, source_line(record, path)])


BLOCKS = {
    "mart_gate_summary": gate,
    "mart_drill_slo": drills,
    "events": events,
    "lake_marts": lake_marts,
    "parity": parity,
    "last_build": last_build,
    "volumes": volumes,
    "scan_limit": scan_limit,
    "scoreboard": scoreboard,
}


# --- README ---------------------------------------------------------------------------------------------------------

OPEN = re.compile(r"^<!-- table:(\S+) -->$")
CLOSE = "<!-- /table -->"


def filled(text: str, root: Path = ROOT, blocks=None) -> str:
    """The README with every block as it has to be. Every block has to be there once."""
    blocks = BLOCKS if blocks is None else blocks
    out, seen, inside = [], [], None
    for line in text.split("\n"):
        start = OPEN.match(line)
        if inside is None:
            if line == CLOSE:
                raise TableError("a block of README.md ends without a start")
            out.append(line)
            if start:
                inside = start.group(1)
                if inside not in blocks or inside in seen:
                    raise TableError(f"README.md has an unknown block or one twice: {inside}")
                seen.append(inside)
        elif start:
            raise TableError(f"the block {inside} of README.md does not end")
        elif line == CLOSE:
            block = blocks[inside](root)
            refuse_private(block, f"the block {inside}")
            out += ["", block, "", line]
            inside = None
    if inside is not None:
        raise TableError(f"the block {inside} of README.md does not end")
    left = [name for name in blocks if name not in seen]
    if left:
        raise TableError(f"README.md has no block for: {', '.join(left)}")
    return "\n".join(out)


def main(argv: list[str] | None = None, readme: Path = README, root: Path = ROOT) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0], allow_abbrev=False)
    parser.add_argument("command", choices=("offline", "write", "check"))
    command = parser.parse_args(argv).command
    try:
        if command == "offline":
            print(f"wrote {offline(root).relative_to(root).as_posix()}; now run `write`")
            return 0
        now = readme.read_bytes().decode("utf-8")
        new = filled(now, root)
        if command == "check":
            if now != new:
                print("README.md: a block is not what its result files say. Run python -m tools.readme_tables write", file=sys.stderr)
                return 1
            print(f"README.md: {len(BLOCKS)} blocks are current")
        elif now != new:
            readme.write_text(new, encoding="utf-8", newline="\n")
            print("README.md written")
        else:
            print("README.md was current")
        return 0
    except (TableError, OSError, UnicodeDecodeError) as error:
        text = error if isinstance(error, TableError) else type(error).__name__
        print(f"readme_tables: {text}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
