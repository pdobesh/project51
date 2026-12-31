"""Fill the gold rows of a question file from the pinned release. Run by the owner, with the owner's profile, after
they reviewed the queries.

    python -m tools.gold --profile <profile> [--file <questions file>] [--workgroup rl-data-etl] [--redo]

It runs each reviewed query of the file in Athena and writes the result into `rows`. It reads only the queries of the
file, never the answers of query_metric, so the gold stays a second reading. It runs one SELECT over tables of rl_serve
and nothing else, and only while the release record names the release of the file. Rows that are filled stay, unless
--redo.

It prints IDs and counts only, never a text, a query or a value, so it can run on the held-out file too.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import sqlglot
import yaml
from sqlglot import exp

from agent.gateway_client import REGION
from agent.masking import mask
from gateway.functions.metric.athena import FINAL
from gateway.functions.metric.switch import RELEASE_PARAMETER

DEFAULT_FILE = Path(__file__).resolve().parents[1] / "evals" / "data_qa" / "questions.yaml"
DATABASE = "rl_serve"
CATALOG = "AwsDataCatalog"
WORKGROUP = "rl-data-etl"
MAX_ROWS = 50
TIME_LIMIT_SECONDS = 60.0
POLL_SECONDS = 1.0
ATTEMPTS = 3  # of one Athena call that fails on the way (TLS, connection, timeout)
RETRY_SECONDS = 2.0
# sqlglot logs the whole text of a statement it cannot parse; a held-out query must not reach a terminal.
logging.getLogger("sqlglot").setLevel(logging.CRITICAL)
INTEGERS = {"tinyint", "smallint", "integer", "bigint"}
NUMBERS = {"float", "real", "double", "decimal"}


class GoldError(Exception):
    """A gold result cannot be written. The message names the question, never its content."""


def check_query(sql: str, where: str) -> None:
    """One SELECT that reads tables of rl_serve only."""
    try:
        statements = sqlglot.parse(sql, read="athena")
    except sqlglot.errors.SqlglotError:
        raise GoldError(f"{where}: the query does not parse") from None
    if len(statements) != 1 or not isinstance(statements[0], exp.Query):
        raise GoldError(f"{where}: the query is not one SELECT")
    tree = statements[0]
    names = {cte.alias for cte in tree.find_all(exp.CTE)}
    for table in tree.find_all(exp.Table):
        own = table.db == DATABASE and table.catalog.lower() in ("", CATALOG.lower())
        if not own and not (not table.db and not table.catalog and table.name in names):
            raise GoldError(f"{where}: the query reads a table outside {DATABASE}")


def typed(value: str | None, kind: str) -> object:
    if value is None:
        return None
    base = kind.lower().split("(")[0]
    if base in INTEGERS:
        return int(value)
    if base in NUMBERS:
        return float(value)
    if base == "boolean":
        return {"true": True, "false": False}[value]
    return value


def aws_error(exc: Exception) -> tuple[str, bool]:
    """(code of a client error or class of a botocore error, whether the call failed on the way). Anything else is
    a bug and is raised again. Never the text of the error: it can quote the query. botocore is not imported: CI has
    none."""
    response = getattr(exc, "response", None)
    if isinstance(response, dict) and isinstance(response.get("Error"), dict):
        return str(response["Error"].get("Code", "Unknown")), False
    if not (type(exc).__module__ or "").startswith(("botocore", "urllib3")):
        raise exc
    return type(exc).__name__, bool({"ConnectionError", "HTTPClientError"} & {base.__name__ for base in type(exc).__mro__})


def ask(call: Callable[..., Any], where: str, sleep: Callable[[float], None], **arguments: Any) -> Any:
    """One Athena call. A transport error is tried again, ATTEMPTS times in all."""
    for attempt in range(1, ATTEMPTS + 1):
        try:
            return call(**arguments)
        except Exception as exc:  # noqa: BLE001 - see aws_error
            code, transport = aws_error(exc)
            if not transport or attempt == ATTEMPTS:
                raise GoldError(f"{where}: the call to Athena failed with {code}") from None
            sleep(RETRY_SECONDS)


def stop(athena: Any, query_id: str) -> None:
    """As far as it goes: the query has failed here already."""
    try:
        athena.stop_query_execution(QueryExecutionId=query_id)
    except Exception as exc:  # noqa: BLE001 - see aws_error
        aws_error(exc)


def run_query(athena: Any, sql: str, workgroup: str, where: str, clock: Callable[[], float] = time.monotonic,
              sleep: Callable[[float], None] = time.sleep) -> list[list]:
    # One token for all attempts: if the answer to a start is lost, the next one gets the same query, not a second.
    query_id = ask(athena.start_query_execution, where, sleep, QueryString=sql, ClientRequestToken=str(uuid.uuid4()),
                   QueryExecutionContext={"Catalog": CATALOG, "Database": DATABASE}, WorkGroup=workgroup)["QueryExecutionId"]
    deadline = clock() + TIME_LIMIT_SECONDS
    try:
        while (status := ask(athena.get_query_execution, where, sleep, QueryExecutionId=query_id)["QueryExecution"]["Status"])["State"] not in FINAL:
            if clock() >= deadline:
                stop(athena, query_id)
                raise GoldError(f"{where}: the query ev:athena:{query_id} was stopped after {TIME_LIMIT_SECONDS:.0f} seconds")
            sleep(POLL_SECONDS)
    except GoldError as err:
        if "was stopped" in str(err):
            raise
        stop(athena, query_id)  # its state is unknown, so no result of it is read
        raise GoldError(f"{err}; no result of the query ev:athena:{query_id} was read") from None
    if status["State"] != "SUCCEEDED":
        raise GoldError(f"{where}: the query ev:athena:{query_id} ended as {status['State']}; read it in the Athena console")
    result = ask(athena.get_query_results, where, sleep, QueryExecutionId=query_id, MaxResults=MAX_ROWS + 2)["ResultSet"]  # header and one too many
    kinds = [column["Type"] for column in result["ResultSetMetadata"]["ColumnInfo"]]
    rows = [[typed(cell.get("VarCharValue"), kind) for cell, kind in zip(row["Data"], kinds, strict=True)] for row in result["Rows"][1:]]
    if not rows:
        raise GoldError(f"{where}: the query gave no row; a gold without rows is refused, so change the period")
    if len(rows) > MAX_ROWS:
        raise GoldError(f"{where}: more than {MAX_ROWS} rows")
    if len(rows[0]) > 4:
        raise GoldError(f"{where}: more than 4 columns")
    if all(row[-1] is None for row in rows):
        raise GoldError(f"{where}: the query gave no value, only null; arm T would refuse such a result, so change the period")
    return rows


def golds(document: dict) -> list[tuple[str, dict]]:
    """(ID of the question or reading, its gold mapping)"""
    found = []
    for question in document["questions"]:
        if "gold" in question:
            found.append((question["id"], question["gold"]))
        for number, reading in enumerate(question.get("interpretations", []), start=1):
            found.append((f"{question['id']} interpretation {number}", reading["gold"]))
    return found


def write(path: Path, comments: str, document: dict) -> None:
    temporary = path.with_name(path.name + ".tmp")
    try:
        temporary.write_text(comments + yaml.safe_dump(document, sort_keys=False, width=1000, default_flow_style=None, allow_unicode=True),
                             encoding="utf-8", newline="\n")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)  # never a second copy of a held-out file


def release_record(ssm: Any) -> str:
    try:
        return ssm.get_parameter(Name=RELEASE_PARAMETER)["Parameter"]["Value"]
    except Exception as exc:  # noqa: BLE001 - see aws_error
        raise GoldError(f"the release record cannot be read: {aws_error(exc)[0]}") from None


def fill(path: Path, ssm: Any, athena: Any, workgroup: str = WORKGROUP, redo: bool = False, **timing: Any) -> tuple[int, int, list[str]]:
    """(filled, kept, errors). With redo every gold is emptied before the first query: after a failed or interrupted run
    old rows would look like a result of the pinned release, and a plain rerun would keep them."""
    text = path.read_text(encoding="utf-8")
    document = yaml.safe_load(text)
    comments = "".join(line + "\n" for line in text.splitlines() if line.startswith("#"))
    value = release_record(ssm)
    record = json.loads(value)
    pinned = document["release"]["serve_release_id"]
    if record.get("serve_release_id") != pinned:
        raise GoldError("the release record does not name the release of the file, so the tables are not the pinned ones")
    if redo:
        for _, gold in golds(document):
            gold["rows"] = []
        write(path, comments, document)
    queries: list[tuple[str, dict, str]] = []
    kept = 0
    for where, gold in golds(document):
        if gold.get("rows"):
            kept += 1
            continue
        query = (path.parent / gold["query"]).resolve()
        if not query.is_relative_to(path.parent.resolve()) or not query.is_file():
            raise GoldError(f"{where}: the query file is missing or outside the folder of the question file")
        sql = query.read_text(encoding="utf-8")
        check_query(sql, where)  # all of them before the first one runs
        queries.append((where, gold, sql))
    filled, errors = 0, []
    for where, gold, sql in queries:
        try:
            gold["rows"] = run_query(athena, sql, workgroup, where, **timing)
            filled += 1
        except GoldError as err:
            errors.append(str(err))
    if filled:
        if release_record(ssm) != value:
            raise GoldError("the release record changed during the run, so the results can come from two releases; none was written")
        write(path, comments, document)
    return filled, kept, errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--profile", required=True, help="your profile that may query rl_serve and read the release record")
    parser.add_argument("--file", type=Path, default=DEFAULT_FILE)
    parser.add_argument("--workgroup", default=WORKGROUP)
    parser.add_argument("--redo", action="store_true", help="also run the queries whose rows are filled")
    args = parser.parse_args(argv)

    import boto3

    try:
        session = boto3.Session(profile_name=args.profile, region_name=REGION)
        filled, kept, errors = fill(args.file, session.client("ssm"), session.client("athena"), args.workgroup, args.redo)
    except GoldError as err:
        print(f"FAILED: {mask(str(err))}" + ("; repeat it with --redo" if args.redo else ""), file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - a traceback or a YAML error can quote the file
        print(f"FAILED: {type(exc).__name__}", file=sys.stderr)
        return 1
    for error in errors:
        print(mask(error), file=sys.stderr)
    print(f"{filled} gold results written, {kept} kept, {len(errors)} failed")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
