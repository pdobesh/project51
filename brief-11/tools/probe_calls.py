"""The calls of the probe: read them from the five probe.yaml files, make one call, keep only allowed facts.

Which fields of an answer may be saved is decided here, by one small function per operation (FACTS), and not in
the YAML files (reference-data-stack.md, section 5.6). A file that asks for any other operation is refused, so FACTS
is also the list of what the probe may call with the owner's profile: only reads and the two model calls.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

import yaml

from tools import probe_safety
from tools.probe_safety import Masker

WHEN = ("start", "after 11-lake", "after 12-ingest", "after 14-serve")
REGION = "eu-north-1"
BRIEFS = ("brief-11", "brief-12", "brief-13", "brief-14", "brief-15")
MAX_PAGES = 20

_ACCOUNT_VARIABLE = "${account_id}"
_REQUIRED = {"id", "service", "operation", "parameters", "read_only", "costs", "decides"}
_OPTIONAL = {"when", "region", "pass"}
_OPERATORS = {"equals": "expected", "contains": "expected to contain", "at_least": "expected at least"}
# Where a list answer holds the token of the next page, and the request parameter that takes it.
_PAGE_TOKENS = (
    ("nextToken", "nextToken"),
    ("NextToken", "NextToken"),
    ("LastEvaluatedTableName", "ExclusiveStartTableName"),  # DynamoDB ListTables
)


class ProbeFileError(Exception):
    """A probe.yaml breaks the format. The message names the file and the call."""


@dataclass(frozen=True)
class Call:
    ids: tuple[str, ...]
    service: str
    operation: str
    parameters: dict
    region: str
    when: str
    read_only: bool
    costs: bool
    decides: tuple[str, ...]
    good: str
    expect: dict


# --- Reading the files -------------------------------------------------------------------------------------


def load_calls(root: Path) -> list[Call]:
    """All calls of the five files in file order. Equal calls become one, at the place of the first."""
    merged: dict[str, Call] = {}
    for brief in BRIEFS:
        for call in _load_file(root / brief / "probe.yaml", brief):
            key = json.dumps([call.service, call.operation, call.parameters, call.region, call.when], sort_keys=True)
            merged[key] = _merge(merged[key], call) if key in merged else call
    return list(merged.values())


def _load_file(path: Path, brief: str) -> list[Call]:
    where = f"{brief}/probe.yaml"
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ProbeFileError(f"{where}: the file is missing") from None
    private = probe_safety.find_private(text, None)
    if private:
        raise ProbeFileError(f"{where}: holds private text: {', '.join(private)}")
    try:
        content = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ProbeFileError(f"{where}: not valid YAML: {exc}") from None
    if not isinstance(content, dict) or set(content) != {"version", "brief", "calls"}:
        raise ProbeFileError(f"{where}: expected the keys version, brief and calls")
    if content["version"] != 1 or content["brief"] != brief or not isinstance(content["calls"], list):
        raise ProbeFileError(f"{where}: expected version 1, brief {brief} and a list of calls")
    calls: list[Call] = []
    for number, entry in enumerate(content["calls"], start=1):
        call = _read_call(entry, brief, f"{where}, call {number}")
        if any(call.ids == other.ids for other in calls):
            raise ProbeFileError(f"{where}: the ID {call.ids[0]} is there twice")
        calls.append(call)
    return calls


def _read_call(entry: object, brief: str, where: str) -> Call:
    if not isinstance(entry, dict):
        raise ProbeFileError(f"{where}: not a mapping")
    # `expect` belongs to brief-11/probe.yaml alone, so two files cannot expect different things of one call.
    allowed = _REQUIRED | _OPTIONAL | ({"expect"} if brief == "brief-11" else set())
    unknown, missing = set(entry) - allowed, _REQUIRED - set(entry)
    if unknown:
        raise ProbeFileError(f"{where}: unknown keys: {', '.join(sorted(map(str, unknown)))}")
    if missing:
        raise ProbeFileError(f"{where}: missing keys: {', '.join(sorted(missing))}")
    for key in ("id", "service", "operation", "decides", "when", "region", "pass"):
        if key in entry and (not isinstance(entry[key], str) or not entry[key].strip()):
            raise ProbeFileError(f"{where}: {key} has to be a text")
    for key in ("read_only", "costs"):
        if not isinstance(entry[key], bool):
            raise ProbeFileError(f"{where}: {key} has to be true or false")
    if entry.get("when", "start") not in WHEN:
        raise ProbeFileError(f"{where}: unknown when; allowed: {', '.join(WHEN)}")
    operation = (entry["service"], entry["operation"])
    if operation not in FACTS:
        raise ProbeFileError(f"{where}: {' '.join(operation)} is not in the list of allowed operations")
    _check_parameters(entry["parameters"], where)
    _check_expect(entry.get("expect", {}), where)
    return Call(
        ids=(f"{brief}/{entry['id']}",),
        service=entry["service"],
        operation=entry["operation"],
        parameters=entry["parameters"],
        region=entry.get("region", REGION),
        when=entry.get("when", "start"),
        read_only=entry["read_only"],
        costs=entry["costs"] or operation in PAID,
        decides=(entry["decides"],),
        good=entry.get("pass", ""),
        expect=entry.get("expect", {}),
    )


def _check_parameters(parameters: object, where: str) -> None:
    if not isinstance(parameters, dict):
        raise ProbeFileError(f"{where}: parameters has to be a mapping")
    try:
        text = json.dumps(parameters)
    except TypeError:  # YAML reads 2026-12-23 as a date
        raise ProbeFileError(f"{where}: a parameter is not text, a number, a list or a mapping") from None
    if "${" in text.replace(_ACCOUNT_VARIABLE, ""):
        raise ProbeFileError(f"{where}: the only variable is {_ACCOUNT_VARIABLE}")


def _check_expect(expect: object, where: str) -> None:
    if not isinstance(expect, dict):
        raise ProbeFileError(f"{where}: expect has to be a mapping")
    for fact, checks in expect.items():
        if not isinstance(checks, dict) or not checks or set(checks) - set(_OPERATORS):
            raise ProbeFileError(f"{where}: expect.{fact} takes only {', '.join(_OPERATORS)}")
        if "at_least" in checks and not _is_number(checks["at_least"]):
            raise ProbeFileError(f"{where}: expect.{fact}.at_least has to be a number")


def _merge(first: Call, second: Call) -> Call:
    if first.expect and second.expect and first.expect != second.expect:
        raise ProbeFileError(f"{first.ids[0]} and {second.ids[0]} are the same call with a different expect")
    return replace(
        first,
        ids=first.ids + second.ids,
        read_only=first.read_only and second.read_only,
        costs=first.costs or second.costs,
        decides=first.decides + second.decides,
        good=first.good or second.good,
        expect=first.expect or second.expect,
    )


# --- Making one call ---------------------------------------------------------------------------------------


def run_call(
    call: Call,
    client_for: Callable[[str, str], object],
    masker: Masker,
    account: str | None,
    now: Callable[[], datetime],
    timer: Callable[[], float],
) -> dict:
    """Makes the call and returns its record. An error of AWS or of the connection becomes part of the record."""
    result = {
        "ids": list(call.ids),
        "service": call.service,
        "operation": call.operation,
        "region": call.region,
        "started_at": now().astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "seconds": 0.0,
        "ok": False,
        "facts": {},
    }
    begin = timer()
    try:
        response, more_pages = _answer(call, client_for, account)
    except Exception as exc:  # the other calls still have to run, whatever went wrong with this one
        result["error"] = probe_safety.error_facts(exc, masker)
        return result
    finally:
        result["seconds"] = round(timer() - begin, 2)
    pick = FACTS.get((call.service, call.operation))
    try:
        facts = _mask_all(pick(response, masker), masker) if pick else {}
    except Exception as exc:  # its message could quote the answer, so only the class is kept
        message = f"the answer does not have the expected form ({type(exc).__name__})"
        result["error"] = {"code": "UnexpectedAnswer", "message": message, "http_status": None}
        return result
    if more_pages:
        facts["more_pages"] = True
    result["facts"] = facts
    unmet = _unmet(call.expect, facts)
    if unmet:
        result["unmet"] = unmet
    result["ok"] = not unmet
    return result


def _answer(call: Call, client_for: Callable[[str, str], object], account: str | None) -> tuple[dict, bool]:
    """The answer with the lists of up to MAX_PAGES pages joined, and whether there are still more pages."""
    parameters = _fill_account(call.parameters, account)
    method = getattr(client_for(call.service, call.region), _method_name(call.operation))
    answer = dict(method(**parameters))
    token = _next_page(answer)
    pages = 1
    while token and pages < MAX_PAGES:
        page = method(**{**parameters, **token})
        for key, value in page.items():
            if isinstance(value, list):
                answer[key] = answer.get(key, []) + value
        token = _next_page(page)
        pages += 1
    return answer, bool(token)


def _next_page(page: dict) -> dict:
    """The request parameter for the next page, {} after the last one."""
    for field, parameter in _PAGE_TOKENS:
        if page.get(field):
            return {parameter: page[field]}
    return {}


def _method_name(operation: str) -> str:
    """ListSchedules -> list_schedules, the way boto3 names its methods."""
    name = re.sub(r"(.)([A-Z][a-z]+)", r"\1_\2", operation)
    return re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name).lower()


def _fill_account(value: object, account: str | None) -> object:
    if isinstance(value, str) and _ACCOUNT_VARIABLE in value:
        if not account:
            raise ValueError("the call needs the account ID, and it is not known")
        return value.replace(_ACCOUNT_VARIABLE, account)
    if isinstance(value, dict):
        return {key: _fill_account(item, account) for key, item in value.items()}
    if isinstance(value, list):
        return [_fill_account(item, account) for item in value]
    return value


def _mask_all(value: object, masker: Masker) -> object:
    """The same value with every text in it masked, the keys included."""
    if isinstance(value, str):
        return masker.text(value)
    if isinstance(value, dict):
        return {_mask_all(key, masker): _mask_all(item, masker) for key, item in value.items()}
    if isinstance(value, list):
        return [_mask_all(item, masker) for item in value]
    return value


def _unmet(expect: dict, facts: dict) -> list[str]:
    """One line for each expectation that the facts do not meet."""
    lines = []
    for fact, checks in expect.items():
        actual = facts.get(fact)
        for operator, wanted in checks.items():
            if not _holds(operator, actual, wanted):
                shown = "missing" if actual is None else _show(actual)
                lines.append(f"{fact}: {shown}, {_OPERATORS[operator]} {_show(wanted)}")
    return lines


def _holds(operator: str, actual: object, wanted: object) -> bool:
    if operator == "equals":
        return type(actual) is type(wanted) and actual == wanted
    if operator == "contains":
        return isinstance(actual, (str, list)) and wanted in actual
    return _is_number(actual) and actual >= wanted


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _show(value: object) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


# --- What may be saved, one function per operation ---------------------------------------------------------


def _plan_state(response: dict, masker: Masker) -> dict:
    """Not the credit balance (accountPlanRemainingCredits) and not the account ID, which are there too."""
    end = response.get("accountPlanExpirationDate")
    return {
        "plan_type": response.get("accountPlanType"),
        "plan_status": response.get("accountPlanStatus"),
        "plan_end_date": end.strftime("%Y-%m-%d") if isinstance(end, datetime) else None,
    }


def _engine_versions(response: dict, masker: Masker) -> dict:
    # The list names a version only as "selected"; "effective" belongs to a workgroup (seen on AWS on 2026-12-23).
    versions = {entry.get("SelectedEngineVersion") for entry in response["EngineVersions"]}
    return {"engine_versions": sorted(version for version in versions if version)}


def _work_group(response: dict, masker: Masker) -> dict:
    configuration = response["WorkGroup"].get("Configuration") or {}
    return {
        "state": response["WorkGroup"].get("State"),
        "engine_version": (configuration.get("EngineVersion") or {}).get("EffectiveEngineVersion"),
        "settings_enforced": configuration.get("EnforceWorkGroupConfiguration"),
        "scan_limit_bytes": configuration.get("BytesScannedCutoffPerQuery"),
        "managed_results": (configuration.get("ManagedQueryResultsConfiguration") or {}).get("Enabled", False),
    }


def _athena_quotas(response: dict, masker: Masker) -> dict:
    """The two quotas the design needs, by name; the answer lists every quota of the service."""
    facts = {}
    for quota in response["Quotas"]:
        name = (quota.get("QuotaName") or "").lower()
        for kind in ("dml", "ddl"):
            if name == f"active {kind} queries" and quota.get("Value") is not None:
                facts[f"quota_active_{kind}"] = int(quota["Value"])
    return facts


def _bucket(response: dict, masker: Masker) -> dict:
    return {"exists": True, "bucket_region": response.get("BucketRegion")}


def _oidc_providers(response: dict, masker: Masker) -> dict:
    arns = [provider.get("Arn", "") for provider in response["OpenIDConnectProviderList"]]
    return {
        "count": len(arns),
        "github_actions": any(arn.endswith("/token.actions.githubusercontent.com") for arn in arns),
    }


def _validation(response: dict, masker: Masker) -> dict:
    return {"result": response.get("result"), "diagnostics": len(response.get("diagnostics") or [])}


def _lambda_limits(response: dict, masker: Masker) -> dict:
    return {"concurrent_executions": response["AccountLimit"].get("ConcurrentExecutions")}


def _foundation_model(response: dict, masker: Masker) -> dict:
    details = response["modelDetails"]
    return {
        "inference_types": sorted(details.get("inferenceTypesSupported") or []),
        "lifecycle": (details.get("modelLifecycle") or {}).get("status"),
    }


def _converse(response: dict, masker: Masker) -> dict:
    """That the model answered and what it used, never its text."""
    content = response["output"]["message"].get("content") or []
    usage = response.get("usage") or {}
    return {
        "answered": any(block.get("text") for block in content),
        "stop_reason": response.get("stopReason"),
        "input_tokens": usage.get("inputTokens"),
        "output_tokens": usage.get("outputTokens"),
    }


def _embedding(response: dict, masker: Masker) -> dict:
    """The length of the vector, never its values."""
    body = json.loads(response["body"].read())
    return {"embedding_length": len(body["embedding"]), "input_tokens": body.get("inputTextTokenCount")}


def _tables(response: dict, masker: Masker) -> dict:
    ours = [table for table in response["TableList"] if _in_our_database(table)]
    return {"count": len(response["TableList"]), "tables": {table["Name"]: _table_facts(table) for table in ours}}


def _table(response: dict, masker: Masker) -> dict:
    return _table_facts(response["Table"]) if _in_our_database(response["Table"]) else {}


def _in_our_database(table: dict) -> bool:
    name = table.get("DatabaseName") or ""
    return bool(probe_safety.own_names([name], Masker(None))["ours"])


def _table_facts(table: dict) -> dict:
    """Shape of one table of ours. The location holds a bucket name, so it becomes a yes or no."""
    storage, parameters = table.get("StorageDescriptor") or {}, table.get("Parameters") or {}
    path = "/".join((storage.get("Location") or "").split("/")[3:]) + "/"
    return {
        "type": table.get("TableType"),
        "iceberg": (parameters.get("table_type") or "").upper() == "ICEBERG",
        "columns": [column["Name"] for column in storage.get("Columns") or []],
        "partition_keys": [column["Name"] for column in table.get("PartitionKeys") or []],
        "projection_enabled": (parameters.get("projection.enabled") or "").lower() == "true",
        "location_under_tables": path.startswith(f"tables/{table['DatabaseName']}/{table['Name']}/"),
    }


def _switch(response: dict, masker: Masker) -> dict:
    value = response["Parameter"].get("Value")
    return {"true_or_false": True, "value": value} if value in ("true", "false") else {"true_or_false": False}


def _dynamodb_table(response: dict, masker: Masker) -> dict:
    table = response["Table"]
    return {"status": table.get("TableStatus"), "key": [part["AttributeName"] for part in table["KeySchema"]]}


def _names_in(field: str, name_key: str | None) -> Callable[[dict, Masker], dict]:
    """For a list call: the number of entries, and the names of our own. No name_key: the entries are the names."""

    def facts(response: dict, masker: Masker) -> dict:
        entries = response[field]
        return probe_safety.own_names([entry.get(name_key, "") if name_key else entry for entry in entries], masker)

    return facts


# These cost money, whatever a probe.yaml says.
PAID = {("bedrock-runtime", "Converse"), ("bedrock-runtime", "InvokeModel")}

FACTS: dict[tuple[str, str], Callable[[dict, Masker], dict]] = {
    ("athena", "GetWorkGroup"): _work_group,
    ("athena", "ListEngineVersions"): _engine_versions,
    ("athena", "ListWorkGroups"): _names_in("WorkGroups", "Name"),
    ("bedrock", "GetFoundationModel"): _foundation_model,
    ("bedrock-agent", "ListKnowledgeBases"): _names_in("knowledgeBaseSummaries", "name"),
    ("bedrock-agentcore-control", "ListGateways"): _names_in("items", "name"),
    ("bedrock-agentcore-control", "ListPolicyEngines"): _names_in("policyEngines", "name"),
    ("bedrock-runtime", "Converse"): _converse,
    ("bedrock-runtime", "InvokeModel"): _embedding,
    ("dynamodb", "DescribeTable"): _dynamodb_table,
    ("dynamodb", "ListTables"): _names_in("TableNames", None),
    ("events", "ListRules"): _names_in("Rules", "Name"),
    ("freetier", "GetAccountPlanState"): _plan_state,
    ("glue", "GetDatabases"): _names_in("DatabaseList", "Name"),
    ("glue", "GetTable"): _table,
    ("glue", "GetTables"): _tables,
    ("iam", "ListOpenIDConnectProviders"): _oidc_providers,
    ("lambda", "GetAccountSettings"): _lambda_limits,
    ("s3", "HeadBucket"): _bucket,
    ("s3vectors", "ListVectorBuckets"): _names_in("vectorBuckets", "vectorBucketName"),
    ("scheduler", "ListSchedules"): _names_in("Schedules", "Name"),
    ("service-quotas", "ListServiceQuotas"): _athena_quotas,
    ("ssm", "DescribeParameters"): _names_in("Parameters", "Name"),
    ("ssm", "GetParameter"): _switch,
    ("stepfunctions", "ListStateMachines"): _names_in("stateMachines", "name"),
    ("stepfunctions", "ValidateStateMachineDefinition"): _validation,
}
