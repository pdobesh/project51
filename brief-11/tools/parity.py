"""Do DuckDB and Athena build the same tables? Run by the owner or by dbt-pr.yml, never by Claude.

    python tools/parity.py --number 0 --profile <name>       (asks before it starts)
    python tools/parity.py --number <pull request> --pipeline   (GitHub Actions, credentials from the environment)

It uploads the committed fixtures to pr/<number>/parity/ of the lake bucket, makes the database
rl_pr_<number>_parity with external tables over them, builds seeds, core and marts there and on DuckDB, reads every
row of both, and compares counts and SHA-256 of a canonical text. Then it removes what it made, also after an error.
--clean removes the rest of a run that was killed. Needs brief-11/requirements-athena.txt and -ci.txt.

Exit code: 0 equal, 1 a table differs, 2 it could not compare or left something behind.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.probe_safety import Masker  # noqa: E402

REGION = "eu-north-1"
WORKGROUP = "rl-data-ci"
RAW = ROOT / "fixtures" / "raw"
OPS = ROOT / "dbt" / "fixtures" / "ops"
WORK = ROOT / "build" / "parity"
SELECT = ["+path:models/core", "+path:models/marts"]
READ_ONLY_IDENTITY = "claude-ro"

EVENT_COLUMNS = {
    "event_id": "string", "event_type": "string", "schema_version": "int", "occurred_at": "string",
    "source_repo": "string", "source_commit": "string", "source_path": "string", "synthetic": "boolean",
    "payload": "string", "content_sha256": "string",
}
# Times stay text, as in the fixtures; the models cast them.
OPS_COLUMNS = {
    "ops_batches": {
        "batch_id": "string", "source": "string", "dt": "string", "status": "string", "reason": "string", "label": "string",
        "row_count": "bigint", "landed_at": "string", "published_at": "string", "rows_inserted": "bigint",
        "rows_existing": "bigint", "rows_deleted": "bigint", "recorded_at": "string",
    },
    "ops_dq_results": {
        "batch_id": "string", "source": "string", "dt": "string", "check_name": "string", "event_type": "string",
        "column_name": "string", "severity": "string", "failing_rows": "bigint", "row_count": "bigint",
        "metric_name": "string", "metric_value": "double", "limit_value": "double", "recorded_at": "string",
    },
}


class ParityError(Exception):
    """The comparison could not be made."""


# --- canonical form ---------------------------------------------------------------------------------------------


def _number(value: Decimal) -> str:
    if not value.is_finite():
        return f"n:{value}"
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "n:" + ("0" if text in ("-0", "") else text)


def canonical(value) -> str | None:
    """One value as text that does not depend on the engine: a letter for the kind, then the value.

    A double keeps 12 significant digits: the engines may differ in the last bit of a sum or a quotient. A decimal is
    exact. A time has always 6 decimals. null stays null, so it is never the same as an empty text.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        return "b:true" if value else "b:false"
    if isinstance(value, int):
        return f"n:{value}"
    if isinstance(value, float):
        return _number(Decimal(f"{value:.12g}"))
    if isinstance(value, Decimal):
        return _number(value)
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            raise ParityError("a time with a zone: every time in the tables is UTC without zone")
        return "t:" + value.isoformat(sep="T", timespec="microseconds")
    if isinstance(value, date):
        return "d:" + value.isoformat()
    if isinstance(value, str):
        return "s:" + value
    raise ParityError(f"no canonical form for a value of type {type(value).__name__}")


def from_athena(text: str | None, kind: str):
    """GetQueryResults returns every value as text; the column type says what it was."""
    if text is None:
        return None
    kind = kind.lower().split("(")[0]
    if kind in ("varchar", "char", "string"):
        return text
    if kind == "boolean":
        return {"true": True, "false": False}[text]
    if kind in ("tinyint", "smallint", "integer", "int", "bigint"):
        return int(text)
    if kind == "decimal":
        return Decimal(text)
    if kind in ("double", "float", "real"):
        return float(text)
    if kind == "timestamp":
        return datetime.fromisoformat(text)
    if kind == "date":
        return date.fromisoformat(text)
    raise ParityError(f"no rule for the Athena type {kind}")


@dataclass
class Table:
    columns: list[str]
    rows: list[tuple]

    def lines(self) -> list[str]:
        """One JSON array per row, columns by name, rows sorted: the order of either engine does not matter."""
        order = sorted(range(len(self.columns)), key=lambda i: self.columns[i])
        return sorted(json.dumps([canonical(row[i]) for i in order], ensure_ascii=True, separators=(",", ":")) for row in self.rows)

    def sha256(self) -> str:
        text = "\n".join([json.dumps(sorted(self.columns)), *self.lines()]) + "\n"
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    def column_values(self, name: str) -> list[str]:
        i = self.columns.index(name)
        return sorted(json.dumps(canonical(row[i])) for row in self.rows)


@dataclass
class Result:
    name: str
    duckdb: Table | None
    athena: Table | None

    @property
    def equal(self) -> bool:
        return self.duckdb is not None and self.athena is not None and self.duckdb.sha256() == self.athena.sha256()

    def reason(self) -> str:
        """What differs, as names only. Never a value: the text goes to a public log."""
        if self.duckdb is None or self.athena is None:
            return "missing on " + ("DuckDB" if self.duckdb is None else "Athena")
        if self.equal:
            return ""
        different = sorted(set(self.duckdb.columns) ^ set(self.athena.columns))
        if different:
            return "columns on one side only: " + ", ".join(different)
        if len(self.duckdb.rows) != len(self.athena.rows):
            return "row counts"
        wrong = [c for c in sorted(self.duckdb.columns) if self.duckdb.column_values(c) != self.athena.column_values(c)]
        return "values of " + ", ".join(wrong) if wrong else "the same values in other rows"


def compare(duck: dict[str, Table], athena: dict[str, Table]) -> list[Result]:
    return [Result(name, duck.get(name), athena.get(name)) for name in sorted(duck.keys() | athena.keys())]


def markdown(results: list[Result]) -> str:
    def cell(table: Table | None) -> tuple[str, str]:
        return ("-", "-") if table is None else (str(len(table.rows)), f"`{table.sha256()[:16]}`")

    lines = ["| Table | Rows DuckDB | Rows Athena | SHA-256 DuckDB | SHA-256 Athena | Equal |", "|---|---|---|---|---|---|"]
    for result in results:
        (rows_d, hash_d), (rows_a, hash_a) = cell(result.duckdb), cell(result.athena)
        verdict = "yes" if result.equal else f"**no**: {result.reason()}"
        lines.append(f"| `{result.name}` | {rows_d} | {rows_a} | {hash_d} | {hash_a} | {verdict} |")
    lines += ["", f"{sum(r.equal for r in results)} of {len(results)} tables are equal. The hashes are cut to 16 characters; the comparison uses all 64."]
    return "\n".join(lines) + "\n"


# --- the scratch database -----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Scratch:
    number: int
    account: str

    @property
    def database(self) -> str:
        return f"rl_pr_{self.number}_parity"

    @property
    def prefix(self) -> str:
        # The same rule as in dbt/profiles.yml: rl_pr_7_parity writes below pr/7/parity/.
        return f"pr/{self.number}/parity/"

    @property
    def lake(self) -> str:
        return f"rl-data-lake-{self.account}-{REGION}"

    @property
    def results(self) -> str:
        return f"rl-data-athena-results-{self.account}-{REGION}"


def _table_input(name: str, columns: dict[str, str], location: str, partitions: dict[str, str], parameters: dict[str, str]) -> dict:
    def listed(items: dict[str, str]) -> list[dict]:
        return [{"Name": key, "Type": kind} for key, kind in items.items()]

    return {
        "Name": name, "TableType": "EXTERNAL_TABLE", "PartitionKeys": listed(partitions),
        "Parameters": {"EXTERNAL": "TRUE", "classification": "json", **parameters},
        "StorageDescriptor": {
            "Columns": listed(columns), "Location": location,
            "InputFormat": "org.apache.hadoop.mapred.TextInputFormat",
            "OutputFormat": "org.apache.hadoop.hive.ql.io.HiveIgnoreKeyTextOutputFormat",
            "SerdeInfo": {"SerializationLibrary": "org.openx.data.jsonserde.JsonSerDe"},
        },
    }


def table_inputs(scratch: Scratch, raw: Path = RAW) -> list[dict]:
    """The external tables: the raw events, as rl_raw.events in infra/11-lake, and two tables of Brief 12."""
    sources = sorted({path.name.removeprefix("source=") for path in raw.glob("source=*")})
    days = sorted({path.name.removeprefix("dt=") for path in raw.glob("source=*/dt=*")})
    if not days:
        raise ParityError("no fixtures under fixtures/raw/")
    base = f"s3://{scratch.lake}/{scratch.prefix}"
    projection = {
        "projection.enabled": "true",
        "projection.source.type": "enum", "projection.source.values": ",".join(sources),
        "projection.dt.type": "date", "projection.dt.format": "yyyy-MM-dd", "projection.dt.range": f"{days[0]},{days[-1]}",
    }
    tables = [_table_input("events", EVENT_COLUMNS, base + "raw/", {"source": "string", "dt": "string"}, projection)]
    return tables + [_table_input(name, columns, f"{base}ops/{name}/", {}, {}) for name, columns in OPS_COLUMNS.items()]


def uploads(raw: Path = RAW, ops: Path = OPS) -> dict[str, Path]:
    """Key below the scratch prefix -> file."""
    found = {"raw/" + path.relative_to(raw).as_posix(): path for path in sorted(raw.glob("source=*/dt=*/batch=*/events.ndjson"))}
    return found | {f"ops/{name}/{name}.ndjson": ops / f"{name}.ndjson" for name in OPS_COLUMNS}


class Lake:
    """The AWS calls. `clients` has s3, glue and athena; the tests pass fakes."""

    def __init__(self, scratch: Scratch, clients: dict, sleep=time.sleep):
        self.scratch, self.clients, self.sleep = scratch, clients, sleep

    def _keys(self) -> list[str]:
        pages = self.clients["s3"].get_paginator("list_objects_v2").paginate(Bucket=self.scratch.lake, Prefix=self.scratch.prefix)
        return [item["Key"] for page in pages for item in page.get("Contents", [])]

    def _databases(self) -> set[str]:
        pages = self.clients["glue"].get_paginator("get_databases").paginate()
        return {item["Name"] for page in pages for item in page["DatabaseList"]}

    def refuse_leftovers(self) -> None:
        """Before anything is made. Afterwards everything in the database and under the prefix is ours to remove."""
        if self.scratch.database in self._databases() or self._keys():
            raise ParityError(f"{self.scratch.database} or {self.scratch.prefix} exists already, from an earlier run or one that still "
                              "runs. When nothing runs, remove it with --clean.")

    def fill(self) -> None:
        self.clients["glue"].create_database(DatabaseInput={"Name": self.scratch.database})
        for key, path in uploads().items():
            self.clients["s3"].put_object(Bucket=self.scratch.lake, Key=self.scratch.prefix + key, Body=path.read_bytes())
        for table in table_inputs(self.scratch):
            self.clients["glue"].create_table(DatabaseName=self.scratch.database, TableInput=table)

    def query(self, sql: str) -> Table:
        athena = self.clients["athena"]
        query = athena.start_query_execution(QueryString=sql, WorkGroup=WORKGROUP)["QueryExecutionId"]
        for _ in range(300):
            status = athena.get_query_execution(QueryExecutionId=query)["QueryExecution"]["Status"]
            if status["State"] not in ("QUEUED", "RUNNING"):
                break
            self.sleep(1)
        else:
            athena.stop_query_execution(QueryExecutionId=query)
            raise ParityError("a query did not finish in 5 minutes")
        if status["State"] != "SUCCEEDED":
            raise ParityError("a query failed: " + status.get("StateChangeReason", status["State"]))
        columns, rows = [], []
        for page in athena.get_paginator("get_query_results").paginate(QueryExecutionId=query):
            columns = page["ResultSet"]["ResultSetMetadata"]["ColumnInfo"]
            rows += [[cell.get("VarCharValue") for cell in row["Data"]] for row in page["ResultSet"]["Rows"]]
        names = [column["Name"] for column in columns]
        if not rows or rows.pop(0) != names:  # the first row of a SELECT is the header
            raise ParityError("the result has no header row")
        return Table(names, [tuple(from_athena(cell, column["Type"]) for cell, column in zip(row, columns)) for row in rows])

    def tables(self, names: list[str]) -> dict[str, Table]:
        pages = self.clients["glue"].get_paginator("get_tables").paginate(DatabaseName=self.scratch.database)
        there = {item["Name"] for page in pages for item in page["TableList"]}
        return {name: self.query(f'select * from "{self.scratch.database}"."{name}"') for name in names if name in there}

    def clean(self) -> None:
        """The scratch database and the scratch prefix, nothing else: both names are fixed by the class Scratch."""
        glue, s3 = self.clients["glue"], self.clients["s3"]
        if self.scratch.database in self._databases():
            pages = glue.get_paginator("get_tables").paginate(DatabaseName=self.scratch.database)
            for name in [item["Name"] for page in pages for item in page["TableList"]]:
                glue.delete_table(DatabaseName=self.scratch.database, Name=name)
            glue.delete_database(Name=self.scratch.database)
        keys = self._keys()
        for start in range(0, len(keys), 1000):
            answer = s3.delete_objects(Bucket=self.scratch.lake, Delete={"Objects": [{"Key": key} for key in keys[start:start + 1000]], "Quiet": True})
            if answer.get("Errors"):
                raise ParityError(f"{len(answer['Errors'])} objects under {self.scratch.prefix} were not deleted")


# --- the two builds -----------------------------------------------------------------------------------------------


def dbt_command(target: str, scratch: Scratch | None) -> list[str]:
    # The pipeline of Brief 12 is not part of the comparison: stg_events is dbt's own here.
    variables = {"stg_events_external": False}
    if scratch:
        variables |= {"scratch_schema": scratch.database, "raw_schema": scratch.database, "ops_schema": scratch.database}
    # Unit tests are written for DuckDB and need no data. The data tests run on both.
    return [str(Path(sys.executable).with_name("dbt")), "build", "--target", target, "--select", *SELECT,
            # A test is run only when everything it reads is selected: one reads a staging view that no mart needs.
            "--indirect-selection", "cautious",
            "--exclude-resource-type", "unit_test", "--vars", json.dumps(variables)]


def build(target: str, scratch: Scratch | None, profile: str | None, masker: Masker, run=subprocess.run) -> None:
    """dbt writes compiled SQL and logs below build/, which Git ignores; what goes to the terminal is masked."""
    env = {**os.environ, "DBT_PROFILES_DIR": ".", "DBT_SEND_ANONYMOUS_USAGE_STATS": "false", "NO_COLOR": "1",
           "RL_DUCKDB_PATH": str(WORK / "parity.duckdb"), "DBT_TARGET_PATH": str(WORK / target), "DBT_LOG_PATH": str(WORK / "logs")}
    if scratch:
        env.update(RL_LAKE_BUCKET=scratch.lake, RL_RESULTS_BUCKET=scratch.results, RL_RESULTS_PREFIX="ci", RL_ATHENA_WORKGROUP=WORKGROUP)
        if profile:
            env["AWS_PROFILE"] = profile
    done = run(dbt_command(target, scratch), cwd=ROOT / "dbt", env=env, capture_output=True, text=True, encoding="utf-8")
    print(masker.text(done.stdout)[-3000:])
    if done.returncode:
        raise ParityError(f"dbt build on {target} failed")


def duckdb_tables(path: Path) -> dict[str, Table]:
    """Everything in rl_core and rl_mart."""
    import duckdb

    with duckdb.connect(str(path), read_only=True) as connection:
        names = connection.execute("select table_schema, table_name from information_schema.tables where table_schema in ('rl_core', 'rl_mart')").fetchall()
        found = {}
        for schema, name in names:
            result = connection.execute(f'select * from "{schema}"."{name}"')
            found[name] = Table([column[0] for column in result.description], result.fetchall())
    return found


def parity(lake: Lake, profile: str | None, masker: Masker, build=build, read=duckdb_tables) -> list[Result]:
    WORK.mkdir(parents=True, exist_ok=True)
    (WORK / "parity.duckdb").unlink(missing_ok=True)
    build("duckdb", None, None, masker)
    duck = read(WORK / "parity.duckdb")
    if not duck:
        raise ParityError("DuckDB built no core or mart table")
    lake.refuse_leftovers()
    try:
        lake.fill()
        build("athena", lake.scratch, profile, masker)
        return compare(duck, lake.tables(sorted(duck)))
    finally:
        lake.clean()


def parse(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Compares the core and mart tables of DuckDB and Athena.", allow_abbrev=False)
    parser.add_argument("--number", type=int, required=True, help="pull request; 0 for a run by hand")
    who = parser.add_mutually_exclusive_group(required=True)
    who.add_argument("--profile", help="AWS profile, no default")
    who.add_argument("--pipeline", action="store_true", help="GitHub Actions only: credentials of the job, no question")
    parser.add_argument("--clean", action="store_true", help="only remove what an earlier run left")
    parser.add_argument("--output", type=Path, default=WORK / "parity.md", help="where the Markdown table goes")
    args = parser.parse_args(argv)
    if args.number < 0:
        parser.error("--number must be 0 or more")
    if args.pipeline and os.environ.get("GITHUB_ACTIONS") != "true":
        parser.error("--pipeline works only in GitHub Actions; by hand use --profile")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse(argv)
    import boto3

    session = boto3.Session(profile_name=args.profile, region_name=REGION)
    masker = Masker(None)
    try:
        identity = session.client("sts").get_caller_identity()
        masker = Masker(identity["Account"])
        if re.search(rf"[/:]{READ_ONLY_IDENTITY}(/|$)", identity["Arn"]):
            raise ParityError(f"{READ_ONLY_IDENTITY} is Claude's read-only identity and must not run this")
        scratch = Scratch(args.number, identity["Account"])
        print(f"Database {scratch.database} and {scratch.prefix} in the lake bucket, workgroup {WORKGROUP}.")
        print("Both are removed." if args.clean else "Creates both, runs one dbt build with its data tests on Athena, removes both. "
              "Each query is billed for at least 10 MB.")
        if not args.pipeline and input("Type yes to go on: ").strip() != "yes":
            print("Nothing done.")
            return 2
        lake = Lake(scratch, {name: session.client(name) for name in ("s3", "glue", "athena")})
        if args.clean:
            lake.clean()
            print("Clean.")
            return 0
        results = parity(lake, args.profile, masker)
    except Exception as exc:  # the text can hold the account ID, so no traceback
        print(masker.text(f"{type(exc).__name__}: {exc}"), file=sys.stderr)
        return 2
    text = markdown(results)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(text, encoding="utf-8", newline="\n")
    print(text)
    return 0 if all(result.equal for result in results) else 1


if __name__ == "__main__":
    sys.exit(main())
