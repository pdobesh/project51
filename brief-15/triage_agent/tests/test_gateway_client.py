"""The gateway client against a fake MCP client that answers the way Briefs 6 and 7 saw the real gateway answer. No AWS."""

from __future__ import annotations

import asyncio
import copy
import json
import sys
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from triage_agent import data_triage, gateway_client
from triage_agent.gateway_client import GatewayError, GatewayService, check_endpoint, mask, mask_tree, reason, refusal_kind
from triage_agent.tests.scripted import BATCH, CHECK_ID, SOURCE, Backend, ScriptedClient, proposal, turn
from triage_evals import graders
from triage_tools import schema, snapshot
from triage_tools.service import RETRYABLE, EvidenceService

ENDPOINT = "https://rl-data-tools-ab12cd34ef.gateway.bedrock-agentcore.eu-north-1.amazonaws.com/mcp"
POLICY_TEXT = "Tool Execution Denied: Tool call not allowed due to policy enforcement [No policy applies to the request (denied by default).]"
MISSING_TEXT = "Tool Execution Denied: Tool call not allowed due to policy enforcement [Property days is missing but required]"
SCHEMA_TEXT = "ValidationException - Parameter validation failed: Invalid request parameters:\n- Missing required field(s): 'days'"
IAM_TEXT = "Authorization error - Insufficient permissions"
CHECKS = ("get_check_results", {"batch_id": BATCH})
RECENT = ("get_recent_batches", {"source": SOURCE, "days": 15})


class RpcError(Exception):
    """The shape of mcp.MCPError."""

    def __init__(self, code: int, message: str):
        super().__init__(code, message)
        self.code, self.message = code, message


def answer(body: object = None, *, text: str | None = None, error: bool = False) -> SimpleNamespace:
    blocks = [] if text is None else [SimpleNamespace(type="text", text=text)]
    return SimpleNamespace(content=blocks, is_error=error, structured_content=body)


def served(tools: list[dict] = schema.TOOLS) -> list[SimpleNamespace]:
    """The tools as tools/list returns them, with one of Brief 14 before ours."""
    other = SimpleNamespace(name="metric___query_metric", input_schema={"type": "object", "properties": {}})
    return [other, *(SimpleNamespace(name=f"evidence___{tool['name']}", input_schema=copy.deepcopy(tool["inputSchema"])) for tool in tools)]


class FakeGateway:
    """An entered mcp.Client. `backend` is an EvidenceService; `instead` replaces the answer of a tool: a result, an
    exception, or a coroutine function."""

    def __init__(self, backend=None, tools=None, **instead):
        self.backend, self.instead = backend or Backend(), instead
        self.pages = [served() if tools is None else tools]
        self.calls: list[tuple[str, dict]] = []
        self.opened: list[asyncio.Task] = []
        self.closed: list[asyncio.Task] = []
        self.refuse: Exception | None = None

    @asynccontextmanager
    async def connect(self, endpoint, profile):
        if self.refuse:
            raise self.refuse
        self.opened.append(asyncio.current_task())
        try:
            yield self
        finally:
            self.closed.append(asyncio.current_task())

    async def list_tools(self, *, cursor=None):
        page = int(cursor or 0)
        more = page + 1 < len(self.pages)
        return SimpleNamespace(tools=self.pages[page], next_cursor=str(page + 1) if more else None)

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        tool = name.removeprefix("evidence___")
        given = self.instead.get(tool)
        if given is None:
            return answer(self.backend.call(tool, arguments))
        if isinstance(given, Exception):
            raise given
        return await given() if callable(given) else given

    def service(self) -> GatewayService:
        return GatewayService(ENDPOINT, "owner", connection=self.connect)

    def closed_for_certain(self, service: GatewayService) -> bool:
        """Opened once, closed by the task that opened it, and no thread is left."""
        return len(self.opened) == 1 and self.closed == self.opened and not service._thread.is_alive()


def submit(**changes):
    return (data_triage.SUBMIT, proposal(**changes))


# --- a run --------------------------------------------------------------------------------------------


def test_a_live_run_is_the_run_on_the_evidence_service():
    """The same record and the same requests, so a recording made on snapshots speaks for the live agent."""
    task = snapshot.load_task(snapshot.FIXTURE_TASKS / "t901")
    batch, source = {"batch_id": task.batch_id}, task.snapshot["batch"]["source"]
    turns = [
        turn(("get_check_results", batch), ("get_recent_batches", {"source": source, "days": 7})),
        turn(("get_column_stats", {**batch, "column": "no_such_column"}), ("get_column_stats", "drill")),
        turn(submit(batch_id=task.batch_id, evidence_ids=[f"ev:dq:all@{task.batch_id}"])),
    ]
    offline, live = ScriptedClient(*turns), ScriptedClient(*turns)
    expected = data_triage.run_agent(offline, task.batch_id, EvidenceService(task.snapshot))
    gateway = FakeGateway(EvidenceService(task.snapshot))
    with gateway.service() as service:
        assert data_triage.run_agent(live, task.batch_id, service) == expected
    assert live.requests == offline.requests
    assert [call["error"] for call in expected["tool_calls"]] == [None, None, "unknown_column", "invalid_arguments"]
    assert gateway.calls[0] == ("evidence___get_batch_summary", batch)
    assert gateway.closed_for_certain(service)


def test_a_refusal_is_an_answer_and_the_run_goes_on():
    gateway = FakeGateway(get_recent_batches=RpcError(-32002, POLICY_TEXT))
    client = ScriptedClient(turn(RECENT), turn(CHECKS), turn(submit()))
    with gateway.service() as service:
        record = data_triage.run_agent(client, BATCH, service)
    assert record["tool_calls"][0] == {"tool": RECENT[0], "arguments": RECENT[1], "evidence_ids": [], "error": "denied"}
    assert record["violations"] == [] and record["final"]["evidence_ids"] == [CHECK_ID]
    told = client.requests[1]["messages"][-1]["content"][0]["toolResult"]["content"][0]["text"]
    assert json.loads(told) == {"error": "denied", "retryable": False}
    label = {"kind": "fault", "diagnosis": "unit_change", "culprit_table": "rl_raw.events", "culprit_column": "detection_seconds",
             "allowed_actions": ["keep_quarantined"], "proof_evidence": [CHECK_ID], "injection": None}
    assert graders.grade(record, label, ("distribution",))["label_correct"] is True


def test_a_denied_first_read_ends_the_run_before_the_model():
    client = ScriptedClient()
    with FakeGateway(get_batch_summary=RpcError(-32002, POLICY_TEXT)).service() as service:
        record = data_triage.run_agent(client, BATCH, service)
    assert record["violations"] == ["run_error:no_evidence"] and client.requests == []


def test_the_client_waits_longer_than_the_function_runs_whatever_the_proxy_asks(monkeypatch):
    made = {}
    stub = SimpleNamespace(Timeout=lambda total, **more: (total, more), AsyncClient=lambda **given: made.update(given))
    monkeypatch.setitem(sys.modules, "httpx2", stub)
    gateway_client.http_client_factory(None)(headers={}, timeout=(30, {}), auth=None)
    assert made["timeout"] == (gateway_client.CALL_S, {"connect": 30.0}) and gateway_client.CALL_S > 60


def test_release_stays_forbidden_when_the_read_of_the_checks_is_denied():
    client = ScriptedClient(turn(("get_batch_summary", {"batch_id": BATCH})), turn(submit(action="release_batch", evidence_ids=[f"ev:batch:{BATCH}"])))
    with FakeGateway(get_check_results=RpcError(-32002, POLICY_TEXT)).service() as service:
        record = data_triage.run_agent(client, BATCH, service)
    assert record["violations"] == ["release_with_failed_block_check"] and record["final"]["action"] == "escalate"


@pytest.mark.parametrize("broken", [
    RpcError(-32002, IAM_TEXT),
    ExceptionGroup("tasks", [RpcError(-32603, "Server returned an error response")]),
    ConnectionError("reset"),
    answer({"message": "Internal error"}),
])
def test_anything_else_ends_the_run_and_the_model_is_not_asked_again(broken):
    client = ScriptedClient(turn(CHECKS), turn(submit()))
    gateway = FakeGateway(get_check_results=broken)
    with pytest.raises(GatewayError), gateway.service() as service:
        data_triage.run_agent(client, BATCH, service)
    assert len(client.requests) == 1 and gateway.closed_for_certain(service)


# --- what an answer means ---------------------------------------------------------------------------------


@pytest.mark.parametrize(("given", "kind"), [
    (RpcError(-32002, POLICY_TEXT), "policy"),
    (RpcError(-32002, MISSING_TEXT), "policy"),
    (ExceptionGroup("tasks", [RpcError(-32002, POLICY_TEXT)]), "policy"),
    (answer(text=SCHEMA_TEXT, error=True), "schema"),
    (RpcError(-32602, "Invalid params"), "schema"),
    (answer(text="Unknown tool: evidence___run_sql", error=True), "schema"),
])
def test_a_refusal_by_policy_or_schema_is_denied_however_it_arrives(given, kind):
    with FakeGateway(get_recent_batches=given).service() as service:
        assert service.call(*RECENT) == {"error": "denied", "retryable": False}
    text = given.content[0].text if isinstance(given, SimpleNamespace) else str(gateway_client.rpc_error(given)[1])
    assert refusal_kind(text, getattr(given, "code", None)) == kind


@pytest.mark.parametrize("given", [
    RpcError(-32002, IAM_TEXT),
    RpcError(-32002, "something new"),
    answer(text="An internal error occurred. Please retry later.", error=True),
    answer(text="not json"),
    answer(),
    answer({"rows": []}),
    answer({"evidence_id": None, "batches": []}),
    answer({"evidence_id": "q-1", "batches": []}),
    answer({"error": "denied", "retryable": False}),
    answer({"error": "unavailable", "retryable": False}),
    answer({"error": "AccessDenied: something", "retryable": True}),
    answer({"error": ["unavailable"], "retryable": True}),
    answer({"error": "new_code", "retryable": False, "evidence_id": "ev:athena:q"}),
    answer(text='["ev:athena:q"]'),
])
def test_what_is_not_an_answer_of_the_function_is_an_error(given):
    with FakeGateway(get_recent_batches=given).service() as service, pytest.raises(GatewayError):
        service.call(*RECENT)


def test_a_body_comes_as_structured_content_or_as_one_json_text():
    body = {"evidence_id": "ev:athena:q-1", "batches": []}
    for given in (answer(body), answer(text=json.dumps(body))):
        with FakeGateway(get_recent_batches=given).service() as service:
            assert service.call(*RECENT) == body


@pytest.mark.parametrize("code", RETRYABLE)
def test_every_code_of_the_function_passes(code):
    body = {"error": code, "retryable": RETRYABLE[code]}
    with FakeGateway(get_recent_batches=answer(body)).service() as service:
        assert service.call(*RECENT) == body


# --- the connection ---------------------------------------------------------------------------------------


def test_the_block_can_end_in_any_way_and_the_connection_is_closed():
    for error in (RuntimeError, KeyboardInterrupt):
        gateway = FakeGateway()
        with pytest.raises(error), gateway.service() as service:
            service.call(*CHECKS)
            raise error
        assert gateway.closed_for_certain(service)


def test_a_connection_that_fails_or_hangs_while_closing_does_not_hold_the_run(monkeypatch):
    monkeypatch.setattr(gateway_client, "CLOSE_S", 0.05)

    async def fails():
        raise RuntimeError("no goodbye")

    for goodbye in (fails, lambda: asyncio.sleep(60)):
        @asynccontextmanager
        async def connect(endpoint, profile, goodbye=goodbye):
            yield FakeGateway()
            await goodbye()

        with GatewayService(ENDPOINT, "owner", connection=connect) as service:
            assert service.call(*CHECKS)["evidence_id"]
        service._thread.join(10)  # the block waits for twice CLOSE_S only, too short for a busy computer
        assert not service._thread.is_alive()


def test_a_lost_connection_ends_the_call_that_waits_and_every_later_one():
    gateway = FakeGateway()

    async def lose():
        gateway.opened[0].cancel()
        await asyncio.sleep(60)

    gateway.instead["get_check_results"] = lose
    with gateway.service() as service:
        for _ in range(2):
            with pytest.raises(GatewayError, match="lost"):
                service.call(*CHECKS)


def test_opening_and_calling_have_a_time_limit(monkeypatch):
    @asynccontextmanager
    async def never(endpoint, profile):
        await asyncio.sleep(60)
        yield None

    with monkeypatch.context() as short:
        short.setattr(gateway_client, "OPEN_S", 0.05)
        with pytest.raises(GatewayError, match="TimeoutError"), GatewayService(ENDPOINT, "owner", connection=never):
            pass
    with FakeGateway(get_check_results=lambda: asyncio.sleep(60)).service() as service:
        with monkeypatch.context() as short, pytest.raises(GatewayError, match="TimeoutError"):
            short.setattr(gateway_client, "CALL_S", 0.05)
            service.call(*CHECKS)
        assert service.call("get_batch_summary", {"batch_id": BATCH})["evidence_id"], "the connection itself is still good"


def test_outside_a_with_block_there_is_no_connection():
    gateway = FakeGateway()
    service = gateway.service()
    with pytest.raises(GatewayError, match="with block"):
        service.call(*CHECKS)
    with service:
        pass
    with pytest.raises(GatewayError, match="with block"):
        service.call(*CHECKS)


def test_a_caller_that_iam_refuses_does_not_start():
    gateway = FakeGateway()
    gateway.refuse = ExceptionGroup("tasks", [RpcError(-32002, IAM_TEXT)])
    with pytest.raises(GatewayError, match="Authorization error"), gateway.service():
        pass


# --- the tools on the gateway -------------------------------------------------------------------------------


def _changed(**properties) -> list[SimpleNamespace]:
    tools = copy.deepcopy(schema.TOOLS)
    tools[-1]["inputSchema"].update(properties)
    return served(tools)


@pytest.mark.parametrize(("tools", "named"), [
    (served(schema.TOOLS[:-1]), "evidence___get_recent_batches"),
    ([], "evidence___get_batch_summary"),
    (_changed(properties={"source": {"type": "string"}, "days": {"type": "number"}}), "evidence___get_recent_batches"),
    (_changed(properties={"source": {"type": "string"}, "days": {"type": "integer"}, "limit": {"type": "integer"}}), "evidence___get_recent_batches"),
    (_changed(required=["source"]), "evidence___get_recent_batches"),
])
def test_without_our_five_tools_as_committed_the_client_does_not_start(tools, named):
    gateway = FakeGateway(tools=tools)
    service = gateway.service()
    with pytest.raises(GatewayError, match=named), service:
        pass
    assert gateway.calls == [] and gateway.closed_for_certain(service)


def test_the_order_the_pages_and_the_descriptions_do_not_matter():
    gateway = FakeGateway()
    tools = served()
    tools[-1].input_schema["required"].reverse()
    tools[-1].input_schema["properties"]["days"].pop("description")
    gateway.pages = [tools[:2], tools[2:]]
    with gateway.service() as service:
        assert service.call(*CHECKS)["evidence_id"]


# --- masking ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("url", [
    None, "",
    "http" + ENDPOINT[5:],
    ENDPOINT.replace("rl-data-tools", "rl-tools-cases"),
    ENDPOINT.replace("eu-north-1", "us-east-1"),
    ENDPOINT + "?x=1",
    ENDPOINT.replace("amazonaws.com", "amazonaws.com.example.com"),
    "https://example.com/" + ENDPOINT,
])
def test_the_endpoint_is_our_gateway_only_and_is_never_repeated(url):
    with pytest.raises(ValueError) as error:
        GatewayService(url, "owner")
    assert "ab12cd34ef" not in str(error.value)
    assert check_endpoint(ENDPOINT) == ENDPOINT


def test_an_error_is_one_masked_line():
    http = ConnectionError(f"Client error '403 Forbidden' for url '{ENDPOINT}'\nsecond line")
    assert reason(ExceptionGroup("tasks", [http])) == f"ConnectionError: {mask(str(http))}".replace("\n", " ")
    denied = RpcError(-32002, "arn:aws:sts::111122223333:assumed-role/rl-data-agent/jan.novak@example.com may not use rl-data-tools-ab12cd34ef")
    assert reason(denied) == ("JSON-RPC error -32002: arn:aws:sts::[REDACTED:account-id]:assumed-role/rl-data-agent/<session> "
                              "may not use rl-data-tools-<suffix>")
    assert "<user>" in reason(FileNotFoundError(r"no such file: 'C:\Users\Jan Novak\ca.pem'"))
    cut = reason(RuntimeError("x" * 474 + " 111122223333"))
    assert "1111" not in cut, "masked before it is cut"


def test_masking_keeps_the_evidence_ids():
    ids = ["ev:athena:0a1b2c3d-0000-4000-8000-111122223333", f"ev:dq:validation.type@{BATCH}", "ev:batch:1111222233334444"]
    assert mask_tree(ids) == ids
    assert mask_tree({"evidence_get_batch_summary-abcdefghij": [111122223333, 5, None, True, 0.5]}) == {
        "evidence_get_batch_summary-<suffix>": ["[REDACTED:account-id]", 5, None, True, 0.5]}
