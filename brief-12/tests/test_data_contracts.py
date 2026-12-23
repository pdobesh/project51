"""The data contracts in contracts/odcs/ against the migration, STG_COLUMNS and what the pipeline really writes.

datacontract-cli is not needed here and not installed in this environment; ci/contracts.sh runs it. Its place is
taken by a fake where contracts/check.py is tested, so nothing here shows that the tool accepts the files.
"""

from __future__ import annotations

import copy
import json
import re
import subprocess
from pathlib import Path

import pytest
import yaml

from contracts import check as module
from contracts.check import FOLDER, SUFFIX, CheckError, check, main
from contracts.compare import allowed, breaking_changes, major, value_lists
from lambdas.diagnose.handler import handler as diagnose_handler
from ops import render_sql
from ops.diagnose_rules import LABELS
from ops.duckdb_harness import DDL
from ops.render_check import CHECK_NAMES, PATTERNS
from ops.render_sql import DEPLOYED_TABLES, STAGES, STATUSES, STG_COLUMNS
from test_pipeline_sql import BATCH, PAYLOADS, Lake, make_batch, migration_text

ROOT = Path(__file__).resolve().parents[1]
CONTRACTS = {path.name.removesuffix(SUFFIX): yaml.safe_load(path.read_text(encoding="utf-8"))
             for path in sorted((ROOT / FOLDER).iterdir())}
TABLES = {name.split(".")[1]: name for key, name in DEPLOYED_TABLES.items() if key != "events_table"}
LOGICAL = {"string": "string", "int": "integer", "bigint": "integer", "double": "number", "boolean": "boolean",
           "timestamp": "timestamp"}
CHECK_CASES = ("good", "null_explosion", "schema_rename", "schema_retype", "late_data", "timeliness_block")

every_table = pytest.mark.parametrize("table", sorted(TABLES))


def columns(table: str) -> dict[str, dict]:
    return {column["name"]: column for column in CONTRACTS[table]["schema"][0]["properties"]}


def values(table: str, column: str) -> list[str]:
    [(listed, _)] = value_lists(columns(table)[column]).values()
    return listed


def required(table: str) -> set[str]:
    return {name for name, column in columns(table).items() if column.get("required")}


def ddl_columns(text: str, table: str) -> list[tuple[str, str]]:
    [body] = re.findall(rf"CREATE TABLE (?:IF NOT EXISTS )?{re.escape(table)} \((.*?)\n\)", text, re.S)
    return [tuple(part.split()) for part in body.replace("\n", " ").split(",")]


# --- the form of the files --------------------------------------------------------------------

def test_one_contract_per_published_table():
    # iterdir() above also finds a file with another ending, which the check would not lint.
    assert set(CONTRACTS) == set(TABLES)


@every_table
def test_head_of_the_contract(table):
    contract = CONTRACTS[table]
    assert (contract["apiVersion"], contract["kind"], contract["status"]) == ("v3.1.0", "DataContract", "draft")
    assert contract["id"] == TABLES[table] and major(contract) == 1
    assert contract["team"]["name"] == "aws-reliability-lab" and "members" not in contract["team"]
    assert contract["description"]["purpose"] and contract["description"]["limitations"]
    [schema] = contract["schema"]
    assert (schema["name"], schema["physicalName"]) == (table, table)
    assert schema["physicalType"] == ("view" if table == "v_batch_status" else "table")
    assert schema["dataGranularityDescription"].startswith("One row per ")


@every_table
def test_no_service_level_is_promised(table):
    assert "slaProperties" not in CONTRACTS[table]
    assert "No service level is promised." in CONTRACTS[table]["description"]["limitations"]


@every_table
def test_every_column_says_what_it_means_and_when_it_is_null(table):
    for name, column in columns(table).items():
        text = column["description"]
        assert text.endswith("."), name
        assert column.get("required", False) is not bool(re.search(r"\bNull\b", text)), f"{name}: required, or say when it is null"


@every_table
def test_value_lists_have_the_form_the_tool_compares(table):
    for name, column in columns(table).items():
        for rule in column.get("quality", []):
            assert rule["name"] == f"{name}_is_known"
            assert (rule["type"], rule["metric"], rule["mustBe"]) == ("library", "invalidValues", 0)
            assert set(rule["arguments"]) == {"validValues"} and rule["severity"] in ("error", "warning")
            is_open = rule["severity"] == "warning"
            assert ("Another value can appear" in rule["description"]) is is_open, name
            assert ("a value that is not in the list below" in " ".join(column["description"].split())) is is_open, name


def test_files_hold_no_account_address_or_link():
    for path in (ROOT / FOLDER).iterdir():
        data = path.read_bytes()
        assert b"\r" not in data, path.name
        assert not re.search(rb"[0-9]{12}|@|https?://|\barn:", data), path.name


# --- columns and types ------------------------------------------------------------------------

def described(table: str) -> list[tuple[str, str]]:
    for name, column in columns(table).items():
        assert column["logicalType"] == LOGICAL[column["physicalType"]], name
    return [(name, column["physicalType"]) for name, column in columns(table).items()]


@pytest.mark.parametrize("table", ["ops_batches", "ops_dq_results", "ops_quarantine"])
def test_columns_order_and_types_are_the_ones_of_the_migration(table):
    assert described(table) == ddl_columns(migration_text(), TABLES[table])


def test_the_view_has_the_columns_of_the_log_and_rn():
    view, log = copy.deepcopy(columns("v_batch_status")), columns("ops_batches")
    assert view.pop("rn")["physicalType"] == "bigint"
    assert (view["batch_id"].pop("primaryKey"), view["batch_id"].pop("primaryKeyPosition")) == (True, 1)
    assert view == log and list(view) == list(log)
    real = [(row[0], row[1]) for row in Lake().con.execute("DESCRIBE rl_ops.v_batch_status").fetchall()]
    assert real == [(name, {"string": "VARCHAR"}.get(type_, type_.upper())) for name, type_ in described("v_batch_status")]


def test_columns_of_the_published_events():
    assert list(columns("stg_events")) == [name for name, _ in STG_COLUMNS]
    names = {"VARCHAR": "string", "INTEGER": "int", "TIMESTAMP": "timestamp", "BOOLEAN": "boolean"}
    assert dict(described("stg_events")) == {name: names[type_] for name, type_ in ddl_columns(DDL, "stg_events")}


@every_table
def test_patterns_are_the_ones_the_renderer_and_the_envelope_enforce(table):
    envelope = json.loads((ROOT / "fixtures/validator/contracts/envelope-v1.schema.json").read_text(encoding="utf-8"))
    sha = f"^{render_sql._PATTERNS['sha256'].pattern}$"
    expected = {"batch_id": PATTERNS["batch_id"].pattern, "source": PATTERNS["source"].pattern, "dt": PATTERNS["dt"].pattern,
                "object_sha256": sha, "event_id": sha, "content_sha256": sha,
                "source_commit": envelope["properties"]["source_commit"]["pattern"]}
    for name, column in columns(table).items():
        assert column.get("logicalTypeOptions", {}).get("pattern") == expected.get(name), name
    for name in ("event_id", "content_sha256", "batch_id", "source"):
        assert envelope["properties"][name]["pattern"] == expected[name]


# --- what the pipeline writes -----------------------------------------------------------------

BARE = {**BATCH, "version_id": None, "bytes": None, "row_count": None, "occurred_min": None, "occurred_max": None}


@pytest.fixture(scope="module")
def written() -> dict[str, list[dict]]:
    """Rows of every table, from every statement that writes one, with full and with empty optional values."""
    lake = Lake()
    for case in CHECK_CASES:
        batch = make_batch(case)
        lake.load(case, batch)
        for check_name in CHECK_NAMES:
            lake.run("check", check=check_name, batch=batch)
    for check_name in CHECK_NAMES:  # a batch of which the engine sees no row
        lake.run("check", check=check_name, batch=make_batch("good", batch_id="ab" * 8))
    lake.run("freshness_result", **PAYLOADS["freshness_result"])

    lake.run("merge", batch=BATCH)
    for name in [name for name in PAYLOADS if name.startswith("status:")]:
        lake.run("status", **PAYLOADS[name])
    lake.run("status", status="received", batch={**BARE, "batch_id": "cd" * 8,
                                                  "s3_key": BATCH["s3_key"].replace(BATCH["batch_id"], "cd" * 8)})
    lake.run("unpublished_row", **PAYLOADS["unpublished_row"])
    lake.run("quarantine_row", **PAYLOADS["quarantine_row"])
    lake.run("quarantine_row", batch={**BATCH, "version_id": None}, stage="audit", summary={}, validation={})
    return {table: lake.rows(name) for table, name in TABLES.items()}


@every_table
def test_required_is_what_the_statements_always_fill(written, table):
    """Both directions: a column that can be NULL is not required, and one that never is NULL is."""
    rows = written[table]
    assert rows
    never_null = {name for name in columns(table) if all(row[name] is not None for row in rows)}
    if table == "v_batch_status":  # few rows; the log behind it decides
        assert required(table) == required("ops_batches") | {"rn"} and required(table) <= never_null
    elif table == "ops_dq_results":  # no fixture has a field without a single number
        assert required(table) == never_null - {"metric_value"}
    else:
        assert required(table) == never_null


def test_required_events_columns_are_the_ones_of_the_envelope():
    envelope = json.loads((ROOT / "fixtures/validator/contracts/envelope-v1.schema.json").read_text(encoding="utf-8"))
    assert required("stg_events") == {*envelope["required"], "dt"}


def test_status_and_stage_are_the_ones_of_the_renderer(written):
    literal = re.findall(r"'(\w+)' AS status", (render_sql.SQL_DIR / "unpublished_row.sql").read_text(encoding="utf-8"))
    for table in ("ops_batches", "v_batch_status"):
        assert values(table, "status") == [*STATUSES, *literal]
        assert values(table, "stage") == list(STAGES)
    assert values("ops_quarantine", "stage") == list(STAGES)
    assert {row["status"] for row in written["ops_batches"]} == set(values("ops_batches", "status"))
    assert {row["stage"] for row in written["ops_quarantine"]} == set(STAGES)


def test_labels_are_the_ones_a_quarantined_batch_can_get():
    """Every recorded case of the diagnoser, sent through the Lambda as the ingest machine does it."""
    found = set()
    for path in sorted((ROOT / "fixtures" / "dq").glob("*.json")):
        evidence = json.loads(path.read_text(encoding="utf-8"))["input"]
        event = {"batch": evidence.get("batch") or {}, "stage": "audit", "validation": evidence.get("validation") or {},
                 "summary": {"failed_checks": json.dumps(evidence.get("checks") or [])}}
        found.add(diagnose_handler(event)["label"])
    for table in ("ops_batches", "v_batch_status"):
        assert set(values(table, "label")) == found
    # Without a freshness finding, and with the status the Lambda sets, the other two cannot come out.
    assert set(LABELS) - found == {"upstream_outage", "nothing_wrong"}


def test_check_names_severities_and_metrics_are_the_ones_the_checks_write(written):
    rows = written["ops_dq_results"]
    assert values("ops_dq_results", "check_name") == [*CHECK_NAMES, "freshness"]
    assert {row["check_name"] for row in rows} == set(values("ops_dq_results", "check_name"))
    assert {row["severity"] for row in rows} == set(values("ops_dq_results", "severity"))
    # robust_z needs a history of published batches, which this fixture does not build.
    metrics = set(values("ops_dq_results", "metric_name"))
    assert {row["metric_name"] for row in rows} == metrics - {"robust_z"}
    assert "'robust_z'" in (ROOT / "checks" / "distribution.sql").read_text(encoding="utf-8")


def test_the_severities_in_the_sql_are_all_in_the_contract():
    text = "".join(path.read_text(encoding="utf-8") for path in sorted((ROOT / "checks").glob("*.sql")))
    literals = set(re.findall(r"(?:THEN|ELSE) '(\w+)'", text)) | set(re.findall(r"'(\w+)' AS severity", text))
    known = set(values("ops_dq_results", "severity")) | set(values("ops_dq_results", "metric_name"))
    assert set(values("ops_dq_results", "severity")) <= literals <= known


def test_the_grain_of_the_check_results(written):
    key = ("batch_id", "check_name", "event_type", "column_name", "metric_name")
    found = [tuple(row[name] for name in key) for row in written["ops_dq_results"]]
    assert len(found) == len(set(found))
    assert len({row[:-1] for row in found}) < len(found), "without the metric it is not a key"


def test_the_view_has_one_row_per_batch(written):
    rows = written["v_batch_status"]
    batches = {row["batch_id"] for row in written["ops_batches"]}
    assert sorted(row["batch_id"] for row in rows) == sorted(batches) and {row["rn"] for row in rows} == {1}


def test_an_event_that_moved_is_inserted_twice_as_the_contract_says():
    lake, first = Lake(), make_batch()
    lake.load("good", first)
    lake.run("merge", batch=first)
    second = make_batch(batch_id="c000000000000001", occurred_min="2026-12-20T00:00:00Z", occurred_max="2026-12-20T01:00:00Z")
    lake.con.execute("INSERT INTO main.events SELECT * REPLACE ('2026-12-20T00:30:00.000Z' AS occurred_at, "
                     f"replace(\"$path\", '{first['batch_id']}', '{second['batch_id']}') AS \"$path\") FROM main.events LIMIT 1")
    lake.run("merge", batch=second)
    ids = [row["event_id"] for row in lake.rows("rl_stg.stg_events")]
    assert len(ids) == len(set(ids)) + 1
    assert "can be inserted twice" in CONTRACTS["stg_events"]["description"]["limitations"]


# --- breaking changes -------------------------------------------------------------------------

def changed(edit, version: str = "1.1.0") -> tuple[dict, dict]:
    """The contract of ops_batches and an edited copy. ``edit`` gets the list of columns and the columns by name."""
    old = CONTRACTS["ops_batches"]
    new = copy.deepcopy(old)
    new["version"] = version
    listed = new["schema"][0]["properties"]
    edit(listed, {column["name"]: column for column in listed})
    return old, new


def rule(by: dict, name: str) -> dict:
    return by[name]["quality"][0]


BREAKING = {
    "column removed": (lambda listed, by: listed.remove(by["reason"]), "reason removed"),
    "column renamed": (lambda listed, by: by["reason"].update(name="cause"), "reason removed"),
    "type changed": (lambda listed, by: by["bytes"].update(physicalType="string", logicalType="string"), "physicalType changed"),
    "can be null now": (lambda listed, by: by["landed_at"].pop("required"), "can be null now"),
    "key changed": (lambda listed, by: by["batch_id"].update(primaryKey=True), "key changed"),
    "pattern changed": (lambda listed, by: by["batch_id"]["logicalTypeOptions"].update(pattern="^.*$"), "pattern changed"),
    "value removed": (lambda listed, by: rule(by, "status")["arguments"]["validValues"].remove("error"), "value error removed"),
    "value added": (lambda listed, by: rule(by, "status")["arguments"]["validValues"].append("paused"), "value paused added"),
    "list removed": (lambda listed, by: by["stage"].pop("quality"), "stage_is_known is gone"),
    "list opened": (lambda listed, by: rule(by, "stage").update(severity="warning"), "is open now"),
}
HARMLESS = {
    "nullable column added": lambda listed, by: listed.append({"name": "note", "logicalType": "string", "physicalType": "string"}),
    "column can no longer be null": lambda listed, by: by["bytes"].update(required=True),
    "text changed": lambda listed, by: by["reason"].update(description="Other words."),
    "order changed": lambda listed, by: listed.reverse(),
}


@pytest.mark.parametrize("name", BREAKING)
def test_a_breaking_change_is_found_and_needs_a_new_major_version(name):
    edit, message = BREAKING[name]
    old, new = changed(edit)
    changes = breaking_changes(old, new)
    assert len(changes) >= 1 and any(message in change for change in changes), changes
    assert not allowed(old, new, changes)
    old, new = changed(edit, "2.0.0")
    assert allowed(old, new, breaking_changes(old, new))


@pytest.mark.parametrize("name", HARMLESS)
def test_a_harmless_change_needs_no_new_major_version(name):
    old, new = changed(HARMLESS[name])
    assert breaking_changes(old, new) == [] and allowed(old, new, [])


def test_an_open_list_may_grow_but_not_shrink():
    old, new = CONTRACTS["ops_dq_results"], copy.deepcopy(CONTRACTS["ops_dq_results"])
    [listed] = [c["quality"][0]["arguments"]["validValues"] for c in new["schema"][0]["properties"] if c["name"] == "check_name"]
    listed.append("volume")
    assert breaking_changes(old, new) == []
    listed.remove("schema")
    assert len(breaking_changes(old, new)) == 1


def test_a_removed_or_renamed_table_is_breaking():
    old = CONTRACTS["ops_batches"]
    assert breaking_changes(old, {**old, "schema": []}) == ["table ops_batches removed"]
    assert breaking_changes(old, CONTRACTS["v_batch_status"])


@pytest.mark.parametrize("table", sorted(TABLES))
def test_a_contract_does_not_break_itself(table):
    assert breaking_changes(CONTRACTS[table], copy.deepcopy(CONTRACTS[table])) == []


def test_versions():
    found = [major({"version": version}) for version in ("1.0.0", "12.3.4", "1.0", "v1.0.0", "01.0.0", 1.0)]
    assert found == [1, 12, None, None, None, None] and major([]) is None
    assert allowed({"version": "9.3.1"}, {"version": "10.0.0"}, ["x"]), "a number, not a text"
    for old, new in (("2.0.0", "1.0.0"), ("2.1.0", "2.2.0"), ("none", "2.0.0")):
        assert not allowed({"version": old}, {"version": new}, ["x"])


# --- contracts/check.py with a fake in the place of git and datacontract-cli ---------------------

COMMIT = "0123456789abcdef0123456789abcdef01234567"
NAME = f"ops_batches{SUFFIX}"
CLI_ERROR = {"level": "error", "message": "found by the tool only"}


class Fake:
    """Answers like git and datacontract-cli 1.3.1, as brief-14/contracts/tests/test_check.py describes them."""

    def __init__(self, base: dict[str, str] | None = None, entries=(), findings=(), crash: str | None = None):
        self.base, self.entries, self.findings, self.crash = base or {}, list(entries), list(findings), crash
        self.commands: list[str] = []

    def __call__(self, command: list[str]) -> subprocess.CompletedProcess:
        self.commands.append(command[1])
        if self.crash == command[1]:
            return self.done(1, err="Error: something else")
        return getattr(self, command[1].replace("-", "_"))(command)

    @staticmethod
    def done(code: int = 0, out: str = "", err: str = "") -> subprocess.CompletedProcess:
        return subprocess.CompletedProcess([], code, out, err)

    def rev_parse(self, command):
        return self.done(out=COMMIT + "\n") if command[-1] == "main^{commit}" else self.done(128, err="fatal: Needed a single revision")

    def ls_tree(self, command):
        assert COMMIT in command
        return self.done(out="".join(f"{FOLDER}/{name}\0" for name in [*self.base, "README.md"]))

    def show(self, command):
        commit, path = command[-1].split(f":./{FOLDER}/")
        assert commit == COMMIT
        return self.done(out=self.base[path])

    def lint(self, command):
        checks = [{"name": "Data contract is valid", "result": "passed", "reason": None}]
        checks += [{"name": "a rule", "result": level, "reason": reason} for level, reason in self.findings]
        levels = {level for level, _ in self.findings}
        result = "failed" if "failed" in levels else "warning" if "warning" in levels else "passed"
        Path(command[command.index("--output") + 1]).write_text(json.dumps({"result": result, "checks": checks}), encoding="utf-8")
        return self.done(1 if result == "failed" else 0)  # a warning exits with 0

    def breaking(self, command):
        is_breaking = any(entry["level"] == "error" for entry in self.entries)
        return self.done(int(is_breaking), json.dumps({"entries": self.entries, "is_breaking": is_breaking}))


def put(folder: Path, contract: dict) -> dict[str, str]:
    """Write the contract into the folder and return the unchanged one as the base."""
    (folder / NAME).write_text(yaml.safe_dump(contract), encoding="utf-8")
    return {NAME: yaml.safe_dump(CONTRACTS["ops_batches"])}


def test_without_a_base_only_the_lint_runs_and_the_output_says_so(capsys):
    fake = Fake()
    assert check(ROOT / FOLDER, None, fake)
    assert fake.commands == ["lint"] * len(TABLES)
    assert "breaking changes are not looked for" in capsys.readouterr().out


@pytest.mark.parametrize(("version", "passes"), [("1.1.0", False), ("2.0.0", True)])
def test_a_change_the_tool_does_not_report_still_counts(tmp_path, capsys, version, passes):
    _, new = changed(BREAKING["value removed"][0], version)
    assert check(tmp_path, "main", Fake(base=put(tmp_path, new))) is passes
    assert "value error removed" in capsys.readouterr().out


@pytest.mark.parametrize(("version", "passes"), [("1.1.0", False), ("2.0.0", True)])
def test_a_change_only_the_tool_reports_counts_too(tmp_path, capsys, version, passes):
    _, new = changed(HARMLESS["text changed"], version)
    assert check(tmp_path, "main", Fake(base=put(tmp_path, new), entries=[CLI_ERROR])) is passes
    assert "datacontract-cli: found by the tool only" in capsys.readouterr().out


def test_an_added_nullable_column_passes(tmp_path, capsys):
    _, new = changed(HARMLESS["nullable column added"])
    assert check(tmp_path, "main", Fake(base=put(tmp_path, new), entries=[{"level": "info", "message": "Added"}]))
    assert "no breaking change" in capsys.readouterr().out


def test_a_removed_contract_fails_and_a_new_one_is_only_linted(tmp_path, capsys):
    base = put(tmp_path, CONTRACTS["ops_batches"])
    assert not check(tmp_path, "main", Fake(base={**base, f"gone{SUFFIX}": "version: 1.0.0\n"}))
    assert f"FAIL gone{SUFFIX}" in capsys.readouterr().out
    assert check(tmp_path, "main", Fake(base={}))
    assert "new since the base" in capsys.readouterr().out


@pytest.mark.parametrize("level", ["failed", "warning"])
def test_every_finding_of_the_lint_fails_also_a_warning(tmp_path, level):
    base = put(tmp_path, CONTRACTS["ops_batches"])
    assert not check(tmp_path, "main", Fake(base=base, findings=[(level, "validValues is missing")]))


@pytest.mark.parametrize("command", ["lint", "breaking", "ls-tree", "show"])
def test_a_crash_is_not_a_result(tmp_path, command):
    _, new = changed(BREAKING["column removed"][0], "2.0.0")
    with pytest.raises(CheckError):
        check(tmp_path, "main", Fake(base=put(tmp_path, new), crash=command))


def test_an_unknown_base_and_an_empty_folder_stop_the_check(tmp_path):
    with pytest.raises(CheckError, match="no contract"):
        check(tmp_path, None, Fake())
    with pytest.raises(CheckError, match="not a commit of this clone"):
        check(tmp_path, "gone", Fake())


def test_the_base_comes_from_the_option_or_the_variable_and_exit_codes(monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(module, "check", lambda folder, base: seen.append(base) or base != "bad")
    monkeypatch.delenv("BASE", raising=False)
    assert main([]) == 0
    monkeypatch.setenv("BASE", " main ")
    assert main([]) == 0 and main(["--base", "bad"]) == 1 and main(["--base", ""]) == 0
    assert seen == [None, "main", "bad", None]

    def broken(folder, base):
        raise CheckError("no such commit")

    monkeypatch.setattr(module, "check", broken)
    assert main([]) == 2 and "no such commit" in capsys.readouterr().err
