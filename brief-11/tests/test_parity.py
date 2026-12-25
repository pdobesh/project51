"""tools/parity.py without AWS and without dbt: the canonical form, the comparison, and what is made and removed."""

from __future__ import annotations

import json
import re
import sys
import types
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from tools import parity
from tools.parity import Lake, ParityError, Scratch, Table, canonical, compare, from_athena, markdown
from tools.probe_safety import Masker

ACCOUNT = "111122223333"
SCRATCH = Scratch(7, ACCOUNT)


@pytest.mark.parametrize("duck, text, kind", [
    (174.0, "174.0", "double"), (0.000463905, "4.63905E-4", "double"), (0.1 + 0.2, "0.3", "double"), (-0.0, "0.0", "double"),
    (1e15, "1.0E15", "double"), (12, "12", "bigint"), (12, "12.0", "double"), (120, "120", "integer"),
    (Decimal("0.000463905000000000"), "0.000463905000000000", "decimal(38,18)"), (Decimal("0E-18"), "0.000000000000000000", "decimal"),
    (Decimal("100"), "100", "decimal(38,0)"), (True, "true", "boolean"), (False, "false", "boolean"),
    (datetime(2026, 12, 16, 20, 22, 27, 453000), "2026-12-16 20:22:27.453000", "timestamp"),
    (datetime(2026, 12, 16, 20, 22, 27), "2026-12-16 20:22:27.000", "timestamp(3)"),
    (date(2026, 12, 16), "2026-12-16", "date"), ("", "", "varchar"), ("tool_use", "tool_use", "varchar(8)"), (None, None, "double"),
])
def test_the_same_value_has_one_form_on_both_engines(duck, text, kind):
    assert canonical(duck) == canonical(from_athena(text, kind))


@pytest.mark.parametrize("a, b", [
    (None, ""), ("1", 1), (True, 1), (True, "true"), (0.1, 0.1000001), (Decimal("0.000000000000000001"), Decimal(0)), (100, 10),
    (datetime(2026, 1, 1), datetime(2026, 1, 1, 0, 0, 0, 1)), (date(2026, 1, 1), datetime(2026, 1, 1)), ("a ", "a"),
])
def test_different_values_have_different_forms(a, b):
    assert canonical(a) != canonical(b)


def test_what_has_no_form_stops():
    with pytest.raises(ParityError):
        canonical(datetime(2026, 1, 1, tzinfo=timezone.utc))
    with pytest.raises(ParityError):
        canonical([1])
    with pytest.raises(ParityError):
        from_athena("[1]", "array(bigint)")


def test_the_order_of_rows_and_columns_does_not_matter_but_copies_do():
    a = Table(["x", "y"], [(1, "a"), (2, None)])
    assert a.sha256() == Table(["y", "x"], [(None, 2), ("a", 1)]).sha256()
    assert a.sha256() != Table(["x", "y"], [(1, "a"), (2, None), (2, None)]).sha256()
    assert Table(["x"], []).sha256() != Table(["z"], []).sha256()


def test_the_table_says_what_differs_without_a_value():
    a = {"same": Table(["x"], [(1,)]), "values": Table(["x", "secret"], [(1, "left")]), "count": Table(["x"], [(1,)]),
         "columns": Table(["x"], []), "gone": Table(["x"], []), "pairs": Table(["x", "y"], [(1, 1), (2, 2)])}
    b = {"same": Table(["x"], [(1.0,)]), "values": Table(["x", "secret"], [(1, "right")]), "count": Table(["x"], [(1,), (1,)]),
         "columns": Table(["z"], []), "extra": Table(["x"], []), "pairs": Table(["x", "y"], [(1, 2), (2, 1)])}
    results = {result.name: result for result in compare(a, b)}
    assert [name for name, result in results.items() if result.equal] == ["same"]
    assert results["values"].reason() == "values of secret"
    assert results["count"].reason() == "row counts"
    assert results["columns"].reason() == "columns on one side only: x, z"
    assert results["gone"].reason() == "missing on Athena" and results["extra"].reason() == "missing on DuckDB"
    assert results["pairs"].reason() == "the same values in other rows"
    text = markdown(list(results.values()))
    assert "1 of 7 tables are equal" in text and "left" not in text and "right" not in text
    assert "| `count` | 1 | 2 |" in text


class Pages:
    def __init__(self, pages):
        self.pages = pages

    def paginate(self, **kwargs):
        return self.pages(**kwargs)


class FakeAws:
    """s3, glue and athena in one object. `log` has the calls that remove something."""

    def __init__(self):
        self.objects, self.databases, self.log, self.answers = {}, {"rl_core": {"fct_x": {}}}, [], {}
        self.state = "SUCCEEDED"

    def clients(self):
        return {"s3": self, "glue": self, "athena": self}

    def get_paginator(self, name):
        return Pages({
            "list_objects_v2": lambda Bucket, Prefix: [{"Contents": [{"Key": k} for b, k in self.objects if b == Bucket and k.startswith(Prefix)]}],
            "get_databases": lambda: [{"DatabaseList": [{"Name": name} for name in self.databases]}],
            "get_tables": lambda DatabaseName: [{"TableList": [{"Name": name} for name in self.databases[DatabaseName]]}],
            "get_query_results": lambda QueryExecutionId: self.answers[QueryExecutionId],
        }[name])

    def create_database(self, DatabaseInput):
        self.databases[DatabaseInput["Name"]] = {}

    def create_table(self, DatabaseName, TableInput):
        self.databases[DatabaseName][TableInput["Name"]] = TableInput

    def delete_table(self, DatabaseName, Name):
        self.log.append(("delete_table", DatabaseName))
        del self.databases[DatabaseName][Name]

    def delete_database(self, Name):
        assert not self.databases[Name]
        self.log.append(("delete_database", Name))
        del self.databases[Name]

    def put_object(self, Bucket, Key, Body):
        self.objects[Bucket, Key] = Body

    def delete_objects(self, Bucket, Delete):
        for item in Delete["Objects"]:
            self.log.append(("delete_object", item["Key"]))
            del self.objects[Bucket, item["Key"]]
        return {}

    def start_query_execution(self, QueryString, WorkGroup):
        assert WorkGroup == "rl-data-ci"
        return {"QueryExecutionId": QueryString}

    def get_query_execution(self, QueryExecutionId):
        return {"QueryExecution": {"Status": {"State": self.state, "StateChangeReason": "no"}}}


def answer(columns: list[tuple[str, str]], rows: list[list[str | None]]) -> list[dict]:
    """Two pages; only the first one has the header row."""
    info = {"ResultSetMetadata": {"ColumnInfo": [{"Name": name, "Type": kind} for name, kind in columns]}}
    data = [{"Data": [{} if cell is None else {"VarCharValue": cell} for cell in row]} for row in [[name for name, _ in columns], *rows]]
    return [{"ResultSet": {**info, "Rows": data[:2]}}, {"ResultSet": {**info, "Rows": data[2:]}}]


DUCK = {"fct_a": Table(["n", "s"], [(1, "x"), (2, None)])}


def run(aws: FakeAws, build=None):
    def fake_build(target, scratch, profile, masker):
        if target == "athena":
            aws.databases[scratch.database]["fct_a"] = {}
            aws.objects[scratch.lake, scratch.prefix + "rl_pr_7_parity/fct_a/data"] = b""

    lake = Lake(SCRATCH, aws.clients(), sleep=lambda _: None)
    return parity.parity(lake, "some-profile", Masker(ACCOUNT), build=build or fake_build, read=lambda path: DUCK)


@pytest.fixture(autouse=True)
def scratch_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(parity, "WORK", tmp_path / "parity")


def test_a_run_compares_and_removes_everything_it_made():
    aws = FakeAws()
    aws.objects[SCRATCH.lake, "tables/rl_core/fct_x/data"] = aws.objects[SCRATCH.lake, "pr/71/parity/other"] = b"keep"
    aws.answers['select * from "rl_pr_7_parity"."fct_a"'] = answer([("n", "bigint"), ("s", "varchar")], [["2", None], ["1", "x"]])
    results = run(aws)
    assert [(result.name, result.equal) for result in results] == [("fct_a", True)]
    assert set(aws.databases) == {"rl_core"} and sorted(key for _, key in aws.objects) == ["pr/71/parity/other", "tables/rl_core/fct_x/data"]
    assert aws.log and all(target.startswith(("rl_pr_7_parity", "pr/7/parity/")) for _, target in aws.log)


@pytest.mark.parametrize("where", ["build", "query"])
def test_an_error_still_cleans_up(where):
    aws = FakeAws()

    def broken(target, scratch, profile, masker):
        if target == "athena":
            raise ParityError("dbt build on athena failed")

    if where == "query":
        aws.state = "FAILED"
    with pytest.raises(ParityError):
        run(aws, broken if where == "build" else None)
    assert set(aws.databases) == {"rl_core"} and not aws.objects


@pytest.mark.parametrize("left", ["database", "object"])
def test_the_rest_of_another_run_is_never_touched(left):
    aws = FakeAws()
    if left == "database":
        aws.databases[SCRATCH.database] = {"theirs": {}}
    else:
        aws.objects[SCRATCH.lake, SCRATCH.prefix + "raw/theirs"] = b""
    with pytest.raises(ParityError, match="--clean"):
        run(aws)
    assert not aws.log and (SCRATCH.database in aws.databases) == (left == "database")


def test_the_scratch_tables_read_the_fixtures():
    tables = parity.table_inputs(SCRATCH)
    assert set(tables[0]["Parameters"]["projection.source.values"].split(",")) == {path.name[7:] for path in parity.RAW.glob("source=*")}
    keys = list(parity.uploads())
    for table in tables:
        folder = table["StorageDescriptor"]["Location"].split(SCRATCH.prefix)[1]
        assert folder.endswith("/") and any(key.startswith(folder) for key in keys)
    # every column a fixture has is declared, or the SerDe would drop it without a word
    for name, columns in parity.OPS_COLUMNS.items():
        for line in (parity.OPS / f"{name}.ndjson").read_text(encoding="utf-8").splitlines():
            assert set(json.loads(line)) <= set(columns)


def test_the_raw_table_has_the_columns_of_the_lake_stack():
    text = (parity.ROOT / "infra" / "11-lake" / "glue.tf").read_text(encoding="utf-8")
    block = text[text.index('"aws_glue_catalog_table" "events"'):]
    assert dict(re.findall(r'\["(\w+)", "(\w+)"\]', block)) == parity.EVENT_COLUMNS


def test_dbt_gets_the_scratch_database_and_the_profile_and_its_output_is_masked(capsys):
    seen = {}

    def fake_run(command, **kwargs):
        seen.update(command=command, env=kwargs["env"])
        return types.SimpleNamespace(returncode=0, stdout=f"s3://{SCRATCH.lake}/x {ACCOUNT}", stderr="")

    parity.build("athena", SCRATCH, "some-profile", Masker(ACCOUNT), run=fake_run)
    variables = json.loads(seen["command"][seen["command"].index("--vars") + 1])
    assert variables == {"stg_events_external": False, **dict.fromkeys(("scratch_schema", "raw_schema", "ops_schema"), "rl_pr_7_parity")}
    assert seen["env"]["AWS_PROFILE"] == "some-profile" and seen["env"]["RL_LAKE_BUCKET"] == SCRATCH.lake
    assert ACCOUNT not in capsys.readouterr().out


@pytest.mark.parametrize("argv", [
    ["--number", "0"], ["--profile", "p"], ["--number", "0", "--prof", "p"], ["--number", "-1", "--profile", "p"],
    ["--number", "0", "--profile", "p", "--pipeline"], ["--number", "0", "--pipeline"],
])
def test_the_command_line_refuses(argv, monkeypatch, capsys):
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    with pytest.raises(SystemExit) as stopped:
        parity.parse(argv)
    assert stopped.value.code == 2


@pytest.mark.parametrize("arn, reply, expected", [
    ("arn:aws:iam::111122223333:user/claude-ro", "yes", "must not run this"),
    ("arn:aws:sts::111122223333:assumed-role/claude-ro/session", "yes", "must not run this"),
    ("arn:aws:iam::111122223333:user/owner", "y", "Nothing done"),
])
def test_claude_is_refused_and_only_yes_starts(monkeypatch, capsys, arn, reply, expected):
    class Session:
        def __init__(self, profile_name, region_name):
            assert (profile_name, region_name) == ("p", "eu-north-1")

        def client(self, name):
            assert name == "sts", f"{name} is used before the question was answered"
            return types.SimpleNamespace(get_caller_identity=lambda: {"Account": ACCOUNT, "Arn": arn})

    monkeypatch.setitem(sys.modules, "boto3", types.SimpleNamespace(Session=Session))
    monkeypatch.setattr("builtins.input", lambda _: reply)
    assert parity.main(["--number", "7", "--profile", "p"]) == 2
    out = capsys.readouterr()
    assert expected in out.out + out.err and ACCOUNT not in out.out + out.err
