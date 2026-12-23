"""The live matrix without AWS: what it expects, and how it reads a run. A fake gateway answers the way Briefs 6 and 7
saw the real one answer, and decides with the same policies in cedarpy."""

from __future__ import annotations

import asyncio
import json
import sys
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from gateway import live_matrix
from gateway.live_matrix import MatrixFailed
from gateway.tests import matrix
from triage_agent.tests.test_gateway_client import ENDPOINT, IAM_TEXT, POLICY_TEXT, SCHEMA_TEXT, RpcError, answer

AGENT, EVAL = "rl-data-agent", "rl-data-eval"
ROWS = {row["id"]: row for row in matrix.load()}
OTHER_TYPE, OTHER_TOOL = {13, 14, 15, 16}, {17, 18, 19}
STAMP = "2026-12-30T08:01:00Z"


@pytest.fixture(scope="module", autouse=True)
def templates_read_once():
    """matrix.ask() renders the templates for every call; these tests ask some four hundred times."""
    with pytest.MonkeyPatch.context() as patch:
        text = matrix.policies()
        patch.setattr(matrix, "policies", lambda: text)
        yield


class FakeGateway:
    """ENFORCE. `silent`: the calls with another type or another tool are refused without asking the engine."""

    def __init__(self, principal: str = AGENT, silent: tuple[str, ...] = ()):
        self.principal, self.silent = principal, silent
        self.messages: list[str] = []
        self.calls: list[str] = []

    @asynccontextmanager
    async def connect(self, endpoint, profile):
        yield self

    async def call_tool(self, name: str, arguments: dict):
        self.calls.append(name)
        tool = name.removeprefix("evidence___")
        if tool not in matrix.ARGUMENTS and "tool" in self.silent:
            raise RpcError(-32602, f"Unknown tool: {name}")
        if live_matrix.never_seen({"tool": tool, "input": arguments}) and tool in matrix.ARGUMENTS and "type" in self.silent:
            return answer(text=SCHEMA_TEXT, error=True)
        allowed, _ = matrix.ask(matrix.role_arn(self.principal), name, arguments)
        self.log(allowed)
        if not allowed:
            raise RpcError(-32002, POLICY_TEXT)
        return answer({"error": "unknown_source" if "source" in arguments else "unknown_batch", "retryable": False})

    def log(self, allowed: bool, principal: str | None = None) -> None:
        word, decision = ("completed", "ALLOW") if allowed else ("denied request", "DENY")
        self.messages.append(json.dumps({"body": {"log": f"Policy evaluation {word}", "policy": {
            "decision": decision, "reason": "r", "determiningPolicies": ["evidence_get_batch_summary-abcdefghij"] if allowed else [],
            "principal": {"entityId": matrix.role_arn(principal or self.principal)}}}}))

    # the two calls of the CloudWatch Logs client
    def start_query(self, **_):
        return {"queryId": "q"}

    def get_query_results(self, queryId):  # noqa: N803
        return {"status": "Complete", "results": [[{"field": "@timestamp", "value": "t"}, {"field": "@message", "value": m}] for m in self.messages]}


def run(gateway: FakeGateway) -> list[dict]:
    planned = live_matrix.plan_rows(gateway.principal)
    return asyncio.run(live_matrix.run("owner", planned, ENDPOINT, gateway, connection=gateway.connect, wait=0))


def ran(rows: list[dict]) -> dict[int, dict]:
    return {row["id"]: row for row in rows if "expected" in row}


# --- what is expected -----------------------------------------------------------------------------------


def test_the_expectation_is_the_offline_decision():
    for item in live_matrix.plan_rows():
        allowed = ROWS[item["id"]]["expected"] == "allow"
        assert ("ALLOW" in item["expected"]["decision"]) == allowed, item["id"]
        assert all(response.startswith("denied:") != allowed for response in item["expected"]["response"]), item["id"]


def test_only_calls_that_nobody_has_sent_yet_leave_two_answers_open():
    """A missing argument is not one of them: Brief 7 saw it refused by the policy in ENFORCE."""
    open_rows = {item["id"] for item in live_matrix.plan_rows() if len(item["expected"]["decision"]) > 1}
    assert open_rows == OTHER_TYPE | OTHER_TOOL
    strict = next(item for item in live_matrix.plan_rows() if item["id"] == 12)
    assert strict["expected"] == {"response": ["denied:policy"], "decision": ["DENY"]}


# --- a run ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("silent", [(), ("tool",), ("type",)], ids=["engine-asked", "tool-unknown", "type-refused"])
def test_a_gateway_that_behaves_as_seen_passes_every_row(silent):
    gateway = FakeGateway(silent=silent)
    rows = ran(run(gateway))
    assert set(rows) == {row for row in ROWS if ROWS[row]["principal"] == AGENT} and len(gateway.calls) == len(rows)
    assert [row for row in rows.values() if not row["passed"]] == []
    without_event = {row for row in rows if rows[row]["observed"]["decision"] is None}
    assert without_event == {(): set(), ("tool",): OTHER_TOOL, ("type",): OTHER_TYPE}[silent]
    assert rows[1]["observed"]["response"] == "error:unknown_batch" and rows[9]["observed"]["response"] == "denied:policy"


def test_the_evaluation_role_reaches_no_tool():
    rows = ran(run(FakeGateway(EVAL)))
    assert set(rows) == {20, 21, 22} and all(row["passed"] and row["observed"]["decision"] == "DENY" for row in rows.values())


def test_a_policy_that_lets_too_much_through_fails_its_rows(monkeypatch):
    gateway = FakeGateway()
    decide = matrix.ask
    monkeypatch.setattr(live_matrix.matrix, "decide", lambda row: decide(matrix.role_arn(row["principal"]), f"evidence___{row['tool']}", row["input"]))
    monkeypatch.setattr(matrix, "ask", lambda arn, action, arguments: (True, []) if arguments.get("days") == 15 else decide(arn, action, arguments))
    rows = ran(run(gateway))
    assert [row for row in rows if not rows[row]["passed"]] == [9] and rows[9]["observed"]["decision"] == "ALLOW"


def test_a_refusal_of_an_unexpected_form_fails_the_row_and_keeps_its_text():
    gateway = FakeGateway()
    original = gateway.call_tool

    async def call_tool(name, arguments):
        if name == "evidence___run_sql":
            raise RpcError(-32000, "something new")
        return await original(name, arguments)

    gateway.call_tool = call_tool
    rows = ran(run(gateway))
    assert [row for row in rows if not rows[row]["passed"]] == [17]
    assert rows[17]["observed"]["response"] == "denied:other" and "something new" in rows[17]["observed"]["detail"]


def test_another_caller_in_the_log_fails_the_row():
    gateway = FakeGateway()
    original = gateway.log
    gateway.log = lambda allowed: original(allowed, principal="rl-data-agent-2")
    assert not any(row["passed"] for row in ran(run(gateway)).values())


@pytest.mark.parametrize("change", [
    lambda messages: messages.append(messages[0]),
    lambda messages: messages.pop(),
    lambda messages: messages.clear(),
], ids=["one-more", "one-less", "none"])
def test_calls_and_events_that_do_not_fit_stop_the_run(change):
    gateway = FakeGateway()
    original = gateway.get_query_results

    def get_query_results(queryId):  # noqa: N803
        messages, gateway.messages = gateway.messages, list(gateway.messages)
        change(gateway.messages)
        result = original(queryId)
        gateway.messages = messages
        return result

    gateway.get_query_results = get_query_results
    with pytest.raises(MatrixFailed, match="cannot be matched"):
        run(gateway)


def test_events_are_matched_in_time_order_or_not_at_all():
    a, b = {"decision": "ALLOW"}, {"decision": "DENY"}
    assert live_matrix.match(["ok", "denied:schema", "denied:policy"], [a, b]) == [a, None, b]
    assert live_matrix.match(["ok", "denied:schema"], [a, b]) == [a, b]
    with pytest.raises(MatrixFailed):  # either of the two kinds could be the silent one
        live_matrix.match(["ok", "denied:schema", "denied:other"], [a, b])


def test_a_principal_without_a_row_stops_before_the_connection():
    with pytest.raises(MatrixFailed, match="no row"):
        run(FakeGateway("claude-ro"))


def test_the_log_is_read_until_every_call_has_its_event():
    gateway, slept = FakeGateway(), []
    for _ in range(2):
        gateway.log(True)

    def sleep(seconds):
        slept.append(seconds)
        gateway.log(False)

    assert len(live_matrix.read_events(gateway, 0, 4, wait=60, sleep=sleep)) == 4 and slept == [10, 10]
    assert live_matrix.parse_events(["no json", "[]", json.dumps({"body": {"log": "Started processing request"}})]) == []


# --- the gateway and the report --------------------------------------------------------------------------------


def control(mode: str | None) -> SimpleNamespace:
    def item(name):
        return {"name": name, "gatewayId": name + "-ab12cd34ef"}

    detail = {"gatewayUrl": ENDPOINT, **({"policyEngineConfiguration": {"mode": mode}} if mode else {})}
    first, second = {"items": [item("rl-tools-cases")], "nextToken": "n"}, {"items": [item("rl-data-tools")]}
    return SimpleNamespace(
        list_gateways=lambda nextToken=None: second if nextToken else first,  # noqa: N803
        get_gateway=lambda gatewayIdentifier: detail,  # noqa: N803
    )


def test_only_a_gateway_in_enforce_is_called():
    assert live_matrix.lookup_gateway(control("ENFORCE")) == ENDPOINT
    for mode in ("LOG_ONLY", None):
        with pytest.raises(MatrixFailed, match="not ENFORCE") as stopped:
            live_matrix.lookup_gateway(control(mode))
        assert "ab12cd34ef" not in str(stopped.value)
    nobody = control("ENFORCE")
    nobody.list_gateways = lambda **_: {"items": []}
    with pytest.raises(MatrixFailed):
        live_matrix.lookup_gateway(nobody)


@pytest.fixture
def aws(monkeypatch):
    """start(gateway, mode) puts a fake boto3 and the fake connection in place."""

    def start(gateway: FakeGateway, mode: str = "ENFORCE") -> None:
        clients = {"sts": SimpleNamespace(get_caller_identity=lambda: {"Arn": matrix.role_arn(gateway.principal, session="jan")}),
                   "bedrock-agentcore-control": control(mode), "logs": gateway}
        session = lambda profile_name, region_name: SimpleNamespace(client=clients.__getitem__)  # noqa: E731
        monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(Session=session))
        monkeypatch.setattr(live_matrix.run, "__kwdefaults__", {"connection": gateway.connect, "wait": 0})

    return start


def test_the_saved_report_is_masked_complete_and_never_replaced(aws, capsys, monkeypatch, tmp_path):
    aws(FakeGateway())
    save = live_matrix.save
    monkeypatch.setattr(live_matrix, "save", lambda document: save(document, tmp_path))
    assert live_matrix.main(["--profile", "owner", "--save"]) == 0
    (path,) = tmp_path.iterdir()
    text, printed = path.read_text(encoding="utf-8"), capsys.readouterr().out
    for secret in ("111122223333", "ab12cd34ef", "abcdefghij", "owner", "jan"):
        assert secret not in text and secret not in printed, secret
    document = json.loads(text)
    assert path.name.startswith("enforce-rl-data-agent-") and document["mode"] == "ENFORCE"
    assert document["summary"] == {"run": 19, "passed": 19, "not_run": 9} and len(document["rows"]) == len(ROWS)
    with pytest.raises(FileExistsError):
        save(document, tmp_path)


def test_a_failed_row_is_printed_and_gives_exit_code_1(aws, capsys):
    gateway = FakeGateway()
    original = gateway.log
    gateway.log = lambda allowed: original(allowed, principal="someone")
    aws(gateway)
    assert live_matrix.main(["--profile", "owner"]) == 1
    printed = capsys.readouterr().out
    assert "row  1  FAIL  observed ALLOW, error:unknown_batch  expected ALLOW" in printed and "0 of 19 rows" in printed


def test_a_gateway_in_log_only_gets_no_call(aws, capsys):
    gateway = FakeGateway()
    aws(gateway, "LOG_ONLY")
    assert live_matrix.main(["--profile", "owner", "--save"]) == 1
    assert "mode LOG_ONLY" in capsys.readouterr().err and gateway.calls == []


def test_an_iam_refusal_is_one_masked_line(aws, capsys):
    gateway = FakeGateway()

    @asynccontextmanager
    async def refused(endpoint, profile):
        raise ExceptionGroup("tasks", [RpcError(-32002, f"{IAM_TEXT} on {endpoint}")])
        yield

    gateway.connect = refused
    aws(gateway)
    assert live_matrix.main(["--profile", "owner"]) == 1
    said = capsys.readouterr()
    assert said.out == "" and said.err.startswith("FAILED: JSON-RPC error -32002: Authorization error") and "ab12cd34ef" not in said.err


def test_the_principal_comes_from_the_caller_arn():
    assert live_matrix.principal_of("arn:aws:sts::111122223333:assumed-role/rl-data-agent/session") == AGENT
    assert live_matrix.principal_of("arn:aws:iam::111122223333:user/claude-ro") == "claude-ro"
    with pytest.raises(MatrixFailed) as stopped:
        live_matrix.principal_of("arn:aws:iam::111122223333:root")
    assert "111122223333" not in str(stopped.value)


def test_a_dry_run_prints_every_row_without_aws(capsys, monkeypatch):
    monkeypatch.setitem(sys.modules, "boto3", None)
    assert live_matrix.main(["--dry-run"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == len(ROWS) and "decision DENY, response denied:policy" in lines[8]
