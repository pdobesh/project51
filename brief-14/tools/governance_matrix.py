"""The matrix of role and column for infra/14-governance, and the proof that its destroy left nothing behind.
Run by the owner, live. The order of all steps is in infra/14-governance/README.md.

    python -m tools.governance_matrix rows                                      no AWS call: print the rows
    python -m tools.governance_matrix before --control-profile <profile> --control-workgroup <workgroup>
    python -m tools.governance_matrix during --control-profile ... --control-workgroup ... [--save]
    python -m tools.governance_matrix after  --control-profile ... --control-workgroup ... [--save]

Two roles ask the same questions:

    reader    rl-data-core-reader, the one role that is opted in. It must not see the hidden column.
    control   an identity of the owner that reads rl_core through IAM. It must see everything, in every phase:
              that is the proof that hybrid mode changed nothing for the others. It must be a data lake
              administrator or read-only administrator, because only those can list the opt-ins.

A refusal alone proves little: a misspelt column is refused too. A row where the reader must be refused counts
only when the control got an answer to the same question.

"before" writes the state of Lake Formation to build/governance/before.json (gitignored: it names every principal
of the account). "during" compares with it and allows only the additions of the stack. "after" allows none.

The queries count and never read a value. The report holds no row, and it is masked.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from agent.masking import mask, mask_tree

BRIEF = Path(__file__).resolve().parents[1]
CONFIG = BRIEF / "infra" / "14-governance" / "governance.json"
BEFORE = BRIEF / "build" / "governance" / "before.json"
RESULTS = BRIEF / "results" / "data-agent" / "governance"
REGION = "eu-north-1"
PHASES = ("before", "during", "after")
OK, REFUSED, ERROR = "ok", "refused", "error"
WAIT_S = 120.0
DETAIL_MAX = 300
# Athena names a column the caller may not see as one that does not exist.
REFUSAL = re.compile(r"COLUMN_NOT_FOUND|access ?denied|not authorized|insufficient (lake formation )?permission", re.IGNORECASE)
# Who changed an entry and when is not part of the state.
VOLATILE = {"LastUpdated", "LastUpdatedBy", "LastModified", "CatalogId", "TableCatalogId", "VersionId"}


class GovernanceError(Exception):
    """The check cannot run, or its result would mean nothing."""


def load_config(path: Path = CONFIG) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


# --- the rows ---------------------------------------------------------------------------------------------------


def query_rows(config: dict, phase: str) -> list[dict]:
    """The Athena questions. `expected` is what the caller must get: ok or refused."""
    table = f"{config['database']}.{config['table']}"
    hidden = config["hidden_column"]
    columns = [(f"column {name}", f"SELECT count({name}) FROM {table}", OK) for name in config["visible_columns"]]
    columns.append((f"column {hidden}", f"SELECT count({hidden}) FROM {table}", REFUSED))
    # The ways around a hidden column: a filter on it, and the minimum and maximum that Iceberg keeps per file.
    columns.append((f"filter on {hidden}", f"SELECT count(*) FROM {table} WHERE {hidden} IS NOT NULL", REFUSED))
    columns.append(("metadata table $files", f'SELECT count(*) FROM "{config["database"]}"."{config["table"]}$files"', REFUSED))
    others = [(f"table {name}", f"SELECT count(*) FROM {name}", REFUSED) for name in config["unchanged_tables"]]

    rows = [{"role": "control", "subject": subject, "sql": sql, "expected": OK} for subject, sql, _ in columns + others]
    if phase == "during":  # the reader's workgroup exists only then
        rows += [{"role": "reader", "subject": subject, "sql": sql, "expected": expected} for subject, sql, expected in columns + others]
    return rows


def judge(rows: list[dict]) -> list[dict]:
    """Adds `passed`. A refusal of the reader counts only next to an answer for the control."""
    answered = {row["subject"] for row in rows if row["role"] == "control" and row["outcome"] == OK}
    for row in rows:
        row["passed"] = row["outcome"] == row["expected"] and (row["expected"] == OK or row["subject"] in answered)
    return rows


# --- asking AWS -------------------------------------------------------------------------------------------------


def _client_error(exc: Exception) -> tuple[str, str]:
    error = (getattr(exc, "response", None) or {}).get("Error")
    if not error:
        raise exc
    return error.get("Code", ""), error.get("Message", "")


def _refused_or_error(text: str) -> tuple[str, str]:
    return (REFUSED if REFUSAL.search(text) else ERROR), text


def run_query(athena: Any, sql: str, workgroup: str, clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep) -> tuple[str, str]:
    """(ok, refused or error; the evidence ID or Athena's reason)"""
    try:
        query = athena.start_query_execution(QueryString=sql, WorkGroup=workgroup)["QueryExecutionId"]
        deadline = clock() + WAIT_S
        while True:
            status = athena.get_query_execution(QueryExecutionId=query)["QueryExecution"]["Status"]
            if status["State"] == "SUCCEEDED":
                return OK, f"ev:athena:{query}"
            if status["State"] in ("FAILED", "CANCELLED"):
                return _refused_or_error(status.get("StateChangeReason", status["State"]))
            if clock() > deadline:
                athena.stop_query_execution(QueryExecutionId=query)
                return ERROR, f"no result after {WAIT_S:.0f} s"
            sleep(1.0)
    except Exception as exc:  # noqa: BLE001 - botocore's ClientError, read by its code; anything else is raised again
        return _refused_or_error(": ".join(_client_error(exc)))


def table_columns(glue: Any, config: dict) -> list[str]:
    table = glue.get_table(DatabaseName=config["database"], Name=config["table"])["Table"]
    return [column["Name"] for column in table["StorageDescriptor"]["Columns"]]


def _fact(check: str, passed: bool, detail: object) -> dict:
    return {"check": check, "passed": passed, "detail": detail}


def every_column(control: Any, reader: Any, config: dict) -> dict:
    """All columns of the table at once: Glue shows a caller only the columns it may see."""
    seen_by_control, seen_by_reader = table_columns(control, config), table_columns(reader, config)
    missing = sorted(set(seen_by_control) - set(seen_by_reader))
    passed = missing == [config["hidden_column"]] and set(seen_by_reader) <= set(seen_by_control)
    return _fact("the catalog hides exactly one column from the reader", passed, {"control": len(seen_by_control), "reader": len(seen_by_reader), "hidden": missing})


def around_athena(control: Any, reader: Any, bucket: str, config: dict) -> dict:
    """The reader goes to S3 directly. If its IAM policy allowed that, the filter would be decoration."""
    prefix = f"tables/{config['database']}/{config['table']}/"
    listed = control.list_objects_v2(Bucket=bucket, Prefix=prefix, MaxKeys=1).get("Contents", [])
    if not listed:
        raise GovernanceError(f"the control sees no object under {prefix}: the attempt would prove nothing")
    outcomes = {}
    for name, call in (
        ("list", lambda: reader.list_objects_v2(Bucket=bucket, Prefix=prefix, MaxKeys=1)),
        ("get", lambda: reader.get_object(Bucket=bucket, Key=listed[0]["Key"])),
    ):
        try:
            call()
            outcomes[name] = OK
        except Exception as exc:  # noqa: BLE001 - see run_query
            outcomes[name] = _client_error(exc)[0]
    return _fact("the reader cannot read the files of the table in S3", set(outcomes.values()) == {"AccessDenied"}, outcomes)


# --- the state of Lake Formation --------------------------------------------------------------------------------


def _strip(value: object) -> object:
    if isinstance(value, dict):
        return {key: _strip(item) for key, item in value.items() if key not in VOLATILE and item not in (None, [], "")}
    return [_strip(item) for item in value] if isinstance(value, list) else value


def _entries(items: list[dict]) -> list[str]:
    """One line of canonical JSON per entry, so that two states can be compared as sets."""
    return sorted(json.dumps(_strip(item), sort_keys=True, default=str) for item in items)


def _all(call: Callable[..., dict], key: str, **arguments: object) -> list:
    items, token = [], None
    while True:
        page = call(**arguments, **({"NextToken": token} if token else {}))
        items += page.get(key, [])
        token = page.get("NextToken")
        if not token:
            return items


def snapshot(lakeformation: Any, glue: Any, athena: Any, config: dict) -> dict[str, list[str]]:
    """Everything that decides who may read what: the settings, the locations, the grants (those of
    IAMAllowedPrincipals included), the opt-ins, the filters of the table, the workgroups, and which tables of the
    project Glue calls registered."""
    settings = lakeformation.get_data_lake_settings()["DataLakeSettings"]
    registered = []
    for database in config["project_databases"]:
        for table in _all(glue.get_tables, "TableList", DatabaseName=database):
            # Only GetTable gives the right value; GetTables always says false (known issue of Lake Formation).
            if glue.get_table(DatabaseName=database, Name=table["Name"])["Table"].get("IsRegisteredWithLakeFormation"):
                registered.append({"table": f"{database}.{table['Name']}"})
    target = {"DatabaseName": config["database"], "Name": config["table"]}
    return {
        # An empty list of defaults means "Lake Formation only", so it must stay visible as such.
        "settings": sorted(f"{key} = {json.dumps(value, sort_keys=True, default=str)}" for key, value in settings.items()),
        "locations": _entries(_all(lakeformation.list_resources, "ResourceInfoList")),
        "permissions": _entries(_all(lakeformation.list_permissions, "PrincipalResourcePermissions")),
        "opt_ins": _entries(_all(lakeformation.list_lake_formation_opt_ins, "LakeFormationOptInsInfoList")),
        "filters": _entries(_all(lakeformation.list_data_cells_filter, "DataCellsFilters", Table=target)),
        "workgroups": sorted(item["Name"] for item in _all(athena.list_work_groups, "WorkGroups")),
        "registered_tables": _entries(registered),
    }


def own_entries(config: dict, account: str) -> dict[str, list[str]]:
    """What the stack adds, in the form of snapshot()."""
    roles = f"arn:aws:iam::{account}:role/rl/data"
    location = f"arn:aws:s3:::rl-data-lake-{account}-{REGION}/tables/{config['database']}/{config['table']}"
    reader = {"DataLakePrincipalIdentifier": f"{roles}/{config['reader_role']}"}
    names = {"DatabaseName": config["database"], "TableName": config["table"], "Name": config["filter"]}
    return {
        "settings": [],
        "locations": _entries([{"ResourceArn": location, "RoleArn": f"{roles}/{config['location_role']}", "HybridAccessEnabled": True}]),
        "permissions": _entries([
            {"Principal": reader, "Resource": {"DataCellsFilter": names}, "Permissions": ["SELECT"]},
            {
                "Principal": {"DataLakePrincipalIdentifier": f"{roles}/{config['table_builder_role']}"},
                "Resource": {"DataLocation": {"ResourceArn": location}},
                "Permissions": ["DATA_LOCATION_ACCESS"],
            },
        ]),
        "opt_ins": _entries([{"Principal": reader, "Resource": {"Table": {"DatabaseName": config["database"], "Name": config["table"]}}}]),
        "filters": _entries([{
            **names,
            "RowFilter": {"AllRowsWildcard": {}},
            "ColumnWildcard": {"ExcludedColumnNames": [config["hidden_column"]]},
        }]),
        "workgroups": [config["workgroup"]],
        # Whether Glue shows the mark to a caller that is not opted in is not documented: allowed, not required.
        "registered_tables": [],
    }


def compare(before: dict, now: dict, own: dict, phase: str, config: dict) -> list[dict]:
    """One fact per part of the state: nothing removed, and nothing added but what the stack adds."""
    tolerated = _entries([{"table": f"{config['database']}.{config['table']}"}]) if phase == "during" else []
    facts = []
    for part in own:
        expected = set(own[part]) if phase == "during" else set()
        removed, added = set(before[part]) - set(now[part]), set(now[part]) - set(before[part])
        if part == "registered_tables":
            added -= set(tolerated)
        what = "changed only by this stack" if phase == "during" else "as before the stack"
        facts.append(_fact(f"{part}: {what}", not removed and added == expected, {
            "before": len(before[part]), "now": len(now[part]),
            "removed": sorted(removed), "unexpected": sorted(added - expected), "missing": sorted(expected - added),
        }))
    return facts


def check_clean(state: dict, own: dict) -> None:
    """A "before" taken while the stack is up would call its leftovers normal."""
    present = [part for part in own if set(own[part]) & set(state[part])]
    if present or state["registered_tables"]:
        raise GovernanceError(f"the stack, or something like it, is already there ({', '.join(present) or 'registered tables'}): this is not a state 'before'")


# --- the report -------------------------------------------------------------------------------------------------


def _cut(value: object) -> object:
    """Long strings shortened. Only for masked text: half an account ID escapes the mask."""
    if isinstance(value, str):
        return value[:DETAIL_MAX]
    if isinstance(value, dict):
        return {key: _cut(item) for key, item in value.items()}
    return [_cut(item) for item in value] if isinstance(value, list) else value


def report(phase: str, rows: list[dict], facts: list[dict]) -> dict:
    return _cut(mask_tree({
        "check": "lake formation governance matrix",
        "phase": phase,
        # Both are in the file name, so a second run on a day does not replace the evidence of the first.
        "date": dt.datetime.now(dt.timezone.utc).date().isoformat(),
        "time_utc": dt.datetime.now(dt.timezone.utc).strftime("%H%M%S"),
        "rows": rows,
        "facts": facts,
        "summary": {
            "rows_as_expected": f"{sum(row['passed'] for row in rows)} of {len(rows)}",
            "facts_true": f"{sum(fact['passed'] for fact in facts)} of {len(facts)}",
        },
    }))


def passed(document: dict) -> bool:
    return bool(document["rows"]) and all(item["passed"] for item in document["rows"] + document["facts"])


def markdown(document: dict) -> str:
    lines = ["| Role | Subject | Expected | Got | As expected |", "|---|---|---|---|---|"]
    lines += [f"| {r['role']} | `{r['subject']}` | {r['expected']} | {r['outcome']} | {'yes' if r['passed'] else '**no**'} |" for r in document["rows"]]
    lines += ["", "| Check | True |", "|---|---|"]
    lines += [f"| {f['check']} | {'yes' if f['passed'] else '**no**'} |" for f in document["facts"]]
    return "\n".join(lines)


def run(phase: str, config: dict, account: str, control: dict, reader: dict | None, control_workgroup: str, before_path: Path = BEFORE, **timing: Any) -> dict:
    """One phase. `control` and `reader` are the clients athena, glue, s3 (and lakeformation for the control)."""
    if control_workgroup == config["workgroup"]:
        raise GovernanceError("the control needs another workgroup: the reader can read every result in its own")
    own = own_entries(config, account)
    if phase == "before":
        if before_path.exists():
            raise GovernanceError(f"{before_path.name} exists already. Delete it by hand if the last exercise is finished.")
    elif not before_path.exists():
        raise GovernanceError("there is no state from 'before' to compare with")

    state = snapshot(control["lakeformation"], control["glue"], control["athena"], config)
    if phase == "before":
        check_clean(state, own)
        facts = []
    else:
        facts = compare(json.loads(before_path.read_text(encoding="utf-8")), state, own, phase, config)

    rows = query_rows(config, phase)
    for row in rows:
        clients, workgroup = (control, control_workgroup) if row["role"] == "control" else (reader, config["workgroup"])
        row["outcome"], row["detail"] = run_query(clients["athena"], row["sql"], workgroup, **timing)
    if phase == "during":
        facts.append(every_column(control["glue"], reader["glue"], config))
        facts.append(around_athena(control["s3"], reader["s3"], f"rl-data-lake-{account}-{REGION}", config))

    document = report(phase, judge(rows), facts)
    if phase == "before" and passed(document):  # a broken start is no reference
        before_path.parent.mkdir(parents=True, exist_ok=True)
        before_path.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8", newline="\n")
    return document


def save(document: dict, results: Path = RESULTS) -> Path:
    results.mkdir(parents=True, exist_ok=True)
    path = results / f"{document['date']}T{document['time_utc']}-{document['phase']}.json"
    path.write_text(json.dumps(document, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("phase", choices=("rows", *PHASES))
    parser.add_argument("--control-profile", help="reads rl_core through IAM and may list the state of Lake Formation")
    parser.add_argument("--control-workgroup", help="a workgroup the reader may not use")
    parser.add_argument("--reader-profile", default="rl-data-core-reader", help="the role that is opted in (default: %(default)s)")
    parser.add_argument("--save", action="store_true", help="write the masked report to results/data-agent/governance/")
    args = parser.parse_args(argv)
    config = load_config()
    if args.phase == "rows":
        for row in query_rows(config, "during"):
            print(f"{row['role']:8} {row['expected']:8} {row['sql']}")
        return 0
    if not args.control_profile or not args.control_workgroup:
        parser.error("--control-profile and --control-workgroup are required")

    import boto3

    def clients(profile: str, names: tuple[str, ...]) -> dict:
        session = boto3.Session(profile_name=profile, region_name=REGION)
        return {name: session.client(name) for name in names}

    try:
        control = clients(args.control_profile, ("athena", "glue", "s3", "sts", "lakeformation"))
        reader = clients(args.reader_profile, ("athena", "glue", "s3", "sts")) if args.phase == "during" else None
        account = control["sts"].get_caller_identity()["Account"]
        if reader and f":assumed-role/{config['reader_role']}/" not in reader["sts"].get_caller_identity()["Arn"]:
            raise GovernanceError(f"the profile {args.reader_profile} is not the role {config['reader_role']}")
        document = run(args.phase, config, account, control, reader, args.control_workgroup)
    except GovernanceError as exc:
        print(f"governance_matrix: {mask(str(exc))}", file=sys.stderr)
        return 2
    print(markdown(document))
    print(json.dumps(document["summary"]))
    for item in document["rows"] + document["facts"]:
        if not item["passed"]:
            print(json.dumps(item, ensure_ascii=False), file=sys.stderr)
    if args.save:
        print(f"saved {save(document).name}")
    return 0 if passed(document) else 1


if __name__ == "__main__":
    raise SystemExit(main())
