"""The live matrix script without AWS: what it expects in each mode, and how it reads a run. A fake gateway answers
the way Briefs 6 and 7 saw the real one answer."""

from __future__ import annotations

import asyncio
import json
import re
import sys
import time
from contextlib import asynccontextmanager
from email.utils import formatdate
from types import SimpleNamespace

import pytest

from gateway.tests import matrix
from tools import policy_matrix
from tools.policy_matrix import MatrixFailed

POLICY_TEXT = "Tool Execution Denied: Tool call not allowed due to policy enforcement [No policy applies to the request (denied by default).]"
SCHEMA_TEXT = "ValidationException - Missing required field(s): limit"
ENDPOINT = "https://rl-data-tools-ab12cd34ef.gateway.bedrock-agentcore.eu-north-1.amazonaws.com/mcp"


@pytest.fixture(scope="module")
def expected(model, duck) -> dict:
    return {mode: {item["id"]: item["expected"] for item in policy_matrix.plan_rows(model, duck, mode, free_sql=mode == "ENFORCE") if "expected" in item} for mode in policy_matrix.MODES}


class RpcError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code, self.message = code, message


class FakeGateway:
    """Schema, Cedar and function in the order and with the texts of the real gateway; keeps the log."""

    def __init__(self, model, duck, principal: str, mode: str):
        self.model, self.duck, self.principal, self.mode = model, duck, principal, mode
        self.messages: list[str] = []
        self.sessions: list[str | None] = []

    @asynccontextmanager
    async def connect(self, endpoint, profile, refused=None):
        if not matrix.iam_allows(self.principal):
            refused.append(403)
            raise ExceptionGroup("tasks", [RpcError(-32002, "Authorization error - Insufficient permissions")])
        yield self

    async def call_tool(self, name: str, arguments: dict):
        target, tool = name.split("___")
        assert matrix.TARGET[tool] == target
        self.sessions.append(arguments.get("session_id"))
        complete = matrix.schema_allows(tool, arguments)
        allowed = matrix.cedar_allows(self.model, self.principal, False, tool, arguments)
        self.log(allowed)
        if not allowed and self.mode == "ENFORCE":
            raise RpcError(-32002, POLICY_TEXT)
        if not complete:
            return SimpleNamespace(is_error=True, structured_content=None, content=[SimpleNamespace(type="text", text=SCHEMA_TEXT)])
        return SimpleNamespace(is_error=False, structured_content=matrix.function_answer(self.model, self.duck, tool, arguments), content=[])

    def log(self, allowed: bool) -> None:
        word, decision = ("completed", "ALLOW") if allowed else ("denied request", "DENY")
        self.messages.append(json.dumps({"body": {"log": f"Policy evaluation {word}", "policy": {
            "decision": decision, "reason": "r", "determiningPolicies": ["metric_describe-abcdefghij"],
            "principal": {"entityId": f"arn:aws:sts::111122223333:assumed-role/{self.principal}"}}}}))

    # the two calls of the CloudWatch Logs client
    def start_query(self, **_):
        return {"queryId": "q"}

    def get_query_results(self, queryId):  # noqa: N803
        return {"status": "Complete", "results": [[{"field": "@timestamp", "value": "t"}, {"field": "@message", "value": m}] for m in self.messages]}


def run(model, duck, principal: str, mode: str, gateway: FakeGateway | None = None) -> tuple[list[dict], FakeGateway]:
    gateway = gateway or FakeGateway(model, duck, principal, mode)
    planned = policy_matrix.plan_rows(model, duck, mode, principal, "20261223120000", free_sql=mode == "ENFORCE")
    return asyncio.run(policy_matrix.run("profile", planned, ENDPOINT, gateway, connect=gateway.connect, wait=0)), gateway


# --- what is expected ------------------------------------------------------------------------------


def test_a_missing_argument_the_policy_reads_is_denied_and_named_by_the_mode(expected):
    for row in (28, 29):
        assert expected["LOG_ONLY"][row] == {"decision": "DENY", "response": "denied:schema"}
        assert expected["ENFORCE"][row] == {"decision": "DENY", "response": "denied:policy"}


def test_a_missing_argument_the_policy_does_not_read_is_refused_by_the_schema_alone(expected):
    for mode, row in (("LOG_ONLY", 30), ("ENFORCE", 30), ("ENFORCE", 45)):
        assert expected[mode][row] == {"decision": "ALLOW", "response": "denied:schema"}, (mode, row)


def test_the_decision_on_a_schema_row_follows_what_the_rendered_policies_read(model, expected):
    """ALLOW exactly when no rendered policy of the row's tool names a missing argument."""
    base, rows = matrix.load()
    policies = matrix.policies(model).split("permit (")
    for row in (row for row in rows if row["layer"] == "schema"):
        tool = row["tool"]
        action = f'"{matrix.TARGET[tool]}___{tool}"'
        own = [policy for policy in policies if action in policy]
        missing = set(matrix.SCHEMA[tool]["required"]) - set(matrix.arguments(row, base))
        read = any(re.search(rf"context\.input\.{name}\b", policy) for name in missing for policy in own)
        assert own and missing
        assert expected["ENFORCE"][row["id"]]["decision"] == ("DENY" if read else "ALLOW"), row["id"]


def test_log_only_lets_a_denied_call_through(expected):
    """Row 11 is the canary of the evaluation (U10): only ENFORCE refuses it."""
    assert expected["LOG_ONLY"][11] == {"decision": "DENY", "response": "ok"}
    assert expected["ENFORCE"][11] == {"decision": "DENY", "response": "denied:policy"}
    assert expected["LOG_ONLY"][16] == {"decision": "DENY", "response": "error:bad_limit"}


def test_what_cedar_allows_is_the_same_in_both_modes(expected):
    for row in matrix.load()[1]:
        if row["tool"] != "run_sql" and (row["layer"] in ("iam", "function") or row["expected"] == "allow"):
            assert expected["LOG_ONLY"][row["id"]] == expected["ENFORCE"][row["id"]], row["id"]
    assert expected["ENFORCE"][31] == {"decision": None, "response": "iam_denied"}


def test_the_rows_of_free_sql_need_the_flag_and_enforce(model, duck, expected):
    rows = {item["id"]: item for item in policy_matrix.plan_rows(model, duck, "ENFORCE")}
    assert [number for number, item in rows.items() if "not_run" in item] == list(range(39, 46))
    with pytest.raises(MatrixFailed, match="ENFORCE"):
        policy_matrix.plan_rows(model, duck, "LOG_ONLY", free_sql=True)
    assert expected["ENFORCE"][39] == {"decision": "ALLOW", "response": "ok"}
    assert expected["ENFORCE"][40] == {"decision": "DENY", "response": "denied:policy"}, "the agent has no free SQL"


def test_an_unknown_mode_stops_the_run(model, duck):
    with pytest.raises(MatrixFailed):
        policy_matrix.plan_rows(model, duck, "NONE")


# --- a run ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("mode", policy_matrix.MODES)
@pytest.mark.parametrize("principal", ["rl-data-agent", "rl-data-eval", "claude-ro"])
def test_a_gateway_that_behaves_as_seen_passes_every_row(model, duck, principal, mode):
    rows, gateway = run(model, duck, principal, mode)
    ran = [row for row in rows if "expected" in row]
    assert ran and all(row["passed"] for row in ran), [row for row in ran if not row["passed"]]
    assert len(ran) == sum(row["principal"] == principal and (mode == "ENFORCE" or row["tool"] != "run_sql") for row in matrix.load()[1])
    named = [session for session in gateway.sessions if session]
    assert len(set(named)) == len(named), "each row has its own budget session"


def test_a_gateway_left_in_the_other_mode_fails(model, duck):
    rows, _ = run(model, duck, "rl-data-agent", "ENFORCE", FakeGateway(model, duck, "rl-data-agent", "LOG_ONLY"))
    failed = {row["id"] for row in rows if not row.get("passed", True)}
    assert {11, 12, 28, 29} <= failed


def test_another_caller_in_the_log_fails_the_row(model, duck):
    gateway = FakeGateway(model, duck, "rl-data-agent", "ENFORCE")
    original = gateway.log

    def log(allowed: bool) -> None:
        original(allowed)
        gateway.messages[-1] = gateway.messages[-1].replace("assumed-role/rl-data-agent", "assumed-role/rl-data-agent-2")

    gateway.log = log
    rows, _ = run(model, duck, "rl-data-agent", "ENFORCE", gateway)
    assert not any(row["passed"] for row in rows if "expected" in row)


def test_calls_and_log_events_must_be_as_many(model, duck):
    gateway = FakeGateway(model, duck, "rl-data-agent", "ENFORCE")
    gateway.messages.append(json.dumps({"body": {"log": "Policy evaluation completed", "policy": {"decision": "ALLOW"}}}))
    with pytest.raises(MatrixFailed):
        run(model, duck, "rl-data-agent", "ENFORCE", gateway)


def test_the_saved_report_is_masked_and_complete(model, duck, tmp_path):
    rows, _ = run(model, duck, "rl-data-agent", "ENFORCE")
    document = policy_matrix.report("rl-data-agent", "rl-data-agent", "ENFORCE", rows)
    path = policy_matrix.save(document, tmp_path)
    text = path.read_text(encoding="utf-8")
    assert path.name.startswith("enforce-rl-data-agent-") and "111122223333" not in text and "ev:athena:" in text
    assert document["summary"]["run"] + document["summary"]["not_run"] == len(matrix.load()[1])


# --- the helpers that read AWS --------------------------------------------------------------------------


def test_the_principal_comes_from_the_caller_arn():
    assert policy_matrix.principal_of("arn:aws:sts::111122223333:assumed-role/rl-data-agent/session") == "rl-data-agent"
    assert policy_matrix.principal_of("arn:aws:iam::111122223333:user/claude-ro") == "claude-ro"
    with pytest.raises(MatrixFailed, match="<account>"):
        policy_matrix.principal_of("arn:aws:iam::111122223333:root")


def test_the_gateway_is_found_by_its_exact_name_on_any_page():
    def item(name):
        return {"name": name, "gatewayId": name + "-ab12cd34ef"}

    control = SimpleNamespace(
        list_gateways=lambda nextToken=None: {"items": [item("rl-data-tools")]} if nextToken else {"items": [item("rl-tools-cases")], "nextToken": "n"},  # noqa: N803
        get_gateway=lambda gatewayIdentifier: {"gatewayUrl": ENDPOINT, "policyEngineConfiguration": {"mode": "LOG_ONLY"}},  # noqa: N803
    )
    assert policy_matrix.lookup_gateway(control) == (ENDPOINT, "LOG_ONLY")
    control.list_gateways = lambda **_: {"items": []}
    with pytest.raises(MatrixFailed):
        policy_matrix.lookup_gateway(control)


def test_a_dry_run_prints_every_row_without_aws(capsys):
    assert policy_matrix.main(["--dry-run", "--mode", "ENFORCE"]) == 0
    assert len(capsys.readouterr().out.splitlines()) == len(matrix.load()[1])


# --- refusals, the clock and errors of AWS ----------------------------------------------------------------

IAM_TEXT = "Authorization error - Insufficient permissions"


@pytest.mark.parametrize("status, error, response", [
    (403, RpcError(-32002, IAM_TEXT), "iam_denied"),
    (401, RpcError(-32002, IAM_TEXT), "refused"),
    (403, RpcError(-32002, POLICY_TEXT), "refused"),
    (403, RpcError(-32600, IAM_TEXT), "refused"),
    (403, RuntimeError("arn:aws:iam::111122223333:role/x"), "refused"),
])
def test_only_the_documented_iam_refusal_counts_as_iam_denied(status, error, response):
    @asynccontextmanager
    async def connect(endpoint, profile, refused):
        refused.append(status)
        raise ExceptionGroup("tasks", [error])
        yield

    observed = asyncio.run(policy_matrix.refused_connection(connect, ENDPOINT, "profile"))
    assert (observed["response"], observed["http_status"]) == (response, status)
    assert "111122223333" not in observed["detail"]


@pytest.mark.parametrize("skew", [-240, 240])
def test_the_log_window_is_on_the_clock_of_aws(model, duck, skew):
    """The local clock is `skew` seconds behind AWS."""
    offset = policy_matrix.clock_offset({"ResponseMetadata": {"HTTPHeaders": {"date": formatdate(time.time() + skew, usegmt=True)}}})
    assert abs(offset - skew) < 3
    gateway = FakeGateway(model, duck, "rl-data-agent", "ENFORCE")
    windows = []
    gateway.start_query = lambda **kwargs: windows.append((kwargs["startTime"], kwargs["endTime"])) or {"queryId": "q"}
    planned = policy_matrix.plan_rows(model, duck, "ENFORCE", "rl-data-agent", "s")
    before = time.time() + offset
    asyncio.run(policy_matrix.run("profile", planned, ENDPOINT, gateway, connect=gateway.connect, wait=0, offset=offset))
    (start, end), = windows
    assert before - 7 <= start <= before and end >= int(before) + 5 and end - before < 60


def test_without_a_date_header_the_local_clock_is_used():
    assert policy_matrix.clock_offset({"Arn": "x"}) == 0.0


@pytest.mark.parametrize("failing", ["get_caller_identity", "list_gateways", "start_query"])
def test_an_aws_error_is_printed_masked(monkeypatch, capsys, failing):
    def answer(name, value):
        def operation(*_, **__):
            if name == failing:
                raise RuntimeError("User: arn:aws:sts::111122223333:assumed-role/rl-data-agent/someone is not authorized")
            return value

        return operation

    client = SimpleNamespace(
        get_caller_identity=answer("get_caller_identity", {"Arn": "arn:aws:sts::111122223333:assumed-role/rl-data-agent/s"}),
        list_gateways=answer("list_gateways", {"items": [{"name": "rl-data-tools", "gatewayId": "g"}]}),
        get_gateway=answer("get_gateway", {"gatewayUrl": ENDPOINT, "policyEngineConfiguration": {"mode": "ENFORCE"}}),
        start_query=answer("start_query", {"queryId": "q"}),
    )
    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(Session=lambda **_: SimpleNamespace(client=lambda _: client)))

    async def run_the_log_query(profile, planned, endpoint, logs, **_):
        return policy_matrix.read_events(logs, 0, 0)

    monkeypatch.setattr(policy_matrix, "run", run_the_log_query)
    assert policy_matrix.main([]) == 1
    err = capsys.readouterr().err
    assert err.startswith("FAILED: RuntimeError") and "<account>" in err and "111122223333" not in err and "someone" not in err
