"""tools/governance_matrix.py without AWS. The fakes hold a small account: who may read which column, and the state
of Lake Formation. They show that the script notices a wrong account, not that AWS behaves like the fakes."""

from __future__ import annotations

import json

import pytest

from tools import governance_matrix as gm

ACCOUNT = "111122223333"
CONFIG = gm.load_config()
HIDDEN = CONFIG["hidden_column"]
COLUMNS = [*CONFIG["visible_columns"], HIDDEN, "occurred_at"]
IAM_GROUP = {"DataLakePrincipalIdentifier": "IAM_ALLOWED_PRINCIPALS"}
QUERY_ID = "0a1b2c3d-1111-2222-3333-444455556666"


class ClientError(Exception):
    def __init__(self, code: str, message: str = ""):
        super().__init__(code)
        self.response = {"Error": {"Code": code, "Message": message}}


class FakeAccount:
    """The catalog and the state of Lake Formation. `deploy` and `destroy` do what the stack does."""

    def __init__(self):
        self.settings = {"DataLakeAdmins": [], "CreateTableDefaultPermissions": [{"Principal": IAM_GROUP, "Permissions": ["ALL"]}]}
        self.tables = sorted({f"{CONFIG['database']}.{CONFIG['table']}", *CONFIG["unchanged_tables"]})
        self.permissions = [
            {"Principal": IAM_GROUP, "Resource": {"Table": {"CatalogId": ACCOUNT, "DatabaseName": name.split(".")[0], "Name": name.split(".")[1]}}, "Permissions": ["ALL"], "LastUpdatedBy": "x"}
            for name in self.tables
        ]
        self.locations, self.opt_ins, self.filters, self.workgroups = [], [], [], ["primary", "rl-data-etl"]

    def _own(self):
        return {part: [json.loads(line) for line in lines] for part, lines in gm.own_entries(CONFIG, ACCOUNT).items() if part != "workgroups"}

    def deploy(self):
        own = self._own()
        self.locations += own["locations"]
        self.permissions += [{**entry, "PermissionsWithGrantOption": []} for entry in own["permissions"]]
        self.opt_ins += [{**entry, "LastModified": "now", "LastUpdatedBy": "x"} for entry in own["opt_ins"]]
        self.filters += [{**entry, "TableCatalogId": ACCOUNT, "VersionId": "1"} for entry in own["filters"]]
        self.workgroups.append(CONFIG["workgroup"])

    def destroy(self):
        fresh = FakeAccount()
        self.__dict__.update(fresh.__dict__)


class FakeLakeFormation:
    def __init__(self, account):
        self.account = account

    def get_data_lake_settings(self):
        return {"DataLakeSettings": self.account.settings}

    def list_resources(self):
        return {"ResourceInfoList": self.account.locations}

    def list_permissions(self, NextToken=None):  # noqa: N803 - the AWS argument name
        """Two pages, so that a reader that stops after the first one fails."""
        half = len(self.account.permissions) // 2
        if NextToken:
            return {"PrincipalResourcePermissions": self.account.permissions[half:]}
        return {"PrincipalResourcePermissions": self.account.permissions[:half], "NextToken": "2"}

    def list_lake_formation_opt_ins(self):
        return {"LakeFormationOptInsInfoList": self.account.opt_ins}

    def list_data_cells_filter(self, Table):  # noqa: N803
        assert Table == {"DatabaseName": CONFIG["database"], "Name": CONFIG["table"]}
        return {"DataCellsFilters": self.account.filters}


class FakeGlue:
    def __init__(self, account, columns, registered=()):
        self.account, self.columns, self.registered = account, columns, registered

    def get_tables(self, DatabaseName):  # noqa: N803
        return {"TableList": [{"Name": name.split(".")[1]} for name in self.account.tables if name.startswith(f"{DatabaseName}.")]}

    def get_table(self, DatabaseName, Name):  # noqa: N803
        columns = [{"Name": name} for name in self.columns]
        return {"Table": {"StorageDescriptor": {"Columns": columns}, "IsRegisteredWithLakeFormation": f"{DatabaseName}.{Name}" in self.registered}}


class FakeAthena:
    """Refuses a query when its text holds one of `refused`: {text: reason}."""

    def __init__(self, account, refused=None):
        self.account, self.refused, self.queries, self.reason = account, refused or {}, [], None

    def list_work_groups(self):
        return {"WorkGroups": [{"Name": name} for name in self.account.workgroups]}

    def start_query_execution(self, QueryString, WorkGroup):  # noqa: N803
        self.queries.append((WorkGroup, QueryString))
        self.reason = next((reason for text, reason in self.refused.items() if text in QueryString), None)
        if self.reason == "at start":
            raise ClientError("AccessDeniedException", f"account {ACCOUNT}")
        return {"QueryExecutionId": QUERY_ID}

    def get_query_execution(self, QueryExecutionId):  # noqa: N803
        status = {"State": "FAILED", "StateChangeReason": self.reason} if self.reason else {"State": "SUCCEEDED"}
        return {"QueryExecution": {"Status": status}}


class FakeS3:
    def __init__(self, allowed):
        self.allowed = allowed

    def _answer(self, body):
        if not self.allowed:
            raise ClientError("AccessDenied")
        return body

    def list_objects_v2(self, Bucket, Prefix, MaxKeys):  # noqa: N803
        assert Bucket == f"rl-data-lake-{ACCOUNT}-eu-north-1" and MaxKeys == 1
        return self._answer({"Contents": [{"Key": f"{Prefix}x/data/1.parquet"}]})

    def get_object(self, Bucket, Key):  # noqa: N803
        return self._answer({"Body": None})


READER_REFUSED = {
    HIDDEN: f"COLUMN_NOT_FOUND: line 1:14: Column '{HIDDEN}' cannot be resolved or requester is not authorized to access requested resources",
    "$files": "AccessDeniedException",
    **{name: "at start" for name in CONFIG["unchanged_tables"]},
}


def control_of(account, **changes):
    return {"lakeformation": FakeLakeFormation(account), "glue": FakeGlue(account, COLUMNS), "athena": FakeAthena(account), "s3": FakeS3(True), **changes}


def reader_of(account, **changes):
    visible = [name for name in COLUMNS if name != HIDDEN]
    return {"glue": FakeGlue(account, visible), "athena": FakeAthena(account, READER_REFUSED), "s3": FakeS3(False), **changes}


def run(phase, account, path, control=None, reader=None, workgroup="rl-data-etl"):
    return gm.run(phase, CONFIG, ACCOUNT, control or control_of(account), reader or reader_of(account), workgroup, path)


@pytest.fixture
def account():
    return FakeAccount()


@pytest.fixture
def path(tmp_path, account):
    """The state "before", taken from the untouched account."""
    target = tmp_path / "governance" / "before.json"
    assert gm.passed(run("before", account, target))
    return target


def failed(document):
    return [item.get("subject") or item["check"] for item in document["rows"] + document["facts"] if not item["passed"]]


# --- the whole exercise ---


def test_the_exercise_passes_from_before_to_after(account, path):
    account.deploy()
    document = run("during", account, path)
    assert failed(document) == [] and gm.passed(document)
    account.destroy()
    document = run("after", account, path)
    assert failed(document) == [] and gm.passed(document)
    assert {row["role"] for row in document["rows"]} == {"control"}


def test_the_control_answers_every_question_of_the_reader():
    rows = gm.query_rows(CONFIG, "during")
    subjects = {role: [row["subject"] for row in rows if row["role"] == role] for role in ("reader", "control")}
    assert subjects["reader"] == subjects["control"]
    assert all(row["expected"] == gm.OK for row in rows if row["role"] == "control")
    assert [row["subject"] for row in rows if row["role"] == "reader" and row["expected"] == gm.OK] == [f"column {name}" for name in CONFIG["visible_columns"]]
    assert all(row["sql"].startswith("SELECT count(") for row in rows)  # no value of the table leaves Athena


# --- a filter that does not hold ---


def test_a_visible_hidden_column_fails(account, path):
    account.deploy()
    document = run("during", account, path, reader=reader_of(account, athena=FakeAthena(account, {**READER_REFUSED, HIDDEN: None})))
    assert failed(document) == [f"column {HIDDEN}", f"filter on {HIDDEN}"]


def test_a_refusal_counts_only_when_the_control_got_an_answer(account, path):
    account.deploy()
    control = control_of(account, athena=FakeAthena(account, {HIDDEN: "COLUMN_NOT_FOUND"}))
    document = run("during", account, path, control=control)
    refused = [row for row in document["rows"] if row["role"] == "reader" and row["subject"] == f"column {HIDDEN}"]
    assert refused[0]["outcome"] == gm.REFUSED and refused[0]["passed"] is False


def test_another_failure_is_not_a_refusal(account, path):
    account.deploy()
    document = run("during", account, path, reader=reader_of(account, athena=FakeAthena(account, {**READER_REFUSED, HIDDEN: "SYNTAX_ERROR: line 1"})))
    assert f"column {HIDDEN}" in failed(document)


@pytest.mark.parametrize("columns", [COLUMNS, CONFIG["visible_columns"]], ids=["nothing hidden", "too much hidden"])
def test_the_catalog_must_hide_exactly_one_column(account, path, columns):
    account.deploy()
    document = run("during", account, path, reader=reader_of(account, glue=FakeGlue(account, columns)))
    assert failed(document) == ["the catalog hides exactly one column from the reader"]


def test_a_reader_with_s3_access_fails(account, path):
    account.deploy()
    document = run("during", account, path, reader=reader_of(account, s3=FakeS3(True)))
    assert failed(document) == ["the reader cannot read the files of the table in S3"]


# --- changes for the others ---


def test_a_control_that_lost_a_table_fails(account, path):
    account.deploy()
    lost = CONFIG["unchanged_tables"][0]
    document = run("during", account, path, control=control_of(account, athena=FakeAthena(account, {lost: "AccessDeniedException"})))
    assert f"table {lost}" in failed(document)


def test_a_missing_iam_allowed_principals_grant_fails(account, path):
    account.deploy()
    del account.permissions[0]
    document = run("during", account, path)
    assert failed(document) == ["permissions: changed only by this stack"]
    fact = next(fact for fact in document["facts"] if not fact["passed"])
    assert len(fact["detail"]["removed"]) == 1 and "IAM_ALLOWED_PRINCIPALS" in fact["detail"]["removed"][0]


def test_changed_account_settings_fail(account, path):
    account.deploy()
    account.settings = {**account.settings, "CreateTableDefaultPermissions": []}
    assert failed(run("during", account, path)) == ["settings: changed only by this stack"]


def test_a_second_opt_in_fails(account, path):
    account.deploy()
    account.opt_ins.append({"Principal": {"DataLakePrincipalIdentifier": "arn:aws:iam::111122223333:role/other"}, "Resource": {"Table": {"Name": "t"}}})
    assert failed(run("during", account, path)) == ["opt_ins: changed only by this stack"]


@pytest.mark.parametrize(("table", "passes"), [(f"{CONFIG['database']}.{CONFIG['table']}", True), (CONFIG["unchanged_tables"][0], False)])
def test_no_other_table_may_become_registered(account, path, table, passes):
    account.deploy()
    document = run("during", account, path, control=control_of(account, glue=FakeGlue(account, COLUMNS, registered=(table,))))
    assert gm.passed(document) is passes


# --- the destroy ---


@pytest.mark.parametrize("part", ["locations", "permissions", "opt_ins", "filters", "workgroups"])
def test_every_leftover_is_found(account, path, part):
    account.deploy()
    left = list(getattr(account, part))
    account.destroy()
    setattr(account, part, left)
    assert failed(run("after", account, path)) == [f"{part}: as before the stack"]


def test_before_refuses_an_account_with_the_stack_in_it(account, tmp_path):
    account.deploy()
    with pytest.raises(gm.GovernanceError, match="already there"):
        run("before", account, tmp_path / "before.json")
    assert not (tmp_path / "before.json").exists()


def test_before_is_never_overwritten_and_always_needed(account, path, tmp_path):
    with pytest.raises(gm.GovernanceError, match="exists already"):
        run("before", account, path)
    with pytest.raises(gm.GovernanceError, match="no state from 'before'"):
        run("after", account, tmp_path / "nothing.json")


def test_a_broken_start_is_not_kept(account, tmp_path):
    target = tmp_path / "before.json"
    document = run("before", account, target, control=control_of(account, athena=FakeAthena(account, {HIDDEN: "COLUMN_NOT_FOUND"})))
    assert not gm.passed(document) and not target.exists()


# --- the rest ---


def test_the_control_may_not_share_the_readers_workgroup(account, tmp_path):
    with pytest.raises(gm.GovernanceError, match="another workgroup"):
        run("before", account, tmp_path / "before.json", workgroup=CONFIG["workgroup"])


def test_a_query_that_never_ends_is_stopped():
    class Endless(FakeAthena):
        stopped = None

        def get_query_execution(self, QueryExecutionId):  # noqa: N803
            return {"QueryExecution": {"Status": {"State": "RUNNING"}}}

        def stop_query_execution(self, QueryExecutionId):  # noqa: N803
            self.stopped = QueryExecutionId

    athena, now = Endless(FakeAccount()), [0.0]
    outcome, _ = gm.run_query(athena, "SELECT 1", "w", clock=lambda: now[0], sleep=lambda s: now.__setitem__(0, now[0] + 60 * s))
    assert outcome == gm.ERROR and athena.stopped == QUERY_ID


def test_an_error_that_is_not_from_aws_is_raised():
    class Broken(FakeAthena):
        def start_query_execution(self, QueryString, WorkGroup):  # noqa: N803
            raise RuntimeError("no network")

    with pytest.raises(RuntimeError):
        gm.run_query(Broken(FakeAccount()), "SELECT 1", "w")


def test_the_saved_report_is_masked_and_keeps_the_evidence(account, path, tmp_path):
    account.deploy()
    account.permissions.append({"Principal": {"DataLakePrincipalIdentifier": f"arn:aws:iam::{ACCOUNT}:user/some.person"}, "Resource": {"Table": {"Name": "t"}}, "Permissions": ["SELECT"]})
    text = gm.save(run("during", account, path), tmp_path / "results").read_bytes()
    assert ACCOUNT.encode() not in text and b"some.person" not in text and b"\r" not in text
    assert f"ev:athena:{QUERY_ID}".encode() in text


def test_rows_needs_no_aws(capsys):
    assert gm.main(["rows"]) == 0
    assert len(capsys.readouterr().out.splitlines()) == len(gm.query_rows(CONFIG, "during"))
