"""An in-memory stand-in for the four AWS services that tools/probe_tables.py uses. No network, no botocore.

    fake = FakeAws("111122223333")
    fake.client_for("s3", "eu-north-1").head_bucket(Bucket="...")
    fake.fail("CreateWorkGroup", after=True)     # the change takes effect and the call still fails
    fake.calls                                   # [("s3", "HeadBucket", {...}), ...]

What is assumed and not known from AWS is marked with "Assumed". The live run may differ there.
"""

from __future__ import annotations

import copy
import itertools
import json
import re

REGION = "eu-north-1"
STATUS = {"404": 404, "403": 403, "NoSuchBucket": 404, "NoSuchTagSet": 404, "PreconditionFailed": 412,
          "BucketAlreadyOwnedByYou": 409, "BucketAlreadyExists": 409, "BucketNotEmpty": 409, "OperationAborted": 409,
          "ConflictException": 409, "ResourceNotFoundException": 404, "InternalServerException": 500}
TICKS = 3  # a query ends after so many further calls of any kind


class FakeError(Exception):
    """Has the shape of botocore.exceptions.ClientError."""

    def __init__(self, code: str, message: str, operation: str = ""):
        super().__init__(f"An error occurred ({code}) when calling the {operation} operation: {message}")
        self.operation_name = operation
        self.response = {
            "Error": {"Code": code, "Message": message},
            "ResponseMetadata": {"HTTPStatusCode": STATUS.get(code, 400), "RequestId": "request-id"},
        }


class Client:
    """Turns get_work_group(...) into the operation GetWorkGroup of one service."""

    def __init__(self, fake: "FakeAws", service: str):
        self._fake, self._service = fake, service

    def __getattr__(self, method: str):
        operation = "".join(part.capitalize() for part in method.split("_"))
        if not hasattr(self._fake, f"_{self._service}_{operation}"):
            raise AttributeError(f"the fake has no {self._service} {method}")
        return lambda **parameters: self._fake.call(self._service, operation, parameters)


class FakeAws:
    def __init__(self, account: str):
        self.account = account
        self.calls: list[tuple[str, str, dict]] = []
        self.answers: list[tuple[str, str, dict]] = []
        self.faults: list[dict] = []
        self.ids = itertools.count(1)
        # S3
        self.buckets: dict[str, dict] = {}
        self.page = 1000                      # keys per page of ListObjectVersions
        self.locked_keys: set[str] = set()    # DeleteObjects answers 200 with an error for these
        self.name_blocked = 0                 # so many CreateBucket calls answer OperationAborted
        # Athena
        self.workgroups: dict[str, dict] = {}
        self.queries: dict[str, dict] = {}
        self.endless: set[str] = set()        # first words of statements that never end by themselves
        self.broken: dict[str, str] = {}      # first words of a statement -> reason of its failure
        self.scan_limit_works = True
        self.strict_serde = False             # ignore.malformed.json has no effect
        self.payload_text = {"openx": lambda text: text, "hcatalog": lambda text: text}  # what a SerDe returns
        # Glue and Scheduler
        self.databases: dict[str, dict] = {}
        self.groups: dict[str, dict] = {}
        self.deleting_polls = 2               # GetScheduleGroup answers DELETING so many times

    # --- plumbing ---

    def client_for(self, service: str, region: str) -> Client:
        assert region == REGION
        return Client(self, service)

    def fail(self, operation: str, nth: int = 1, after: bool = False, times: int | None = 1,
             code: str = "InternalServerException", message: str = "made to fail", error: BaseException | None = None,
             when=lambda parameters: True) -> None:
        """The nth matching call fails, and the ones after it until `times` have failed (None: all of them).

        The operation "*" matches every call.
        """
        self.faults.append({"operation": operation, "skip": nth - 1, "after": after, "left": times,
                            "error": error or FakeError(code, message, operation), "when": when})

    def call(self, service: str, operation: str, parameters: dict):
        self.calls.append((service, operation, copy.deepcopy(parameters)))
        self._advance_queries()
        fault = self._fault(operation, parameters)
        if fault and not fault["after"]:
            raise fault["error"]
        try:
            answer = getattr(self, f"_{service}_{operation}")(**parameters)
        except FakeError as error:
            if not fault:
                details = error.response["Error"]
                raise FakeError(details["Code"], details["Message"], operation) from None
        if fault:  # whatever the answer was, it did not arrive
            raise fault["error"]
        self.answers.append((service, operation, copy.deepcopy(answer) or {}))
        return copy.deepcopy(answer) or {}

    def _fault(self, operation: str, parameters: dict) -> dict | None:
        for fault in self.faults:
            if fault["operation"] not in (operation, "*") or fault["left"] == 0 or not fault["when"](parameters):
                continue
            if fault["skip"]:
                fault["skip"] -= 1
                continue
            if fault["left"] is not None:
                fault["left"] -= 1
            return fault
        return None

    def operations(self) -> list[str]:
        return [operation for _, operation, _ in self.calls]

    def what_is_left(self) -> list[str]:
        """Everything in the account except the workgroup `primary`, which is not modelled."""
        tables = [f"table {name}" for database in self.databases.values() for name in database["tables"]]
        running = [f"query {query['sql'][:30]}" for query in self.queries.values() if query["state"] == "RUNNING"]
        return [*self.buckets, *self.workgroups, *self.databases, *tables, *self.groups, *running]

    # --- s3 ---

    def add_bucket(self, name: str, tags: dict | None = None, keys=(), owner: str | None = None) -> dict:
        self.buckets[name] = {"owner": owner or self.account, "tags": tags or {}, "versions": [], "uploads": {}}
        for key in keys:
            self.add_version(name, key, b"x")
        return self.buckets[name]

    def add_version(self, bucket: str, key: str, body: bytes, version: str = "null", marker: bool = False) -> None:
        versions = self.buckets[bucket]["versions"]
        if version == "null":  # no versioning: a write replaces the object
            versions[:] = [item for item in versions if item["Key"] != key]
        versions.append({"Key": key, "VersionId": version, "Body": body, "marker": marker})

    def _bucket(self, name: str, owner: str | None, head: bool = False) -> dict:
        if name not in self.buckets:
            raise FakeError("404" if head else "NoSuchBucket", "Not Found")
        if self.buckets[name]["owner"] != (owner or self.account):
            raise FakeError("403" if head else "AccessDenied", "Forbidden")
        return self.buckets[name]

    def _s3_CreateBucket(self, Bucket, CreateBucketConfiguration):
        assert CreateBucketConfiguration == {"LocationConstraint": REGION}
        if self.name_blocked:
            self.name_blocked -= 1
            raise FakeError("OperationAborted", "A conflicting conditional operation is currently in progress")
        if Bucket in self.buckets:
            ours = self.buckets[Bucket]["owner"] == self.account
            raise FakeError("BucketAlreadyOwnedByYou" if ours else "BucketAlreadyExists", "the name is taken")
        self.add_bucket(Bucket)
        return {"Location": f"http://{Bucket}.s3.amazonaws.com/"}

    def _s3_HeadBucket(self, Bucket, ExpectedBucketOwner=None):
        self._bucket(Bucket, ExpectedBucketOwner, head=True)

    def _s3_PutPublicAccessBlock(self, Bucket, PublicAccessBlockConfiguration, ExpectedBucketOwner=None):
        self._bucket(Bucket, ExpectedBucketOwner)["private"] = all(PublicAccessBlockConfiguration.values())

    def _s3_PutBucketTagging(self, Bucket, Tagging, ExpectedBucketOwner=None):
        bucket = self._bucket(Bucket, ExpectedBucketOwner)
        bucket["tags"] = {tag["Key"]: tag["Value"] for tag in Tagging["TagSet"]}

    def _s3_GetBucketTagging(self, Bucket, ExpectedBucketOwner=None):
        tags = self._bucket(Bucket, ExpectedBucketOwner)["tags"]
        if not tags:
            raise FakeError("NoSuchTagSet", "The TagSet does not exist")
        return {"TagSet": [{"Key": key, "Value": value} for key, value in tags.items()]}

    def _s3_PutObject(self, Bucket, Key, Body, ContentType=None, IfNoneMatch=None, ExpectedBucketOwner=None):
        bucket = self._bucket(Bucket, ExpectedBucketOwner)
        if IfNoneMatch == "*" and any(item["Key"] == Key for item in bucket["versions"]):
            raise FakeError("PreconditionFailed", "At least one of the pre-conditions you specified did not hold")
        self.add_version(Bucket, Key, Body)

    def _s3_ListObjectVersions(self, Bucket, ExpectedBucketOwner=None):
        versions = self._bucket(Bucket, ExpectedBucketOwner)["versions"]
        answer = {"IsTruncated": len(versions) > self.page}
        for item in versions[:self.page]:
            kind = "DeleteMarkers" if item["marker"] else "Versions"
            answer.setdefault(kind, []).append({"Key": item["Key"], "VersionId": item["VersionId"]})
        return answer

    def _s3_DeleteObjects(self, Bucket, Delete, ExpectedBucketOwner=None):
        bucket = self._bucket(Bucket, ExpectedBucketOwner)
        assert 0 < len(Delete["Objects"]) <= 1000
        errors = []
        for wanted in Delete["Objects"]:
            if wanted["Key"] in self.locked_keys:
                errors.append({"Key": wanted["Key"], "Code": "AccessDenied", "Message": "Access Denied"})
                continue
            bucket["versions"] = [item for item in bucket["versions"]
                                  if (item["Key"], item["VersionId"]) != (wanted["Key"], wanted["VersionId"])]
        return {"Errors": errors} if errors else {}

    def _s3_ListMultipartUploads(self, Bucket, ExpectedBucketOwner=None):
        uploads = self._bucket(Bucket, ExpectedBucketOwner)["uploads"]
        return {"Uploads": [{"UploadId": key, "Key": value} for key, value in uploads.items()]} if uploads else {}

    def _s3_AbortMultipartUpload(self, Bucket, Key, UploadId, ExpectedBucketOwner=None):
        if self._bucket(Bucket, ExpectedBucketOwner)["uploads"].pop(UploadId, None) is None:
            raise FakeError("NoSuchUpload", "The specified upload does not exist")

    def _s3_DeleteBucket(self, Bucket, ExpectedBucketOwner=None):
        bucket = self._bucket(Bucket, ExpectedBucketOwner)
        if bucket["versions"] or bucket["uploads"]:  # Assumed: an open upload blocks it like an object
            raise FakeError("BucketNotEmpty", "The bucket you tried to delete is not empty")
        del self.buckets[Bucket]

    # --- athena: workgroups ---

    def _workgroup(self, name: str) -> dict:
        if name not in self.workgroups:
            raise FakeError("InvalidRequestException", f"WorkGroup {name} is not found.")
        return self.workgroups[name]

    def _athena_CreateWorkGroup(self, Name, Configuration, Tags=(), Description=""):
        if Name in self.workgroups:
            raise FakeError("InvalidRequestException", "WorkGroup is already created")
        managed = Configuration.get("ManagedQueryResultsConfiguration", {}).get("Enabled", False)
        assert managed != ("ResultConfiguration" in Configuration), "one place for results, not two and not none"
        assert Configuration["BytesScannedCutoffPerQuery"] >= 10_000_000
        self.workgroups[Name] = {"config": Configuration, "tags": {tag["Key"]: tag["Value"] for tag in Tags}}

    def _athena_GetWorkGroup(self, WorkGroup):
        config = copy.deepcopy(self._workgroup(WorkGroup)["config"])
        engine = config.setdefault("EngineVersion", {})
        engine["EffectiveEngineVersion"] = engine.get("SelectedEngineVersion", "Athena engine version 3")
        return {"WorkGroup": {"Name": WorkGroup, "State": "ENABLED", "Configuration": config}}

    def _athena_ListTagsForResource(self, ResourceARN):
        prefix = f"arn:aws:athena:{REGION}:{self.account}:workgroup/"
        assert ResourceARN.startswith(prefix)
        tags = self._workgroup(ResourceARN.removeprefix(prefix))["tags"]
        return {"Tags": [{"Key": key, "Value": value} for key, value in tags.items()]}

    def _athena_DeleteWorkGroup(self, WorkGroup, RecursiveDeleteOption=False):
        self._workgroup(WorkGroup)
        if not RecursiveDeleteOption and any(q["workgroup"] == WorkGroup for q in self.queries.values()):
            raise FakeError("InvalidRequestException", f"WorkGroup {WorkGroup} is not empty")
        # Assumed: a query that still runs goes on, so the probe has to stop it first.
        del self.workgroups[WorkGroup]

    # --- athena: queries ---

    def _athena_StartQueryExecution(self, QueryString, WorkGroup, ExecutionParameters=()):
        self._workgroup(WorkGroup)
        assert not QueryString.rstrip().endswith(";"), "no semicolon at the end"
        query_id = f"00000000-0000-4000-8000-{next(self.ids):012d}"
        self.queries[query_id] = {
            "sql": " ".join(QueryString.split()), "parameters": list(ExecutionParameters), "workgroup": WorkGroup,
            "state": "RUNNING", "age": 0, "reason": None, "scanned": 0, "rows": None, "changed": None,
        }
        return {"QueryExecutionId": query_id}

    def _advance_queries(self) -> None:
        """A query runs beside the other calls and takes effect when it ends, watched or not."""
        for query_id, query in self.queries.items():
            if query["state"] == "RUNNING":
                query["age"] += 1
                if query["age"] >= TICKS and not query["sql"].startswith(tuple(self.endless)):
                    self._end(query_id, query)

    def _end(self, query_id: str, query: dict) -> None:
        for start, reason in self.broken.items():
            if query["sql"].startswith(start):
                query.update(state="FAILED", reason=reason)
                return
        try:
            query["state"] = "SUCCEEDED"
            self._execute(query)
        except FakeError as error:
            query.update(state="FAILED", reason=error.response["Error"]["Message"])
        location = self.workgroups.get(query["workgroup"], {}).get("config", {}).get("ResultConfiguration")
        if location and query["state"] == "SUCCEEDED":
            bucket, _, prefix = location["OutputLocation"].removeprefix("s3://").partition("/")
            if bucket in self.buckets:
                self.add_version(bucket, f"{prefix}{query_id}.csv", b"result")

    def _execution(self, query_id: str) -> dict:
        if query_id not in self.queries:
            raise FakeError("InvalidRequestException", f"QueryExecution {query_id} was not found")
        query = self.queries[query_id]
        status = {"State": query["state"]}
        if query["reason"]:
            status["StateChangeReason"] = query["reason"]
        return {"QueryExecutionId": query_id, "Query": query["sql"], "WorkGroup": query["workgroup"], "Status": status,
                "Statistics": {"DataScannedInBytes": query["scanned"]}}

    def _athena_GetQueryExecution(self, QueryExecutionId):
        return {"QueryExecution": self._execution(QueryExecutionId)}

    def _athena_BatchGetQueryExecution(self, QueryExecutionIds):
        assert 0 < len(QueryExecutionIds) <= 50
        return {"QueryExecutions": [self._execution(query_id) for query_id in QueryExecutionIds]}

    def _athena_ListQueryExecutions(self, WorkGroup, MaxResults=50, NextToken="0"):
        # Assumed: a query is listed as soon as it has started.
        self._workgroup(WorkGroup)
        ids = [query_id for query_id, query in self.queries.items() if query["workgroup"] == WorkGroup]
        start = int(NextToken)
        page = ids[start:start + MaxResults]
        answer = {"QueryExecutionIds": page} if page else {}  # the service model allows no empty list
        if len(ids) > start + MaxResults:
            answer["NextToken"] = str(start + MaxResults)
        return answer

    def _athena_StopQueryExecution(self, QueryExecutionId):
        self._execution(QueryExecutionId)
        query = self.queries[QueryExecutionId]
        if query["state"] == "RUNNING":
            query.update(state="CANCELLED", reason="Query was cancelled by the user")

    def _athena_GetQueryResults(self, QueryExecutionId):
        self._execution(QueryExecutionId)
        query = self.queries[QueryExecutionId]
        if query["state"] != "SUCCEEDED":
            raise FakeError("InvalidRequestException", f"Query has not yet finished. Current state: {query['state']}")
        rows = query["rows"] or []
        cells = [list(rows[0])] + [list(row.values()) for row in rows] if rows else []
        if query["rows"] == []:
            cells = [["event_id"]]  # only the names of the columns
        data = [{"Data": [{} if value is None else {"VarCharValue": str(value)} for value in row]} for row in cells]
        answer = {"ResultSet": {"Rows": data}}
        if query["changed"] is not None:  # Assumed: MERGE fills UpdateCount like INSERT INTO
            answer["UpdateCount"] = query["changed"]
        return answer

    # --- athena: the statements ---

    def _execute(self, query: dict) -> None:
        sql = query["sql"]
        for pattern, action in (
            (r"SELECT 1 AS one$", self._run_one),
            (r"CREATE EXTERNAL TABLE (\w+)\.(\w+) ", self._run_create_external),
            (r"CREATE TABLE (\w+)\.(\w+) WITH \(", self._run_create_iceberg),
            (r"DROP TABLE IF EXISTS (\w+)\.(\w+)$", self._run_drop),
            (r"MERGE INTO (\w+)\.(\w+) t USING \((.+)\) s ON t\.event_id = s\.event_id WHEN NOT MATCHED",
             self._run_merge),
            (r"OPTIMIZE (\w+)\.(\w+) REWRITE DATA USING BIN_PACK$", self._run_table_care),
            (r"VACUUM (\w+)\.(\w+)$", self._run_table_care),
            (r'SELECT snapshot_id FROM "(\w+)"\."(\w+)\$snapshots" ORDER BY committed_at$', self._run_snapshots),
            (r"SELECT count\(\*\) AS n FROM (\w+)\.(\w+)(?: FOR VERSION AS OF (\d+))?$", self._run_count),
            (r"SELECT count\(\*\) AS n, count\(event_id\) AS with_id FROM (\w+)\.(\w+) WHERE source = '(\w+)' AND "
             r"dt = '([\d-]+)'(?: AND \"\$path\" LIKE '%/batch=(\w+)/%')?$", self._run_broken_line),
            (r"SELECT event_id FROM (\w+)\.(\w+) WHERE event_id = \?$", self._run_parameter),
            (r"SELECT max\(payload\) AS last_payload FROM (\w+)\.(\w+)$", self._run_big),
            (r"SELECT event_id, payload, .+ FROM (\w+)\.(\w+) WHERE source = '(\w+)' AND dt = '([\d-]+)'",
             self._run_payload),
        ):
            match = re.match(pattern, sql)
            if match:
                action(query, *match.groups())
                return
        raise FakeError("SyntaxError", f"line 1:1: the fake does not know this statement: {sql[:60]}")

    def _table(self, database: str, table: str) -> dict:
        found = self.databases.get(database, {"tables": {}})["tables"].get(table)
        if found is None:
            raise FakeError("TableNotFound", f"TABLE_NOT_FOUND: Table '{database}.{table}' does not exist")
        return found

    def _add_table(self, database: str, table: str, value: dict) -> None:
        if database not in self.databases:
            raise FakeError("SchemaNotFound", f"SCHEMA_NOT_FOUND: Schema {database} does not exist")
        if table in self.databases[database]["tables"]:
            raise FakeError("AlreadyExists", f"TABLE_ALREADY_EXISTS: {database}.{table}")
        self.databases[database]["tables"][table] = value

    def _write(self, location: str, name: str) -> None:
        bucket, _, prefix = location.removeprefix("s3://").partition("/")
        if bucket not in self.buckets:
            raise FakeError("NoSuchBucket", f"cannot write to {location}")
        self.add_version(bucket, prefix + name, b"data")

    def _run_one(self, query):
        query["rows"] = [{"one": "1"}]

    def _run_create_external(self, query, database, table):
        sql = query["sql"]
        self._add_table(database, table, {
            "location": re.search(r"LOCATION '([^']+)'", sql)[1], "serde": re.search(r"SERDE '([^']+)'", sql)[1],
            "properties": dict(re.findall(r"'([\w.]+)' = '([^']*)'", sql)),
        })

    def _run_create_iceberg(self, query, database, table):
        sql = query["sql"]
        for part in ("table_type = 'ICEBERG'", "is_external = false", "format = 'PARQUET'", "AS timestamp(6))",
                     "partitioning = ARRAY['day(occurred_at)']"):
            assert part in sql, part
        source = re.search(r" FROM (\w+)\.(\w+) WHERE source = '(\w+)' AND dt = '([\d-]+)'$", sql)
        if source:
            rows = [event["event_id"] for event, _, _ in self._events(*source.groups())]
        else:
            rows = re.findall(r"\('(\w+)', 'probe', '[^']+'\)", sql)
        location = re.search(r"location = '([^']+)'", sql)[1]
        self._add_table(database, table, {"location": location, "properties": {"table_type": "ICEBERG"},
                                          "snapshots": [(self._snapshot_id(), rows)]})
        self._write(location, "data/part-0.parquet")
        self._write(location, "metadata/00000.metadata.json")
        query["changed"] = len(rows)

    def _snapshot_id(self) -> int:
        return 4_000_000_000_000_000_000 + next(self.ids)

    def _run_drop(self, query, database, table):
        found = self.databases.get(database, {"tables": {}})["tables"].pop(table, None)
        if found and "snapshots" in found:
            bucket, _, prefix = found["location"].removeprefix("s3://").partition("/")
            versions = self.buckets.get(bucket, {}).get("versions", [])
            versions[:] = [item for item in versions if not item["Key"].startswith(prefix)]

    def _run_merge(self, query, database, table, source):
        found = self._table(database, table)
        rows = found["snapshots"][-1][1]
        new = [event_id for event_id in re.findall(r"SELECT '(\w+)' AS event_id", source) if event_id not in rows]
        query["changed"] = len(new)
        if new:  # Assumed: a MERGE that changes nothing writes no snapshot
            found["snapshots"].append((self._snapshot_id(), rows + new))
            self._write(found["location"], f"data/part-{next(self.ids)}.parquet")

    def _run_table_care(self, query, database, table):
        self._table(database, table)

    def _run_snapshots(self, query, database, table):
        query["rows"] = [{"snapshot_id": number} for number, _ in self._table(database, table)["snapshots"]]

    def _run_count(self, query, database, table, version):
        snapshots = self._table(database, table)["snapshots"]
        rows = dict(snapshots)[int(version)] if version else snapshots[-1][1]
        query["rows"] = [{"n": len(rows)}]

    def _run_broken_line(self, query, database, table, source, day, batch):
        """Assumed: one broken line stops every query that reads its file, unless the SerDe ignores it."""
        found = self._table(database, table)
        bucket, _, prefix = found["location"].removeprefix("s3://").partition("/")
        start = f"{prefix}source={source}/dt={day}/batch={batch or ''}"
        ids = []
        for item in self.buckets[bucket]["versions"]:
            for line in item["Body"].decode().splitlines() if item["Key"].startswith(start) else ():
                try:
                    ids.append(json.loads(line)["event_id"])
                except ValueError:
                    if found["properties"].get("ignore.malformed.json") != "true" or self.strict_serde:
                        raise FakeError("HIVE_CURSOR_ERROR", "HIVE_CURSOR_ERROR: Row is not a valid JSON Object")
                    ids.append(None)
        query["rows"] = [{"n": len(ids), "with_id": len([i for i in ids if i])}]

    def _run_parameter(self, query, database, table):
        [wanted] = query["parameters"]
        assert re.fullmatch(r"'\w+'", wanted), "a text parameter needs its own quotes"
        rows = self._table(database, table)["snapshots"][-1][1]
        query["rows"] = [{"event_id": row} for row in rows if row == wanted.strip("'")]

    def _run_big(self, query, database, table):
        limit = self.workgroups[query["workgroup"]]["config"]["BytesScannedCutoffPerQuery"]
        bucket, _, prefix = self._table(database, table)["location"].removeprefix("s3://").partition("/")
        size = sum(len(item["Body"]) for item in self.buckets[bucket]["versions"] if item["Key"].startswith(prefix))
        query.update(scanned=size, rows=[{"last_payload": "x"}])
        if size > limit and self.scan_limit_works:  # Assumed: the wording
            query.update(state="CANCELLED", scanned=limit + 1, rows=None, reason="Bytes scanned limit was exceeded")

    def _run_payload(self, query, database, table, source, day):
        serde = "hcatalog" if "hcatalog" in self._table(database, table)["serde"] else "openx"
        rows = []
        for event, raw, key in self._events(database, table, source, day):
            payload = None if raw is None else self.payload_text[serde](raw)
            try:
                value = json.loads(payload)
            except (TypeError, ValueError):
                value = None
            value = value if isinstance(value, dict) else {}
            batch = re.search(r"LIKE '%(/batch=\w+/)%'", query["sql"])[1]
            rows.append({
                "event_id": event["event_id"], "payload": payload, "b_key": value.get("b_key"),
                "nested_k0": value.get("nested", {}).get("k", [None])[0], "text_value": value.get("text"),
                "path_ok": "true" if batch in key else "false",
            })
        query["rows"] = sorted(rows, key=lambda row: row["event_id"])
        query["scanned"] = 600 if rows else 0

    def _events(self, database, table, source, day):
        """(event, text of its payload or None, key) of one partition. Outside the projection: nothing, no error."""
        found = self._table(database, table)
        properties = found["properties"]
        if source not in properties["projection.source.values"].split(","):
            return []
        if day < properties["projection.dt.range"].split(",")[0]:
            return []
        bucket, _, prefix = found["location"].removeprefix("s3://").partition("/")
        events = []
        for item in self.buckets[bucket]["versions"]:
            if item["Key"].startswith(f"{prefix}source={source}/dt={day}/"):
                for line in item["Body"].decode("utf-8").splitlines():
                    event = json.loads(line)
                    raw = line.split('"payload":', 1)[1][:-1] if event.get("payload") is not None else None
                    events.append((event, raw, item["Key"]))
        return events

    # --- glue ---

    def add_database(self, name: str, parameters: dict | None = None, tables=()) -> None:
        self.databases[name] = {"parameters": parameters or {}, "tables": {
            table: {"location": "s3://gone/", "properties": {}} for table in tables}}

    def _database(self, name: str) -> dict:
        if name not in self.databases:
            raise FakeError("EntityNotFoundException", f"Database {name} not found.")
        return self.databases[name]

    def _glue_CreateDatabase(self, DatabaseInput):
        if DatabaseInput["Name"] in self.databases:
            raise FakeError("AlreadyExistsException", "Database already exists.")
        self.add_database(DatabaseInput["Name"], DatabaseInput.get("Parameters"))

    def _glue_GetDatabase(self, Name):
        return {"Database": {"Name": Name, "Parameters": self._database(Name)["parameters"]}}

    def _glue_DeleteDatabase(self, Name):
        self._database(Name)
        del self.databases[Name]

    def _glue_GetTable(self, DatabaseName, Name):
        table = self._database(DatabaseName)["tables"].get(Name)
        if table is None:
            raise FakeError("EntityNotFoundException", f"Entity Not Found: Table {Name} not found.")
        return {"Table": {"Name": Name, "StorageDescriptor": {"Location": table["location"]},
                          "Parameters": table["properties"]}}

    def _glue_DeleteTable(self, DatabaseName, Name):
        if self._database(DatabaseName)["tables"].pop(Name, None) is None:
            raise FakeError("EntityNotFoundException", f"Table {Name} not found.")

    # --- scheduler ---

    def add_group(self, name: str, tags: dict | None = None, state: str = "ACTIVE") -> None:
        self.groups[name] = {"tags": tags or {}, "state": state, "polls": self.deleting_polls}

    def _group(self, name: str) -> dict:
        if name not in self.groups:
            raise FakeError("ResourceNotFoundException", f"Schedule group {name} does not exist.")
        return self.groups[name]

    def _scheduler_CreateScheduleGroup(self, Name, Tags=()):
        if Name in self.groups:
            raise FakeError("ConflictException", f"Schedule group {Name} already exists.")
        self.add_group(Name, {tag["Key"]: tag["Value"] for tag in Tags})
        return {"ScheduleGroupArn": self._group_arn(Name)}

    def _group_arn(self, name: str) -> str:
        return f"arn:aws:scheduler:{REGION}:{self.account}:schedule-group/{name}"

    def _scheduler_GetScheduleGroup(self, Name):
        group = self._group(Name)
        if group["state"] == "DELETING":
            if group["polls"] == 0:
                del self.groups[Name]
                return self._group(Name)
            group["polls"] -= 1
        return {"Name": Name, "Arn": self._group_arn(Name), "State": group["state"]}

    def _scheduler_ListTagsForResource(self, ResourceArn):
        tags = self._group(ResourceArn.rsplit("/", 1)[-1])["tags"]
        return {"Tags": [{"Key": key, "Value": value} for key, value in tags.items()]}

    def _scheduler_DeleteScheduleGroup(self, Name):
        group = self._group(Name)
        if group["state"] == "DELETING":  # Assumed: a second delete is a conflict
            raise FakeError("ConflictException", f"Schedule group {Name} is being deleted.")
        group["state"] = "DELETING"
