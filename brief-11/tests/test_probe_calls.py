"""Reading the five probe.yaml files and making one call. Fake clients only: no AWS, no network."""

from __future__ import annotations

import copy
import io
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tools import probe_calls, probe_safety
from tools.probe_calls import Call, ProbeFileError, load_calls, run_call

ROOT = Path(__file__).resolve().parents[2]
ACCOUNT = "111122223333"  # the example account of the AWS documentation
NOW = datetime(2026, 12, 23, 10, 0, 0, tzinfo=UTC)
FOREIGN = "someone-elses-project"
MODEL_TEXT = "the text of the model"


def arn(service: str, rest: str) -> str:
    return f"arn:aws:{service}:eu-north-1:{ACCOUNT}:{rest}"


def table(database: str, name: str, location: str, columns: list[str], **parameters) -> dict:
    return {
        "Name": name,
        "DatabaseName": database,
        "TableType": "EXTERNAL_TABLE",
        "CreatedBy": arn("sts", "assumed-role/some-role/someone"),
        "CatalogId": ACCOUNT,
        "StorageDescriptor": {"Columns": [{"Name": c, "Type": "string"} for c in columns], "Location": location},
        "PartitionKeys": [],
        "Parameters": parameters,
    }


RAW_EVENTS = table(
    "rl_raw", "events", f"s3://rl-data-raw-{ACCOUNT}-eu-north-1/incoming/", ["event_id", "payload"],
    **{"projection.enabled": "true"},
)
OPS_BATCHES = table(
    "rl_ops", "ops_batches", f"s3://rl-data-lake-{ACCOUNT}-eu-north-1/tables/rl_ops/ops_batches", ["batch_id"],
    table_type="ICEBERG",
)

# One made-up good answer for each operation, with the private fields that the real one has.
ANSWERS = {
    ("athena", "GetWorkGroup"): {
        "WorkGroup": {
            "Name": "primary",
            "State": "ENABLED",
            "Configuration": {
                "ResultConfiguration": {"OutputLocation": f"s3://{FOREIGN}-{ACCOUNT}/results/"},
                "ManagedQueryResultsConfiguration": {"Enabled": True},
                "EnforceWorkGroupConfiguration": True,
                "BytesScannedCutoffPerQuery": 100000000,
                "EngineVersion": {
                    "SelectedEngineVersion": "AUTO", "EffectiveEngineVersion": "Athena engine version 3",
                },
            },
        }
    },
    ("athena", "ListEngineVersions"): {  # as AWS answered on 2026-12-23: no effective version in this list
        "EngineVersions": [
            {"SelectedEngineVersion": "Apache Spark version 3.5"},
            {"SelectedEngineVersion": "AUTO"},
            {"SelectedEngineVersion": "Athena engine version 3"},
        ]
    },
    ("athena", "ListWorkGroups"): {"WorkGroups": [{"Name": "primary"}, {"Name": FOREIGN}, {"Name": "rl-data-etl"}]},
    ("bedrock", "GetFoundationModel"): {
        "modelDetails": {
            "modelArn": "arn:aws:bedrock:eu-north-1::foundation-model/amazon.nova-lite-v1:0",
            "modelId": "amazon.nova-lite-v1:0",
            "inferenceTypesSupported": ["ON_DEMAND"],
            "modelLifecycle": {"status": "ACTIVE"},
        }
    },
    ("bedrock-agent", "ListKnowledgeBases"): {"knowledgeBaseSummaries": [{"knowledgeBaseId": "X", "name": FOREIGN}]},
    ("bedrock-agentcore-control", "ListGateways"): {"items": [{"gatewayId": f"{FOREIGN}-x", "name": FOREIGN}]},
    ("bedrock-agentcore-control", "ListPolicyEngines"): {
        "policyEngines": [
            {"name": FOREIGN, "policyEngineArn": arn("bedrock-agentcore", "policy-engine/x")},
            {"name": "rl_data_tools", "policyEngineArn": arn("bedrock-agentcore", "policy-engine/y")},
        ]
    },
    ("bedrock-runtime", "Converse"): {
        "output": {"message": {"role": "assistant", "content": [{"text": MODEL_TEXT}]}},
        "stopReason": "end_turn",
        "usage": {"inputTokens": 7, "outputTokens": 2, "totalTokens": 9},
    },
    ("bedrock-runtime", "InvokeModel"): {
        "contentType": "application/json",
        "body": json.dumps({"embedding": [0.0625] * 512, "inputTextTokenCount": 4}).encode(),
    },
    ("dynamodb", "DescribeTable"): {
        "Table": {
            "TableName": "rl-data-agent-budget",
            "TableStatus": "ACTIVE",
            "TableArn": arn("dynamodb", "table/rl-data-agent-budget"),
            "KeySchema": [{"AttributeName": "pk", "KeyType": "HASH"}],
        }
    },
    ("dynamodb", "ListTables"): {"TableNames": [FOREIGN, "rl-data-locks"]},
    ("events", "ListRules"): {"Rules": [{"Name": "rl-data-ingest", "Arn": arn("events", "rule/rl-data-ingest")}]},
    ("freetier", "GetAccountPlanState"): {
        "accountId": ACCOUNT,
        "accountPlanType": "FREE",
        "accountPlanStatus": "ACTIVE",
        "accountPlanRemainingCredits": {"amount": 87.65, "unit": "USD"},
        "accountPlanExpirationDate": datetime(2027, 5, 9, tzinfo=UTC),
    },
    ("glue", "GetDatabases"): {
        "DatabaseList": [{"Name": "default", "CatalogId": ACCOUNT}, {"Name": FOREIGN}, {"Name": "rl_raw"}]
    },
    ("glue", "GetTable"): {"Table": RAW_EVENTS},
    ("glue", "GetTables"): {"TableList": [OPS_BATCHES]},
    ("iam", "ListOpenIDConnectProviders"): {
        "OpenIDConnectProviderList": [
            {"Arn": f"arn:aws:iam::{ACCOUNT}:oidc-provider/token.actions.githubusercontent.com"},
            {"Arn": f"arn:aws:iam::{ACCOUNT}:oidc-provider/{FOREIGN}.example.com"},
        ]
    },
    ("lambda", "GetAccountSettings"): {
        "AccountLimit": {"ConcurrentExecutions": 400}, "AccountUsage": {"FunctionCount": 31},
    },
    ("s3", "HeadBucket"): {"BucketRegion": "eu-north-1"},
    ("s3vectors", "ListVectorBuckets"): {
        "vectorBuckets": [{
            "vectorBucketName": f"rl-data-kb-{ACCOUNT}-eu-north-1", "vectorBucketArn": arn("s3vectors", "bucket/x"),
        }]
    },
    ("scheduler", "ListSchedules"): {"Schedules": [{"Name": FOREIGN, "Arn": arn("scheduler", "schedule/default/x")}]},
    ("service-quotas", "ListServiceQuotas"): {
        "Quotas": [
            {"QuotaName": "Active DDL queries", "Value": 20.0, "QuotaArn": arn("servicequotas", "athena/x")},
            {"QuotaName": "Active DML queries", "Value": 25.0, "QuotaArn": arn("servicequotas", "athena/y")},
        ]
    },
    ("ssm", "DescribeParameters"): {
        "Parameters": [{"Name": "/rl/data/kb/enabled", "LastModifiedUser": arn("sts", "assumed-role/r/someone")}]
    },
    ("ssm", "GetParameter"): {
        "Parameter": {
            "Name": "/rl/data/agent/enabled", "Value": "true", "ARN": arn("ssm", "parameter/rl/data/agent/enabled"),
        }
    },
    ("stepfunctions", "ListStateMachines"): {
        "stateMachines": [{"name": FOREIGN, "stateMachineArn": arn("states", f"stateMachine:{FOREIGN}")}]
    },
    ("stepfunctions", "ValidateStateMachineDefinition"): {"result": "OK", "diagnostics": []},
}


class FakeClient:
    """Answers any method with the next prepared answer and records the requests."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.requests = []

    def __getattr__(self, method):
        def request(**parameters):
            self.requests.append((method, parameters))
            answer = self.answers.pop(0)
            if isinstance(answer, BaseException):
                raise answer
            return answer

        return request


class FakeClientError(Exception):
    def __init__(self, code, message, status):
        super().__init__(message)
        self.response = {"Error": {"Code": code, "Message": message}, "ResponseMetadata": {"HTTPStatusCode": status}}


def answer_for(service: str, operation: str) -> dict:
    answer = copy.deepcopy(ANSWERS[service, operation])
    if "body" in answer:
        answer["body"] = io.BytesIO(answer["body"])  # boto3 gives a stream
    return {**answer, "ResponseMetadata": {"RequestId": "not-to-be-saved", "HTTPStatusCode": 200}}


def make(service="athena", operation="ListWorkGroups", parameters=None, expect=None) -> Call:
    return Call(
        ids=("brief-11/x",), service=service, operation=operation, parameters=parameters or {},
        region=probe_calls.REGION, when="start", read_only=True, costs=False, decides=("",), good="",
        expect=expect or {},
    )


def run(call: Call, client: FakeClient, account: str | None = ACCOUNT) -> dict:
    times = iter([5.0, 5.4])
    masker = probe_safety.Masker(account)
    return run_call(call, lambda service, region: client, masker, account, lambda: NOW, lambda: next(times))


def facts_of(service: str, operation: str) -> dict:
    return run(make(service, operation), FakeClient(answer_for(service, operation)))["facts"]


# --- The five real files -----------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def real_calls() -> list[Call]:
    return load_calls(ROOT)


def test_every_real_call_has_a_facts_function(real_calls):
    assert {(call.service, call.operation) for call in real_calls} <= set(probe_calls.FACTS)
    assert set(ANSWERS) == set(probe_calls.FACTS)


def test_brief_11_asks_for_its_calls_of_the_design(real_calls):
    names = [i for call in real_calls for i in call.ids if i.startswith("brief-11/")]
    assert names == [
        "brief-11/plan-state", "brief-11/athena-engine-versions", "brief-11/athena-workgroups",
        "brief-11/athena-quotas", "brief-11/glue-databases", "brief-11/state-bucket",
        "brief-11/github-oidc-provider", "brief-11/step-functions", "brief-11/step-functions-validate",
        "brief-11/scheduler",
    ]


def test_equal_calls_of_several_briefs_run_once(real_calls):
    by_first_id = {call.ids[0]: call.ids for call in real_calls}
    assert by_first_id["brief-11/athena-workgroups"][1:] == ("brief-12/athena-workgroups", "brief-14/athena-workgroups")
    assert by_first_id["brief-11/step-functions"][1:] == ("brief-12/step-functions", "brief-15/step-functions")
    assert by_first_id["brief-11/step-functions-validate"][1:] == ("brief-12/step-functions-validate",)
    assert by_first_id["brief-11/scheduler"][1:] == ("brief-12/scheduler",)
    assert by_first_id["brief-11/glue-databases"][1:] == ("brief-14/glue-databases",)


def test_only_the_two_model_calls_need_a_yes(real_calls):
    asked = {call.operation for call in real_calls if call.costs or not call.read_only}
    assert asked == {"Converse", "InvokeModel"}


def test_every_real_call_passes_with_a_good_answer_and_saves_nothing_private(real_calls):
    for call in real_calls:
        result = run(call, FakeClient(answer_for(call.service, call.operation)))
        assert result["ok"], result
        assert result["facts"], result
        text = json.dumps(result)
        assert probe_safety.find_private(text, ACCOUNT) == []
        for private in (FOREIGN, MODEL_TEXT, "87.65", "0.0625", "someone", "not-to-be-saved", "Credits"):
            assert private not in text, call.operation


def test_real_calls_fit_the_service_models_of_botocore(real_calls):
    """Service, operation, parameters, boto3 method name, page tokens and the fields of the made-up answers."""
    pytest.importorskip("botocore")
    from botocore import xform_name
    from botocore.loaders import Loader
    from botocore.model import ServiceModel
    from botocore.validate import ParamValidator

    # Not through a botocore session: that one opens the AWS config and credentials files of the user.
    loader, models = Loader([Loader.BUILTIN_DATA_PATH], include_default_search_paths=False), {}
    for call in real_calls:
        if call.service not in models:
            description = loader.load_service_model(call.service, "service-2")
            models[call.service] = ServiceModel(description, call.service)
        operation = models[call.service].operation_model(call.operation)
        assert probe_calls._method_name(call.operation) == xform_name(call.operation)
        inputs = operation.input_shape.members if operation.input_shape else {}
        if inputs:
            report = ParamValidator().validate(call.parameters, operation.input_shape)
            assert not report.has_errors(), f"{call.ids[0]}: {report.generate_report()}"
        else:
            assert call.parameters == {}, call.ids[0]
        for field, parameter in probe_calls._PAGE_TOKENS:
            if operation.output_shape and field in operation.output_shape.members:
                assert parameter in inputs, call.ids[0]
        answer = ANSWERS[call.service, call.operation]
        assert unknown_fields(operation.output_shape, answer) == [], call.ids[0]


def unknown_fields(shape, value) -> list[str]:
    if shape.type_name == "structure":
        unknown = [key for key in value if key not in shape.members]
        known = [key for key in value if key in shape.members]
        return unknown + [name for key in known for name in unknown_fields(shape.members[key], value[key])]
    if shape.type_name == "list":
        return [name for item in value for name in unknown_fields(shape.member, item)]
    return []


# --- What is saved -----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("service", "operation", "facts"),
    [
        ("freetier", "GetAccountPlanState", {
            "plan_type": "FREE", "plan_status": "ACTIVE", "plan_end_date": "2027-05-09",
        }),
        ("athena", "GetWorkGroup", {
            "state": "ENABLED", "engine_version": "Athena engine version 3", "settings_enforced": True,
            "scan_limit_bytes": 100000000, "managed_results": True,
        }),
        ("athena", "ListWorkGroups", {"count": 3, "ours": ["rl-data-etl"]}),
        ("dynamodb", "ListTables", {"count": 2, "ours": ["rl-data-locks"]}),
        ("s3vectors", "ListVectorBuckets", {"count": 1, "ours": ["rl-data-kb-<account>-eu-north-1"]}),
        ("service-quotas", "ListServiceQuotas", {"quota_active_ddl": 20, "quota_active_dml": 25}),
        ("iam", "ListOpenIDConnectProviders", {"count": 2, "github_actions": True}),
        ("bedrock-runtime", "Converse", {
            "answered": True, "stop_reason": "end_turn", "input_tokens": 7, "output_tokens": 2,
        }),
        ("bedrock-runtime", "InvokeModel", {"embedding_length": 512, "input_tokens": 4}),
        ("dynamodb", "DescribeTable", {"status": "ACTIVE", "key": ["pk"]}),
        ("glue", "GetTable", {
            "type": "EXTERNAL_TABLE", "iceberg": False, "columns": ["event_id", "payload"], "partition_keys": [],
            "projection_enabled": True, "location_under_tables": False,
        }),
        ("glue", "GetTables", {"count": 1, "tables": {"ops_batches": {
            "type": "EXTERNAL_TABLE", "iceberg": True, "columns": ["batch_id"], "partition_keys": [],
            "projection_enabled": False, "location_under_tables": True,
        }}}),
    ],
)
def test_facts(service, operation, facts):
    assert facts_of(service, operation) == facts


@pytest.mark.parametrize(
    ("location", "under"),
    [
        ("s3://bucket/tables/rl_ops/ops_batches/0a1b/", True),
        ("s3://bucket/tables/rl_ops/ops_batches_old/", False),
        ("s3://bucket/results/tables/rl_ops/ops_batches/", False),
        ("s3://bucket", False),
        ("", False),
    ],
)
def test_a_table_location_becomes_yes_or_no(location, under):
    answer = {"Table": table("rl_ops", "ops_batches", location, [])}
    result = run(make("glue", "GetTable"), FakeClient(answer))
    assert result["facts"]["location_under_tables"] is under


def test_tables_of_a_foreign_database_are_only_counted():
    foreign = table(FOREIGN, "customers", "s3://bucket/x/", ["name"])
    assert run(make("glue", "GetTables"), FakeClient({"TableList": [foreign]}))["facts"] == {"count": 1, "tables": {}}
    assert run(make("glue", "GetTable"), FakeClient({"Table": foreign}))["facts"] == {}


@pytest.mark.parametrize(
    ("value", "facts"),
    [
        ("true", {"true_or_false": True, "value": "true"}),
        ("false", {"true_or_false": True, "value": "false"}),
        ("a secret", {"true_or_false": False}),
        ("True", {"true_or_false": False}),
    ],
)
def test_the_switch_is_saved_only_as_true_or_false(value, facts):
    assert run(make("ssm", "GetParameter"), FakeClient({"Parameter": {"Value": value}}))["facts"] == facts


def test_an_operation_without_a_facts_function_saves_nothing():
    result = run(make("sts", "GetCallerIdentity"), FakeClient({"Account": ACCOUNT}))
    assert (result["ok"], result["facts"]) == (True, {})


def test_an_answer_that_gets_past_the_masking_is_not_written(tmp_path, monkeypatch):
    """The first two nets fail on purpose: the whole answer becomes a fact and nothing is masked."""
    monkeypatch.setitem(probe_calls.FACTS, ("athena", "ListWorkGroups"), lambda response, masker: response)
    monkeypatch.setattr(probe_safety.Masker, "text", lambda self, value: value)
    answer = {"WorkGroups": [{"Name": f"results-{ACCOUNT}"}]}
    result = run(make(), FakeClient(answer))
    assert result["facts"] == answer
    with pytest.raises(probe_safety.UnsafeEvidence) as refused:
        probe_safety.write_evidence(tmp_path, "probe", {"calls": [result]}, ACCOUNT)
    assert ACCOUNT not in str(refused.value)
    assert list(tmp_path.iterdir()) == []


# --- Making a call -----------------------------------------------------------------------------------------


def test_the_record_of_a_call():
    client = FakeClient(answer_for("athena", "ListWorkGroups"))
    assert run(make(), client) == {
        "ids": ["brief-11/x"], "service": "athena", "operation": "ListWorkGroups", "region": "eu-north-1",
        "started_at": "2026-12-23T10:00:00Z", "seconds": 0.4, "ok": True,
        "facts": {"count": 3, "ours": ["rl-data-etl"]},
    }
    assert client.requests == [("list_work_groups", {})]


def test_the_client_is_made_for_the_service_and_region_of_the_call():
    asked = []

    def client_for(service, region):
        asked.append((service, region))
        return FakeClient(answer_for("athena", "ListWorkGroups"))

    run_call(make(), client_for, probe_safety.Masker(None), None, lambda: NOW, lambda: 0.0)
    assert asked == [("athena", "eu-north-1")]


def test_the_account_is_filled_in_when_the_call_runs():
    call = make("s3", "HeadBucket", {"Bucket": "tfstate-${account_id}-eu-north-1"})
    client = FakeClient({})
    assert run(call, client)["ok"]
    assert client.requests == [("head_bucket", {"Bucket": f"tfstate-{ACCOUNT}-eu-north-1"})]
    assert call.parameters == {"Bucket": "tfstate-${account_id}-eu-north-1"}


def test_without_the_account_such_a_call_is_not_made():
    client = FakeClient({})
    result = run(make("s3", "HeadBucket", {"Bucket": "tfstate-${account_id}-eu-north-1"}), client, account=None)
    assert (result["ok"], result["error"]["code"], client.requests) == (False, "ValueError", [])


@pytest.mark.parametrize(
    ("service", "operation", "field", "token", "parameter"),
    [
        ("stepfunctions", "ListStateMachines", "stateMachines", "nextToken", "nextToken"),
        ("athena", "ListWorkGroups", "WorkGroups", "NextToken", "NextToken"),
    ],
)
def test_a_list_call_reads_all_pages(service, operation, field, token, parameter):
    name = "name" if field == "stateMachines" else "Name"
    pages = [{field: [{name: "rl-data-a"}], token: "t1"}, {field: [], token: "t2"}, {field: [{name: "rl-data-b"}]}]
    client = FakeClient(*pages)
    result = run(make(service, operation, {"max": 10}), client)
    assert result["facts"] == {"count": 2, "ours": ["rl-data-a", "rl-data-b"]}
    assert [parameters for _, parameters in client.requests] == [
        {"max": 10}, {"max": 10, parameter: "t1"}, {"max": 10, parameter: "t2"},
    ]


def test_dynamodb_names_its_page_token_differently():
    client = FakeClient({"TableNames": ["a"], "LastEvaluatedTableName": "a"}, {"TableNames": ["rl-data-locks"]})
    assert run(make("dynamodb", "ListTables"), client)["facts"] == {"count": 2, "ours": ["rl-data-locks"]}
    assert client.requests[1] == ("list_tables", {"ExclusiveStartTableName": "a"})


def test_reading_stops_after_twenty_pages_and_says_so():
    page = {"WorkGroups": [{"Name": "x"}], "NextToken": "again"}
    client = FakeClient(*[page] * 30)
    assert run(make(), client)["facts"] == {"count": 20, "ours": [], "more_pages": True}
    assert len(client.requests) == 20
    last = FakeClient(*[page] * 19, {"WorkGroups": []})
    assert run(make(), last)["facts"] == {"count": 19, "ours": []}


def test_an_error_becomes_part_of_the_record():
    message = f"User: {arn('sts', 'assumed-role/r/someone')} is not authorized"
    result = run(make(), FakeClient(FakeClientError("AccessDeniedException", message, 400)))
    assert (result["ok"], result["facts"], result["seconds"]) == (False, {}, 0.4)
    assert result["error"] == {
        "code": "AccessDeniedException", "message": "User: <arn> is not authorized", "http_status": 400,
    }


def test_a_service_that_this_boto3_does_not_know_is_an_error_too():
    def client_for(service, region):
        raise LookupError(f"Unknown service: {service}")

    result = run_call(make(), client_for, probe_safety.Masker(None), None, lambda: NOW, lambda: 0.0)
    assert result["error"]["code"] == "LookupError"


def test_an_unexpected_answer_is_not_quoted():
    result = run(make(), FakeClient({FOREIGN: "x"}))
    assert (result["ok"], result["facts"], result["error"]["code"]) == (False, {}, "UnexpectedAnswer")
    assert FOREIGN not in json.dumps(result)


def test_an_interrupt_is_not_swallowed():
    with pytest.raises(KeyboardInterrupt):
        run(make(), FakeClient(KeyboardInterrupt()))


@pytest.mark.parametrize(
    ("expect", "unmet"),
    [
        ({"count": {"equals": 3}}, None),
        ({"count": {"at_least": 3}, "ours": {"contains": "rl-data-etl"}}, None),
        ({"count": {"at_least": 20}}, ["count: 3, expected at least 20"]),
        ({"ours": {"contains": "rl-data-ci"}}, ['ours: ["rl-data-etl"], expected to contain rl-data-ci']),
        ({"count": {"equals": True}}, ["count: 3, expected true"]),
        ({"quota": {"at_least": 1}}, ["quota: missing, expected at least 1"]),
    ],
)
def test_expectations(expect, unmet):
    result = run(make(expect=expect), FakeClient(answer_for("athena", "ListWorkGroups")))
    assert result.get("unmet") == unmet
    assert result["ok"] is (unmet is None)


# --- Reading the files -------------------------------------------------------------------------------------

ENTRY = """
  - id: one
    service: athena
    operation: ListWorkGroups
    parameters: {}
    read_only: true
    costs: false
    decides: Something.
"""


def write_files(root: Path, **entries: str) -> Path:
    """The five files; `brief_12=...` gives the calls of one of them, the others have none."""
    for brief in probe_calls.BRIEFS:
        calls = entries.get(brief.replace("-", "_"), "") or " []\n"
        (root / brief).mkdir()
        (root / brief / "probe.yaml").write_text(f"version: 1\nbrief: {brief}\ncalls:{calls}", encoding="utf-8")
    return root


def test_defaults_of_a_call(tmp_path):
    assert load_calls(write_files(tmp_path, brief_12=ENTRY)) == [
        Call(
            ids=("brief-12/one",), service="athena", operation="ListWorkGroups", parameters={}, region="eu-north-1",
            when="start", read_only=True, costs=False, decides=("Something.",), good="", expect={},
        )
    ]


def test_merging_keeps_everything_and_the_stricter_flags(tmp_path):
    first = ENTRY + "    expect: {count: {at_least: 1}}\n"
    second = ENTRY.replace("read_only: true", "read_only: false").replace("costs: false", "costs: true")
    [call] = load_calls(write_files(tmp_path, brief_11=first, brief_14=second + "    pass: It answers.\n"))
    assert call.ids == ("brief-11/one", "brief-14/one")
    assert (call.read_only, call.costs, call.good) == (False, True, "It answers.")
    assert (call.decides, call.expect) == (("Something.", "Something."), {"count": {"at_least": 1}})


@pytest.mark.parametrize(
    "extra", ["    when: after 11-lake\n", "    region: us-east-1\n"],
)
def test_another_stage_or_region_is_another_call(tmp_path, extra):
    assert len(load_calls(write_files(tmp_path, brief_11=ENTRY, brief_12=ENTRY + extra))) == 2


def test_the_order_of_parameters_does_not_matter(tmp_path):
    one = ENTRY.replace("{}", "{a: 1, b: {c: 2, d: 3}}")
    two = ENTRY.replace("{}", "{b: {d: 3, c: 2}, a: 1}")
    assert len(load_calls(write_files(tmp_path, brief_11=one, brief_12=two))) == 1


@pytest.mark.parametrize(
    ("calls", "message"),
    [
        (ENTRY + "    record: [x]\n", "unknown keys: record"),
        (ENTRY + "    expect: {count: {at_least: 1}}\n", "unknown keys: expect"),
        (ENTRY + "    when: after lunch\n", "unknown when"),
        (ENTRY + ENTRY, "the ID brief-12/one is there twice"),
        (ENTRY.replace("    costs: false\n", ""), "missing keys: costs"),
        (ENTRY.replace("costs: false", "costs: maybe"), "costs has to be true or false"),
        (ENTRY.replace("service: athena", "service: 7"), "service has to be a text"),
        (ENTRY.replace("ListWorkGroups", "DeleteWorkGroup"), "athena DeleteWorkGroup is not in the list"),
        (ENTRY.replace("service: athena", "service: s3"), "s3 ListWorkGroups is not in the list"),
        (ENTRY.replace("{}", "[]"), "parameters has to be a mapping"),
        (ENTRY.replace("{}", "{Day: 2026-12-23}"), "a parameter is not text"),
        (ENTRY.replace("{}", '{Name: "x-${account}"}'), "the only variable is"),
        (ENTRY.replace("{}", f"{{Name: bucket-{ACCOUNT}}}"), "holds private text: 12 digits"),
        (ENTRY.replace("{}", '{Name: "arn:aws:s3:::x"}'), "holds private text: arn"),
        (ENTRY + f"# {ACCOUNT}\n", "holds private text: 12 digits"),
        (" [}\n", "not valid YAML"),
        (" 7\n", "a list of calls"),
        ("\n  - x\n", "not a mapping"),
        (" []\nextra: 1\n", "expected the keys"),
    ],
)
def test_a_bad_file_is_refused(tmp_path, calls, message):
    with pytest.raises(ProbeFileError, match="brief-12/probe.yaml") as refused:
        load_calls(write_files(tmp_path, brief_12=calls))
    assert message in str(refused.value)
    assert ACCOUNT not in str(refused.value)


@pytest.mark.parametrize(
    "expect", ["[]", "{count: 3}", "{count: {}}", "{count: {less_than: 3}}", "{count: {at_least: x}}"],
)
def test_a_bad_expect_is_refused(tmp_path, expect):
    with pytest.raises(ProbeFileError, match="expect"):
        load_calls(write_files(tmp_path, brief_11=f"{ENTRY}    expect: {expect}\n"))


def test_a_model_call_costs_money_whatever_the_file_says(tmp_path):
    entry = ENTRY.replace("service: athena", "service: bedrock-runtime").replace("ListWorkGroups", "Converse")
    [call] = load_calls(write_files(tmp_path, brief_14=entry))
    assert call.costs


def test_only_reads_and_the_model_calls_are_allowed():
    reads = ("Get", "List", "Describe", "Head", "Validate")
    assert {key for key in probe_calls.FACTS if not key[1].startswith(reads)} == probe_calls.PAID


def test_equal_calls_with_a_different_expect_are_refused(tmp_path):
    first = ENTRY + "    expect: {count: {at_least: 1}}\n"
    second = first.replace("id: one", "id: two").replace("at_least: 1", "at_least: 2")
    with pytest.raises(ProbeFileError, match="different expect"):
        load_calls(write_files(tmp_path, brief_11=first + second))


def test_a_missing_file_is_refused(tmp_path):
    (write_files(tmp_path) / "brief-13" / "probe.yaml").unlink()
    with pytest.raises(ProbeFileError, match="brief-13/probe.yaml: the file is missing"):
        load_calls(tmp_path)
