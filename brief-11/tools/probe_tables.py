"""The tests of the probe that create something and remove it again (reference-data-stack.md, section 5.5).

C0 to C15 are the tests, D1 to D7 the clean-up. What keeps the account clean:

- Every name is fixed and everything carries the mark ManagedBy = probe, so a later run finds what is left.
- C0 looks at every fixed name first. Something without the mark is not ours: nothing is created or deleted.
- The clean-up of a thing is registered before its create call, because a create can work and still fail.
- The clean-up deletes only what this run created or what carries the mark. A failed step is tried again, then
  recorded, and the next one runs. Ctrl-C does not end it.
- The last step looks up every fixed name again and fills `left_behind`.

Only the owner runs this, through the command line of the probe. This module opens no session of its own.
"""

from __future__ import annotations

import json
import re
import time
from datetime import date, datetime, timezone

from tools import probe_safety

REGION = "eu-north-1"
TAGS = {"Project": "aws-reliability-lab", "Repo": "project51", "ManagedBy": "probe"}

# Kinds of things with a fixed name, as they appear in `left_behind` and `stopped_by`.
BUCKET, WORKGROUP, MANAGED, DATABASE, GROUP = KINDS = (
    "bucket", "workgroup", "managed workgroup", "database", "schedule group",
)
WORKGROUP_NAMES = {WORKGROUP: "rl-data-probe", MANAGED: "rl-data-probe-managed"}
DATABASE_NAME = "rl_probe"
GROUP_NAME = "rl-data-probe"
OPENX, HIVE, BIG, LENIENT, ICEBERG = TABLES = (
    "events_openx", "events_hive", "events_big", "events_lenient", "iceberg_events",
)
SERDES = {OPENX: "org.openx.data.jsonserde.JsonSerDe", LENIENT: "org.openx.data.jsonserde.JsonSerDe",
          HIVE: "org.apache.hive.hcatalog.data.JsonSerDe"}

ENGINE = "Athena engine version 3"
SCAN_LIMIT = 10_000_000  # bytes, the smallest value that Athena takes
BIG_BYTES = 30_000_000
BATCH_ID = "c0ffee00c0ffee00"  # the form of a real batch ID
BROKEN_BATCH, GOOD_BATCH = "bad0bad0bad0bad0", "600d600d600d600d"

QUERY_SECONDS = 300
GROUP_SECONDS = 300  # a schedule group stays in DELETING for a while
GONE_SECONDS = 60
POLL_SECONDS = 2
TRIES = 3  # of one clean-up step
RETRY_SECONDS = 5
ROUNDS = 100  # of listing and deleting up to 1000 objects

# What a lookup of a fixed name can say.
ABSENT, LEAVING, OURS, EMPTY, FOREIGN = "absent", "being deleted", "ours", "empty and without a tag", "not ours"

# The nested payload (C6). Written by hand: json.dumps would lose 1.50 and the uneven spaces.
NESTED = '"nested": {"k": [1, 2, {"z": null}]}'
PAYLOAD_P1 = '{"b_key":1,"a_key":"x","price":1.50,' + NESTED + ',"text":"žluť","Upper":"U"}'
PAYLOAD_P2 = '[1,{"a":"b"}]'

# id, title, inputs that must exist, whether a failure stops the tests
TESTS = (
    ("C1", "S3 bucket", (), False),
    ("C2", "Athena workgroup with an enforced result location", ("bucket",), True),
    ("C3", "Glue database", (), True),
    ("C4", "S3 refuses a second write of the same key", ("bucket",), False),
    ("C5", "external table with partition projection", ("workgroup", "database"), True),
    ("C6", "nested payload as text, OpenX SerDe", ("events", OPENX), False),
    ("C6-hive", "nested payload as text, Hive JSON SerDe", ("events", OPENX), False),
    ("C7", "a source that is not in the projection gives no rows and no error", (OPENX,), False),
    ("C8", "Iceberg table with CREATE TABLE AS", ("workgroup", "database"), True),
    ("C9", "MERGE, the second one changes nothing", (ICEBERG,), False),
    ("C10", "read an old snapshot, query with a parameter", (ICEBERG,), False),
    ("C11", "OPTIMIZE and VACUUM", (ICEBERG,), False),
    ("C12", "the scan limit cancels a query", ("workgroup", "database"), False),
    ("C13", "workgroup with managed query results", (), False),
    ("C14", "EventBridge Scheduler group", (), False),
    ("C15", "one broken line: which queries it stops", ("bucket", OPENX), False),
)

# In this order. "stop" comes first, so that no query writes into a bucket that is already empty.
CLEAN_UP = (
    ("stop", "stop queries that still run"),
    ("D7", "schedule group"),
    ("D4", "managed workgroup"),
    ("D1", "Iceberg table"),
    ("D2", "external tables"),
    ("D3", "Glue database"),
    ("D5", "workgroup"),
    ("D6", "bucket with all its objects"),
    ("check", "look up every fixed name again"),
)
STEPS_OF = {
    BUCKET: ("D6",),
    WORKGROUP: ("stop", "D5"),
    MANAGED: ("stop", "D4"),
    DATABASE: ("D1", "D2", "D3"),
    GROUP: ("D7",),
}

NOT_FOUND = {"404", "NoSuchBucket", "NoSuchUpload", "EntityNotFoundException", "ResourceNotFoundException"}
LONG_NUMBER = re.compile(r"[0-9]{13,}")  # a snapshot ID in an error message


class Failed(Exception):
    """AWS answered, but not as expected."""


class StillThere(Failed):
    """Deleted, but the lookup still finds it."""


class NotOurs(Exception):
    """A fixed name is taken by something without the mark. It is never deleted."""


def bucket_name(account: str) -> str:
    return f"rl-data-probe-{account}-{REGION}"


def describe(account_hidden: str = "<account>") -> list[str]:
    """One line per thing that the tests create."""
    return [
        f"S3 bucket {bucket_name(account_hidden)}, private, about 30 MB for a few minutes",
        f"Athena workgroup {WORKGROUP_NAMES[WORKGROUP]}, scan limit 10 MB per query",
        f"Athena workgroup {WORKGROUP_NAMES[MANAGED]}, managed query results",
        f"Glue database {DATABASE_NAME} with the tables {OPENX}, {LENIENT}, {BIG} and {ICEBERG}, "
        f"and {HIVE} if {OPENX} cannot be read",
        f"EventBridge Scheduler group {GROUP_NAME}, without a schedule",
        "about 25 small Athena queries",
    ]


def error_code(exc: BaseException) -> str:
    """The code of a botocore ClientError, known by its `response`; empty for anything else."""
    response = getattr(exc, "response", None)
    return str((response.get("Error") or {}).get("Code", "")) if isinstance(response, dict) else ""


def is_not_found(exc: BaseException) -> bool:
    code = error_code(exc)
    if code == "InvalidRequestException":  # Athena has no code of its own for a missing workgroup
        return "not found" in str(exc.response["Error"].get("Message", "")).lower()
    return code in NOT_FOUND


def tag_list(tags: dict) -> list[dict]:
    return [{"Key": key, "Value": value} for key, value in tags.items()]


def event_lines(day: str) -> str:
    """The four lines of C4: a nested object, an array, null, and no payload at all."""
    head = '{{"event_id":"{}","event_type":"probe","occurred_at":"' + day + 'T10:00:0{}Z"'
    return "".join((
        head.format("p1", 0) + ',"payload":' + PAYLOAD_P1 + "}\n",
        head.format("p2", 1) + ',"payload":' + PAYLOAD_P2 + "}\n",
        head.format("p3", 2) + ',"payload":null}\n',
        head.format("p4", 3) + "}\n",
    ))


def big_body(day: str) -> bytes:
    line = json.dumps({"event_id": "big", "event_type": "probe", "occurred_at": f"{day}T10:00:00Z",
                       "payload": "x" * 900}) + "\n"
    return line.encode() * (BIG_BYTES // len(line) + 1)


def parse_json(text):
    """The parsed text, or None when it is missing or not JSON."""
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return None


def payload_answers(rows: dict) -> dict:
    """Yes or no: what the SerDe does to the text of a payload. `rows` maps event_id to the row."""
    texts = {name: rows.get(name, {}).get("payload") for name in ("p1", "p2", "p3", "p4")}
    text = texts["p1"] or ""
    found, wanted = parse_json(text), json.loads(PAYLOAD_P1)
    keys = [key.lower() for key in found] if isinstance(found, dict) else []
    return {
        "object_equals_input": found == wanted,
        "array_equals_input": parse_json(texts["p2"]) == json.loads(PAYLOAD_P2),
        "key_order_kept": keys == [key.lower() for key in wanted],
        "spaces_kept": NESTED in text,
        "number_1.50_kept": "1.50" in text,
        "upper_case_kept": '"Upper"' in text,
        "null_gives_null": "p3" in rows and texts["p3"] is None,
        "missing_gives_null": "p4" in rows and texts["p4"] is None,
    }


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class TableProbe:
    """One run. `result` holds the result so far, also after a KeyboardInterrupt."""

    def __init__(self, client_for, account: str, masker, today: date, say, sleep=time.sleep, now=utc_now,
                 timer=time.monotonic):
        if not re.fullmatch(r"[0-9]{12}", account or ""):
            raise ValueError("the account ID must have 12 digits")
        self.client_for, self.account, self.masker, self.say = client_for, account, masker, say
        self.sleep, self.now, self.timer = sleep, now, timer
        self.day = today.isoformat()
        self.bucket = bucket_name(account)
        self.registered: set[str] = set()  # clean-up steps
        self.created: set[str] = set()     # kinds whose create call answered in this run
        self.inputs: set[str] = set()      # what later tests can use
        self.queries: set[str] = set()     # started and not known to have ended
        self.leftovers: list[str] = []     # kinds that an earlier run left
        self.events_table = None           # the external table that C6 could read
        self.rows = 0                      # rows of the Iceberg table after C8
        self.interrupted = False
        self.result = {"tests": [], "clean_up": [], "left_behind": [], "stopped_by": None}

    def run(self) -> dict:
        """C0 to C15, then the clean-up, whatever happened."""
        try:
            if self._start():
                self._run_tests()
        except KeyboardInterrupt:
            self.interrupted = True
        finally:
            if self.registered:
                self._clean_up(self.registered)
        if self.interrupted:
            raise KeyboardInterrupt
        return self.result

    def clean_up_only(self) -> dict:
        """C0, then the clean-up of what carries the mark."""
        if self._look_first():
            self._remove_leftovers()
        return self.result

    # --- order of the tests ---

    def _look_first(self) -> bool:
        if self._test("C0", "the fixed names are free or carry the mark", self._c0):
            return True
        self.result["stopped_by"] = self.result["stopped_by"] or "C0"
        return False

    def _start(self) -> bool:
        if not self._look_first():
            return False
        self._remove_leftovers()
        if self.result["left_behind"]:
            self.result["stopped_by"] = "C0: an earlier run left something that could not be removed"
            return False
        return True

    def _remove_leftovers(self) -> None:
        if self.leftovers:
            self._tell(f"Left by an earlier run: {', '.join(self.leftovers)}")
            self._clean_up({step for kind in self.leftovers for step in STEPS_OF[kind]}, " (from an earlier run)")
        if self.interrupted:
            raise KeyboardInterrupt

    def _run_tests(self) -> None:
        actions = {
            "C1": self._c1, "C2": self._c2, "C3": self._c3, "C4": self._c4, "C5": self._c5,
            "C6": lambda facts: self._c6(facts, OPENX), "C6-hive": lambda facts: self._c6(facts, HIVE),
            "C7": self._c7, "C8": self._c8, "C9": self._c9, "C10": self._c10, "C11": self._c11,
            "C12": self._c12, "C13": self._c13, "C14": self._c14, "C15": self._c15,
        }
        for test_id, title, needs, stops in TESTS:
            missing = [name for name in needs if name not in self.inputs]
            if test_id == "C6-hive" and (missing or self.events_table):
                continue  # only the second try after C6 failed
            passed = self._test(test_id, title, actions[test_id], missing)
            if stops and not passed and not missing:
                self.result["stopped_by"] = test_id
                self._tell(f"{test_id} failed, so the other tests do not run.")
                return

    def _test(self, test_id: str, title: str, action, missing=()) -> bool:
        """Runs one test and records it. `action` fills the facts and raises when the test does not pass."""
        entry = {"id": test_id, "title": title, "started_at": self.now().strftime("%Y-%m-%dT%H:%M:%SZ"),
                 "seconds": 0.0, "ok": False, "facts": {}}
        self.result["tests"].append(entry)
        if missing:
            entry["skipped"] = f"missing: {', '.join(missing)}"
            self._tell(f"  skipped {test_id} {title}, {entry['skipped']}")
            return False
        facts: dict = {}
        started = self.timer()
        try:
            action(facts)
            entry["ok"] = True
        except BaseException as exc:
            entry["error"] = self._error(exc)
            if not isinstance(exc, Exception):
                raise
        finally:
            entry["seconds"] = round(self.timer() - started, 1)
            entry["facts"] = self._masked(facts)
        self._tell(f"  {'ok     ' if entry['ok'] else 'FAILED '} {test_id} {title}")
        if "error" in entry:
            self._tell(f"          {entry['error']['code']}: {entry['error']['message']}")
        return entry["ok"]

    # --- the tests ---

    def _c0(self, facts: dict) -> None:
        states = {kind: self._state(kind) for kind in KINDS}
        self.leftovers = [kind for kind, state in states.items() if state in (LEAVING, OURS, EMPTY)]
        facts["from_an_earlier_run"] = list(self.leftovers)
        foreign = [kind for kind, state in states.items() if state == FOREIGN]
        if foreign:
            self.result["left_behind"] = list(self.leftovers)
            self.result["stopped_by"] = f"C0: not ours: {', '.join(foreign)}"
            raise NotOurs(f"without the mark ManagedBy = probe: {', '.join(foreign)}")

    def _c1(self, facts: dict) -> None:
        self.registered.update(STEPS_OF[BUCKET])
        if not self._wait(self._create_bucket, 120, 10):
            raise Failed("S3 still refuses the name of the bucket that was just removed")
        self.created.add(BUCKET)
        self._s3("put_public_access_block", PublicAccessBlockConfiguration={
            "BlockPublicAcls": True, "IgnorePublicAcls": True, "BlockPublicPolicy": True, "RestrictPublicBuckets": True,
        })
        self._s3("put_bucket_tagging", Tagging={"TagSet": tag_list(TAGS)})
        # Only now may anything be written: a bucket with objects and without the mark would look like a foreign one.
        self.inputs.add("bucket")
        facts["created"] = True

    def _create_bucket(self) -> bool:
        """False while S3 still works on the removal of a bucket with the same name."""
        try:
            self.client_for("s3", REGION).create_bucket(
                Bucket=self.bucket, CreateBucketConfiguration={"LocationConstraint": REGION})
            return True
        except Exception as exc:
            if error_code(exc) != "OperationAborted":
                raise
            return False

    def _c2(self, facts: dict) -> None:
        location = f"s3://{self.bucket}/results/"
        self._create_workgroup(WORKGROUP, {"ResultConfiguration": {"OutputLocation": location}})
        found = self._get(WORKGROUP)["WorkGroup"]["Configuration"]
        facts.update({
            "enforced": found.get("EnforceWorkGroupConfiguration"),
            "scan_limit_bytes": found.get("BytesScannedCutoffPerQuery"),
            "engine": found.get("EngineVersion", {}).get("EffectiveEngineVersion"),
            "result_location_kept": found.get("ResultConfiguration", {}).get("OutputLocation") == location,
        })
        if list(facts.values()) != [True, SCAN_LIMIT, ENGINE, True]:
            raise Failed("GetWorkGroup shows other values than CreateWorkGroup got")
        self.inputs.add("workgroup")

    def _create_workgroup(self, kind: str, results: dict) -> None:
        self.registered.update(STEPS_OF[kind])
        self.client_for("athena", REGION).create_work_group(
            Name=WORKGROUP_NAMES[kind],
            Description="Temporary, made by the probe of Brief 11",
            Configuration={
                "EnforceWorkGroupConfiguration": True,
                "PublishCloudWatchMetricsEnabled": False,
                "BytesScannedCutoffPerQuery": SCAN_LIMIT,
                "EngineVersion": {"SelectedEngineVersion": ENGINE},
                **results,
            },
            Tags=tag_list(TAGS),
        )
        self.created.add(kind)

    def _c3(self, facts: dict) -> None:
        self.registered.update(STEPS_OF[DATABASE])
        self.client_for("glue", REGION).create_database(DatabaseInput={
            "Name": DATABASE_NAME, "Description": "Temporary, made by the probe of Brief 11", "Parameters": dict(TAGS),
        })
        self.created.add(DATABASE)
        facts["mark_kept"] = self._tags(DATABASE, self._get(DATABASE)).get("ManagedBy") == TAGS["ManagedBy"]
        if not facts["mark_kept"]:
            raise Failed("GetDatabase does not show the parameters")
        self.inputs.add("database")

    def _c4(self, facts: dict) -> None:
        request = {
            "Key": f"incoming/source=probe_a/dt={self.day}/batch={BATCH_ID}/events.ndjson",
            "Body": event_lines(self.day).encode("utf-8"), "ContentType": "application/x-ndjson", "IfNoneMatch": "*",
        }
        self._s3("put_object", **request)
        self.inputs.add("events")
        try:
            self._s3("put_object", **request)
        except Exception as exc:
            refused = self._error(exc)
            facts["second_write"] = {"code": refused["code"], "http_status": refused["http_status"]}
            if refused["http_status"] != 412:
                raise
        else:
            raise Failed("the second write was not refused")

    def _c5(self, facts: dict) -> None:
        self._create_events_table(facts, OPENX)
        self.inputs.add(OPENX)

    def _create_events_table(self, facts: dict, table: str) -> None:
        options = "\nWITH SERDEPROPERTIES ('ignore.malformed.json' = 'true')" if table == LENIENT else ""
        self._query(facts, "CREATE EXTERNAL TABLE", f"""\
CREATE EXTERNAL TABLE {DATABASE_NAME}.{table} (
  event_id string, event_type string, occurred_at string, payload string
)
PARTITIONED BY (source string, dt string)
ROW FORMAT SERDE '{SERDES[table]}'{options}
LOCATION 's3://{self.bucket}/incoming/'
TBLPROPERTIES (
  'projection.enabled' = 'true',
  'projection.source.type' = 'enum',
  'projection.source.values' = 'probe_a,probe_b',
  'projection.dt.type' = 'date',
  'projection.dt.format' = 'yyyy-MM-dd',
  'projection.dt.range' = '{self.day},NOW+1DAYS'
)""")

    def _select_payload(self, facts: dict, table: str, source: str) -> list[dict]:
        return self._select(facts, "SELECT payload", f"""\
SELECT event_id, payload,
       json_extract_scalar(payload, '$.b_key')       AS b_key,
       json_extract_scalar(payload, '$.nested.k[0]') AS nested_k0,
       json_extract_scalar(payload, '$.text')        AS text_value,
       "$path" LIKE '%/batch={BATCH_ID}/%'           AS path_ok
FROM {DATABASE_NAME}.{table}
WHERE source = '{source}' AND dt = '{self.day}'
ORDER BY event_id""")

    def _c6(self, facts: dict, table: str) -> None:
        if table == HIVE:
            self._create_events_table(facts, table)
        rows = {row["event_id"]: row for row in self._select_payload(facts, table, "probe_a")}
        first = rows.get("p1", {})
        facts.update({
            "rows": len(rows),
            "number_read": first.get("b_key") == "1",
            "nested_number_read": first.get("nested_k0") == "1",
            "text_read": first.get("text_value") == "žluť",
            "path_shows_batch": first.get("path_ok") == "true",
        })
        passed = all(value for key, value in facts.items() if key not in ("queries", "rows"))
        facts.update(payload_answers(rows))
        if not passed:
            raise Failed("the values of the nested payload did not come back")
        self.events_table = table

    def _c7(self, facts: dict) -> None:
        facts["rows"] = len(self._select_payload(facts, self.events_table or OPENX, "probe_x"))
        if facts["rows"]:
            raise Failed("rows of a source that is not in the projection")

    def _c8(self, facts: dict) -> None:
        if self.events_table:
            rows = f"{DATABASE_NAME}.{self.events_table}\nWHERE source = 'probe_a' AND dt = '{self.day}'"
        else:  # C4 or C6 failed; Iceberg can still be tested
            rows = (f"(VALUES ('p1', 'probe', '{self.day}T10:00:00Z'), ('p2', 'probe', '{self.day}T10:00:01Z'))"
                    " AS v (event_id, event_type, occurred_at)")
        self._query(facts, "CREATE TABLE AS", f"""\
CREATE TABLE {DATABASE_NAME}.{ICEBERG}
WITH (
  table_type = 'ICEBERG',
  is_external = false,
  format = 'PARQUET',
  location = 's3://{self.bucket}/tables/{DATABASE_NAME}/{ICEBERG}/',
  partitioning = ARRAY['day(occurred_at)']
) AS
SELECT event_id, event_type,
       CAST(from_iso8601_timestamp(occurred_at) AS timestamp(6)) AS occurred_at
FROM {rows}""")
        table = self._get(ICEBERG)["Table"]
        location = table.get("StorageDescriptor", {}).get("Location", "")
        facts["is_iceberg"] = table.get("Parameters", {}).get("table_type", "").upper() == "ICEBERG"
        facts["location_under_tables"] = location.startswith(f"s3://{self.bucket}/tables/")
        facts["rows"] = self.rows = self._count(facts, f"{DATABASE_NAME}.{ICEBERG}")
        if not (facts["is_iceberg"] and facts["location_under_tables"] and self.rows):
            raise Failed("the table is not an Iceberg table with rows under tables/")
        self.inputs.add(ICEBERG)

    def _c9(self, facts: dict) -> None:
        merge = f"""\
MERGE INTO {DATABASE_NAME}.{ICEBERG} t
USING (
  SELECT 'p5' AS event_id, 'probe' AS event_type,
         CAST(TIMESTAMP '{self.day} 10:00:04' AS timestamp(6)) AS occurred_at
  UNION ALL
  SELECT 'p6' AS event_id, 'probe' AS event_type,
         CAST(TIMESTAMP '{self.day} 10:00:05' AS timestamp(6)) AS occurred_at
) s
ON t.event_id = s.event_id
WHEN NOT MATCHED THEN INSERT (event_id, event_type, occurred_at)
  VALUES (s.event_id, s.event_type, s.occurred_at)"""
        facts["snapshots_before"] = len(self._snapshots(facts))
        for turn in ("first", "second"):
            query_id = self._query(facts, f"{turn} MERGE", merge)
            answer = self.client_for("athena", REGION).get_query_results(QueryExecutionId=query_id)
            facts[f"rows_changed_{turn}"] = answer.get("UpdateCount")
            facts[f"snapshots_after_{turn}"] = len(self._snapshots(facts))
        if (facts["rows_changed_first"], facts["rows_changed_second"]) != (2, 0):
            raise Failed("expected 2 changed rows, then 0")

    def _c10(self, facts: dict) -> None:
        table = f"{DATABASE_NAME}.{ICEBERG}"
        first = self._snapshots(facts)[0]
        facts["rows_now"] = self._count(facts, table)
        facts["rows_in_first_snapshot"] = self._count(facts, f"{table} FOR VERSION AS OF {first}")
        found = self._select(facts, "SELECT with a parameter", f"SELECT event_id FROM {table} WHERE event_id = ?",
                             parameters=["'p1'"])
        facts["rows_with_parameter"] = len(found)
        if facts["rows_in_first_snapshot"] != self.rows or found != [{"event_id": "p1"}]:
            raise Failed("the old snapshot or the query with a parameter gave other rows")

    def _c11(self, facts: dict) -> None:
        problems = []
        for name, sql in (("OPTIMIZE", f"OPTIMIZE {DATABASE_NAME}.{ICEBERG} REWRITE DATA USING BIN_PACK"),
                          ("VACUUM", f"VACUUM {DATABASE_NAME}.{ICEBERG}")):
            try:
                self._query(facts, name, sql)
            except Failed as exc:
                problems.append(str(exc))
        if problems:
            raise Failed("; ".join(problems))

    def _c12(self, facts: dict) -> None:
        self._s3("put_object", Key="big/events.ndjson", Body=big_body(self.day), ContentType="application/x-ndjson")
        self._query(facts, "CREATE EXTERNAL TABLE", f"""\
CREATE EXTERNAL TABLE {DATABASE_NAME}.{BIG} (
  event_id string, event_type string, occurred_at string, payload string
)
ROW FORMAT SERDE '{SERDES[OPENX]}'
LOCATION 's3://{self.bucket}/big/'""")
        self._query(facts, "SELECT over the scan limit",
                    f"SELECT max(payload) AS last_payload FROM {DATABASE_NAME}.{BIG}", wanted="CANCELLED")

    def _c13(self, facts: dict) -> None:
        self._create_workgroup(MANAGED, {"ManagedQueryResultsConfiguration": {"Enabled": True}})
        rows = self._select(facts, "SELECT 1", "SELECT 1 AS one", workgroup=WORKGROUP_NAMES[MANAGED])
        facts["rows"] = len(rows)
        if rows != [{"one": "1"}]:
            raise Failed("the result did not come back through GetQueryResults")

    def _c14(self, facts: dict) -> None:
        self.registered.update(STEPS_OF[GROUP])
        self.client_for("scheduler", REGION).create_schedule_group(Name=GROUP_NAME, Tags=tag_list(TAGS))
        self.created.add(GROUP)
        facts["created"] = True

    def _c15(self, facts: dict) -> None:
        """Two batches of one source and day, one with a broken line. A stopped query is an answer, not a failure."""
        good = '{"event_id":"g%d","event_type":"probe","occurred_at":"' + self.day + 'T10:00:00Z"}\n'
        for batch, body in ((BROKEN_BATCH, good % 1 + '{"event_id":"broken\n'), (GOOD_BATCH, good % 2)):
            self._s3("put_object", Key=f"incoming/source=probe_b/dt={self.day}/batch={batch}/events.ndjson",
                     Body=body.encode(), ContentType="application/x-ndjson")
        self._create_events_table(facts, LENIENT)
        only_good = f""" AND "$path" LIKE '%/batch={GOOD_BATCH}/%'"""
        for name, table, more in (("default", OPENX, ""), ("default_only_the_good_batch", OPENX, only_good),
                                  ("ignore_malformed", LENIENT, "")):
            try:
                [row] = self._select(facts, f"SELECT {name}", f"""\
SELECT count(*) AS n, count(event_id) AS with_id
FROM {DATABASE_NAME}.{table}
WHERE source = 'probe_b' AND dt = '{self.day}'{more}""")
                facts[name] = {"rows": int(row["n"]), "rows_with_id": int(row["with_id"])}
            except Failed:
                facts[name] = "the query failed"  # the reason is in `queries`
        if facts["ignore_malformed"] == "the query failed":
            raise Failed("a broken line stops the query even with ignore.malformed.json")

    # --- Athena ---

    def _query(self, facts: dict, name: str, sql: str, *, workgroup=WORKGROUP_NAMES[WORKGROUP], parameters=None,
               wanted="SUCCEEDED") -> str:
        """Runs one statement to its end, records state, scanned bytes and reason, and returns the query ID."""
        athena = self.client_for("athena", REGION)
        request = {"QueryString": sql, "WorkGroup": workgroup}
        if parameters:
            request["ExecutionParameters"] = parameters
        query_id = athena.start_query_execution(**request)["QueryExecutionId"]
        self.queries.add(query_id)
        entry = {"query": name, "state": "not known", "scanned_bytes": None}
        facts.setdefault("queries", []).append(entry)

        def ended():
            execution = athena.get_query_execution(QueryExecutionId=query_id)["QueryExecution"]
            entry["state"] = execution["Status"]["State"]
            return execution if entry["state"] in ("SUCCEEDED", "FAILED", "CANCELLED") else None

        execution = self._wait(ended, QUERY_SECONDS)
        if not execution:
            athena.stop_query_execution(QueryExecutionId=query_id)
            raise Failed(f"{name}: no end after {QUERY_SECONDS} seconds")
        self.queries.discard(query_id)
        entry["scanned_bytes"] = execution.get("Statistics", {}).get("DataScannedInBytes")
        reason = execution["Status"].get("StateChangeReason")
        if reason:
            entry["reason"] = reason  # _test masks all facts
        if entry["state"] != wanted:
            raise Failed(f"{name}: {entry['state']}, expected {wanted}: {reason or 'no reason given'}")
        return query_id

    def _select(self, facts: dict, name: str, sql: str, **options) -> list[dict]:
        """The rows as dictionaries. The first row holds the names; a NULL has no VarCharValue."""
        query_id = self._query(facts, name, sql, **options)
        answer = self.client_for("athena", REGION).get_query_results(QueryExecutionId=query_id)
        rows = [[cell.get("VarCharValue") for cell in row.get("Data", [])] for row in answer["ResultSet"]["Rows"]]
        return [dict(zip(rows[0], row)) for row in rows[1:]]

    def _count(self, facts: dict, source: str) -> int:
        return int(self._select(facts, "SELECT count", f"SELECT count(*) AS n FROM {source}")[0]["n"])

    def _snapshots(self, facts: dict) -> list[int]:
        """Snapshot IDs, the oldest first. They are used in queries and never recorded."""
        rows = self._select(facts, "SELECT snapshots",
                            f'SELECT snapshot_id FROM "{DATABASE_NAME}"."{ICEBERG}$snapshots" ORDER BY committed_at')
        return [int(row["snapshot_id"]) for row in rows]

    # --- lookups ---

    def _s3(self, method: str, **parameters):
        """A call for our bucket. S3 refuses it when the bucket belongs to another account."""
        call = getattr(self.client_for("s3", REGION), method)
        return call(Bucket=self.bucket, ExpectedBucketOwner=self.account, **parameters)

    def _get(self, kind: str) -> dict:
        """The answer of the read call for one kind, or for one table."""
        if kind == BUCKET:
            return self._s3("head_bucket")
        if kind in WORKGROUP_NAMES:
            return self.client_for("athena", REGION).get_work_group(WorkGroup=WORKGROUP_NAMES[kind])
        if kind == GROUP:
            return self.client_for("scheduler", REGION).get_schedule_group(Name=GROUP_NAME)
        glue = self.client_for("glue", REGION)
        if kind == DATABASE:
            return glue.get_database(Name=DATABASE_NAME)
        return glue.get_table(DatabaseName=DATABASE_NAME, Name=kind)

    def _find(self, kind: str) -> dict | None:
        """Like _get, but None when it does not exist."""
        try:
            return self._get(kind)
        except Exception as exc:
            if is_not_found(exc):
                return None
            raise

    def _tags(self, kind: str, found: dict) -> dict:
        if kind == DATABASE:
            return found["Database"].get("Parameters") or {}
        if kind == BUCKET:
            try:
                tags = self._s3("get_bucket_tagging")["TagSet"]
            except Exception as exc:
                if error_code(exc) != "NoSuchTagSet":
                    raise
                tags = []
        elif kind == GROUP:
            tags = self.client_for("scheduler", REGION).list_tags_for_resource(ResourceArn=found["Arn"])["Tags"]
        else:
            arn = f"arn:aws:athena:{REGION}:{self.account}:workgroup/{WORKGROUP_NAMES[kind]}"
            tags = self.client_for("athena", REGION).list_tags_for_resource(ResourceARN=arn)["Tags"]
        return {tag["Key"]: tag["Value"] for tag in tags}

    def _state(self, kind: str) -> str:
        try:
            found = self._find(kind)
        except Exception as exc:
            if kind == BUCKET and error_code(exc) in ("403", "AccessDenied"):
                return FOREIGN  # the name belongs to another account, or we may not look
            raise
        if found is None:
            return ABSENT
        if kind == GROUP and found.get("State") == "DELETING":
            return LEAVING
        tags = self._tags(kind, found)
        if tags.get("ManagedBy") == TAGS["ManagedBy"]:
            return OURS
        if kind == BUCKET and not tags and not self._versions() and not self._uploads():
            return EMPTY  # a stop between CreateBucket and PutBucketTagging
        return FOREIGN

    def _is_ours(self, kind: str) -> bool:
        """True when it may be deleted, False when there is nothing to delete. Raises NotOurs for anything else."""
        if kind in self.created:
            return True
        state = self._state(kind)
        if state == FOREIGN:
            raise NotOurs(f"{kind} without the mark, not deleted")
        return state not in (ABSENT, LEAVING)

    def _versions(self) -> list[dict]:
        answer = self._s3("list_object_versions")
        found = answer.get("Versions", []) + answer.get("DeleteMarkers", [])
        return [{"Key": item["Key"], "VersionId": item["VersionId"]} for item in found]

    def _uploads(self) -> list[dict]:
        return self._s3("list_multipart_uploads").get("Uploads", [])

    # --- clean-up ---

    def _clean_up(self, steps: set[str], note: str = "") -> None:
        """Runs the steps in the fixed order. Neither an error nor Ctrl-C keeps the next step from running."""
        actions = {
            "stop": self._stop_queries, "D7": self._delete_group,
            "D4": lambda: self._delete_workgroup(MANAGED), "D1": self._drop_iceberg, "D2": self._delete_tables,
            "D3": self._delete_database, "D5": lambda: self._delete_workgroup(WORKGROUP), "D6": self._delete_bucket,
            "check": self._look_again,
        }
        waiting = [step for step in CLEAN_UP if step[0] in steps or step[0] == "check"]
        tries = 0
        while waiting:
            step_id, title = waiting[0]
            entry = {"id": step_id, "title": title + note, "ok": False}
            try:
                tries += 1
                try:
                    actions[step_id]()
                    entry["ok"] = True
                except Exception as exc:
                    entry["error"] = self._error(exc)
                    if tries < TRIES and not isinstance(exc, (NotOurs, StillThere)):
                        self.sleep(RETRY_SECONDS)
                        continue
                self._tell(f"  {'ok     ' if entry['ok'] else 'FAILED '} {step_id} {entry['title']}")
                if "error" in entry:
                    self._tell(f"          {entry['error']['code']}: {entry['error']['message']}")
            except KeyboardInterrupt as exc:
                self.interrupted = True
                if tries < TRIES:
                    self._tell("Interrupted. The clean-up goes on, so that nothing is left in the account.")
                    continue
                entry.update(ok=False, error=self._error(exc))
            self.result["clean_up"].append(entry)
            waiting.pop(0)
            tries = 0
        if self.interrupted and self.result["left_behind"]:  # the caller gets no result then
            self._tell(f"STILL IN THE ACCOUNT: {', '.join(self.result['left_behind'])}")

    def _stop_queries(self) -> None:
        athena = self.client_for("athena", REGION)
        for query_id in sorted(self.queries):
            athena.stop_query_execution(QueryExecutionId=query_id)
        # Also a query whose start call failed after Athena had taken it, or one of an earlier run.
        for query_id in self._running_queries():
            athena.stop_query_execution(QueryExecutionId=query_id)
        if not self._wait(lambda: not self._running_queries(), GONE_SECONDS):
            raise StillThere("a query still runs")
        self.queries.clear()

    def _running_queries(self) -> list[str]:
        athena = self.client_for("athena", REGION)
        found = set(self.queries)
        for kind, name in WORKGROUP_NAMES.items():
            try:
                if not self._is_ours(kind):
                    continue
            except NotOurs:  # D4 or D5 reports it; its queries are not ours either
                continue
            request = {"WorkGroup": name, "MaxResults": 50}
            while request:
                answer = athena.list_query_executions(**request)
                found.update(answer.get("QueryExecutionIds", []))
                request = answer.get("NextToken") and {**request, "NextToken": answer["NextToken"]}
        ids, running = sorted(found), []
        for start in range(0, len(ids), 50):
            answer = athena.batch_get_query_execution(QueryExecutionIds=ids[start:start + 50])
            running += [execution["QueryExecutionId"] for execution in answer.get("QueryExecutions", [])
                        if execution["Status"]["State"] in ("QUEUED", "RUNNING")]
        return running

    def _delete(self, call, **parameters) -> None:
        """A delete call. Something that does not exist counts as deleted."""
        try:
            call(**parameters)
        except Exception as exc:
            if not is_not_found(exc):
                raise

    def _wait_until_gone(self, kind: str, seconds: int = GONE_SECONDS) -> None:
        if not self._wait(lambda: self._find(kind) is None, seconds):
            raise StillThere(f"{kind} is still there after {seconds} seconds")

    def _delete_group(self) -> None:
        if self._is_ours(GROUP):
            try:
                self._delete(self.client_for("scheduler", REGION).delete_schedule_group, Name=GROUP_NAME)
            except Exception as exc:
                if error_code(exc) != "ConflictException":  # it is being deleted already
                    raise
        self._wait_until_gone(GROUP, GROUP_SECONDS)

    def _delete_workgroup(self, kind: str) -> None:
        if self._is_ours(kind):
            self._delete(self.client_for("athena", REGION).delete_work_group,
                         WorkGroup=WORKGROUP_NAMES[kind], RecursiveDeleteOption=True)
        self._wait_until_gone(kind)

    def _drop_iceberg(self) -> None:
        """DROP TABLE also removes the files. If Athena cannot do it, Glue removes the entry and D6 the files."""
        if not self._is_ours(DATABASE) or self._find(ICEBERG) is None:
            return
        try:
            if self._is_ours(WORKGROUP):
                self._query({}, "DROP TABLE", f"DROP TABLE IF EXISTS {DATABASE_NAME}.{ICEBERG}")
        except Exception as exc:
            self._tell(f"          Athena did not drop the table, Glue does: {self._error(exc)['message']}")
        if self._find(ICEBERG) is not None:
            self._delete(self.client_for("glue", REGION).delete_table, DatabaseName=DATABASE_NAME, Name=ICEBERG)
        self._wait_until_gone(ICEBERG)

    def _delete_tables(self) -> None:
        if not self._is_ours(DATABASE):
            return
        problems = []
        for table in (OPENX, HIVE, BIG, LENIENT):
            try:
                self._delete(self.client_for("glue", REGION).delete_table, DatabaseName=DATABASE_NAME, Name=table)
                self._wait_until_gone(table)
            except Exception as exc:
                problems.append(exc)
        if problems:
            raise problems[0]

    def _delete_database(self) -> None:
        if self._is_ours(DATABASE):
            self._delete(self.client_for("glue", REGION).delete_database, Name=DATABASE_NAME)
        self._wait_until_gone(DATABASE)

    def _delete_bucket(self) -> None:
        if not self._is_ours(BUCKET):
            return
        try:
            # Without the mark it is ours only as long as it is empty. DeleteBucket refuses a bucket with objects.
            if BUCKET in self.created or self._state(BUCKET) == OURS:
                self._empty_bucket()
            self._s3("delete_bucket")
        except Exception as exc:
            if not is_not_found(exc):
                raise
        self._wait_until_gone(BUCKET)

    def _empty_bucket(self) -> None:
        for _ in range(ROUNDS):
            uploads, versions = self._uploads(), self._versions()
            for upload in uploads:
                self._delete(self._s3, method="abort_multipart_upload", Key=upload["Key"], UploadId=upload["UploadId"])
            if versions:
                answer = self._s3("delete_objects", Delete={"Objects": versions[:1000], "Quiet": True})
                errors = answer.get("Errors", [])
                if errors:
                    codes = sorted({str(error.get("Code")) for error in errors})
                    raise Failed(f"{len(errors)} objects were not deleted: {', '.join(codes)}")
            if not uploads and not versions:
                return
        raise Failed("the bucket does not get empty")

    def _look_again(self) -> None:
        """Every fixed name once more. A name that cannot be looked up counts as left."""
        shown = {kind: kind for kind in KINDS} | {table: f"table {table}" for table in TABLES}
        self.result["left_behind"] = list(shown.values())  # until the lookup is complete
        left, problem = [], None
        for kind, name in shown.items():
            try:
                there = self._find(kind) is not None
            except Exception as exc:
                there, problem = True, exc
            if there:
                left.append(name)
        self.result["left_behind"] = left
        if problem:
            raise problem
        if left:
            raise StillThere(", ".join(left))

    # --- small helpers ---

    def _tell(self, line: str) -> None:
        """A closed or broken console must not end the clean-up."""
        try:
            self.say(line)
        except Exception:
            pass

    def _wait(self, check, seconds: int, pause: int = POLL_SECONDS):
        """Calls `check` until it returns something true, or until the time is up. Returns the last answer."""
        waited = 0
        while True:
            answer = check()
            if answer or waited >= seconds:
                return answer
            self.sleep(pause)
            waited += pause

    def _error(self, exc: BaseException) -> dict:
        return self._masked(probe_safety.error_facts(exc, self.masker))

    def _masked(self, value):
        """Masks every text in facts, also inside lists and dictionaries."""
        if isinstance(value, dict):
            return {key: self._masked(item) for key, item in value.items()}
        if isinstance(value, list):
            return [self._masked(item) for item in value]
        return LONG_NUMBER.sub("<number>", self.masker.text(value)) if isinstance(value, str) else value
