"""Does every compiled model and data test parse as Athena SQL? No AWS.

    python tools/check_athena_sql.py          (Linux, brief-11/requirements-ci.txt installed)

dbt compiles the project on DuckDB with the variable xdb_engine = athena, so the macros in dbt/macros/xdb/ write
their Athena form. sqlglot then reads every file in the Athena dialect. This proves the syntax and that no known
DuckDB function is left. It does not prove types, functions or results: only a build on Athena and
tools/parity.py do. Exit code 1 when a file fails.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / "build" / "athena-sql"
PROJECT = "rl_data"

# ops_releases does not compile without them. The values only have to have the right form.
RELEASE_VARS = {
    "release_id": "check-1",
    "release_invocation_id": "00000000-0000-0000-0000-000000000000",
    "release_commit": "0" * 40,
    "release_started_at": "2026-01-01T00:00:00.000Z",
    "release_finished_at": "2026-01-01T00:00:01.000Z",
}
# Exist on DuckDB only. sqlglot would accept them, because it reads an unknown function as a function call.
DUCKDB_ONLY = re.compile(
    r"\b(read_json|read_ndjson|read_parquet|json_extract_string|quantile_cont|median|strptime|strftime"
    r"|array_to_string|list_\w+|epoch_ms|string_agg)\s*\(|//|\bvarchar\s*\[\]|::", re.IGNORECASE)
# The source files of Brief 12 on DuckDB. On Athena the same source is the table rl_ops.<name>.
FIXTURE_TABLE = re.compile(r"read_ndjson\('[^']*/(\w+)\.ndjson'\)")


def problem(sql: str) -> str | None:
    """Why this text is not Athena SQL, or None."""
    import sqlglot

    sql = FIXTURE_TABLE.sub(r'"rl_ops"."\1"', sql)
    try:
        statements = [s for s in sqlglot.parse(sql, read="athena") if s is not None]
    except sqlglot.errors.SqlglotError as exc:
        return "does not parse: " + str(exc).splitlines()[0]
    if len(statements) != 1:
        return f"{len(statements)} statements instead of 1"
    # Without comments and string values, where these words are harmless.
    bare = re.sub(r"'(?:[^']|'')*'", "''", re.sub(r"--[^\n]*|/\*.*?\*/", " ", sql, flags=re.DOTALL))
    found = DUCKDB_ONLY.search(bare)
    return f"DuckDB only: {found.group(0).strip()}" if found else None


def compile_project(work: Path = WORK) -> Path:
    """Compiles into work/ and returns the folder of the compiled files."""
    import duckdb

    work.mkdir(parents=True, exist_ok=True)
    database = work / "empty.duckdb"
    database.unlink(missing_ok=True)
    with duckdb.connect(str(database)) as connection:
        # With the table there, stg_events compiles its incremental form, which holds the first one and more.
        connection.execute("CREATE SCHEMA rl_stg")
        connection.execute("CREATE TABLE rl_stg.stg_events (event_id VARCHAR)")
    env = {name: value for name, value in os.environ.items() if not name.startswith("AWS_")}
    env.update(RL_DUCKDB_PATH=str(database), DBT_PROFILES_DIR=".", DBT_TARGET_PATH=str(work / "target"),
               DBT_LOG_PATH=str(work / "logs"), DBT_SEND_ANONYMOUS_USAGE_STATS="false", NO_COLOR="1")
    # Unit tests are left out: they run on DuckDB only and are written for it.
    command = [str(Path(sys.executable).with_name("dbt")), "compile", "--target", "duckdb",
               "--select", "resource_type:model", "resource_type:test",
               # false: stg_events is compiled too. With the project's own value dbt has no such model to check.
               "--vars", json.dumps({"xdb_engine": "athena", "stg_events_external": False, **RELEASE_VARS})]
    done = subprocess.run(command, cwd=ROOT / "dbt", env=env, capture_output=True, text=True, encoding="utf-8")
    if done.returncode:
        raise SystemExit("dbt compile failed:\n" + done.stdout[-4000:] + done.stderr[-2000:])
    return work / "target"


def compiled(target: Path) -> dict[str, tuple[str, str]]:
    """unique ID -> (kind, SQL) of every model and data test in the manifest. A missing text is an error."""
    manifest = json.loads((target / "manifest.json").read_text(encoding="utf-8"))
    found = {}
    for name, node in manifest["nodes"].items():
        if node["resource_type"] in ("model", "test"):
            path = target / "compiled" / PROJECT / node["original_file_path"]
            if node["resource_type"] == "test" and node.get("test_metadata"):
                path = path / node["path"]
            found[name] = (node["resource_type"], path.read_text(encoding="utf-8"))
    return found


def main() -> int:
    files = compiled(compile_project())
    failed = {name: why for name, (_, sql) in sorted(files.items()) if (why := problem(sql))}
    for name, why in failed.items():
        print(f"FAIL {name}: {why}")
    models = sum(kind == "model" for kind, _ in files.values())
    print(f"Athena SQL: {models} models and {len(files) - models} data tests read, {len(failed)} failed")
    return 1 if failed or not models else 0


if __name__ == "__main__":
    sys.exit(main())
