"""The clients under the agent: masking, the Converse client, the gateway's answers and the tool backends."""

from __future__ import annotations

import contextlib
import json
from types import SimpleNamespace

import pytest

from agent import gateway_client, settings
from agent.bedrock import (BACKOFF_S, MIN_INTERVAL_S, RETRYABLE, TRANSPORT, LiveClient, PromptDrift, RecordingClient, ReplayClient,
                           ReplayExhausted, Throttled, Unreachable)
from agent.gateway_client import GatewayError, Refused
from agent.masking import mask, mask_tree
from agent.records import DENIED, OK, Answer, ToolCall, Transcript
from agent.tools import GatewayTools, LocalTools, RecordingTools, ReplayTools, answer_of

EVIDENCE = "ev:athena:00000000-0000-4000-8000-000000000001"
CALL = {"metric": "drill_runs", "dimensions": [], "start": "2026-12-14", "end": "2026-12-20", "limit": 50, "session_id": "test-session-1"}


# --- masking ------------------------------------------------------------------------------------


def test_masking_keeps_evidence_ids_and_hides_the_rest():
    text = f"role arn:aws:sts::111122223333:assumed-role/x, request 0a1b2c3d-0000-4000-8000-1234567890ab, gateway rl-data-tools-ab12cd34ef, {EVIDENCE}"
    assert mask(text) == f"role arn:aws:sts::<account>:assumed-role/x, request <request-id>, gateway rl-data-tools-<suffix>, {EVIDENCE}"
    assert mask("key " + "AKIA" + "A" * 16) == "key <access-key-id>"
    assert mask_tree({"a": ["111122223333", 5, None, True]}) == {"a": ["<account>", 5, None, True]}
    assert mask(mask(text)) == mask(text)


@pytest.mark.parametrize(("text", "masked"), [
    ("arn:aws:sts::111122223333:assumed-role/rl-data-agent/jan.novak@example.com is not allowed", "arn:aws:sts::<account>:assumed-role/rl-data-agent/<session> is not allowed"),
    ("arn:aws:iam::111122223333:user/people/jan", "arn:aws:iam::<account>:user/<user>"),
    ("write to jan.novak@example.com.", "write to <email>."),
    (r"No such file: 'C:\Users\Jan Novak\.x'", r"No such file: 'C:\Users\<user>\.x'"),
    ("/c/Users/jan/x and /home/jan/x", "/c/Users/<user>/x and /home/<user>/x"),
    ("/mnt/c/Users/jan/x, file:///home/jan/x", "/mnt/c/Users/<user>/x, file:///home/<user>/x"),
    ("//wsl.localhost/Ubuntu/home/jan/x", "//wsl.localhost/Ubuntu/home/<user>/x"),
    (r"\\wsl$\Ubuntu-24.04\home\jan\x", r"\\wsl$\Ubuntu-24.04\home\<user>\x"),
    ("engine rl_data_tools-ab12cd34ef, policy metric_query_metric_agent-ab_2cd34ef", "engine rl_data_tools-<suffix>, policy metric_query_metric_agent-<suffix>"),
    ("rl_serve.srv_tool_calls, metric_query_metric, a/b/home/x, 2026-12-23", "rl_serve.srv_tool_calls, metric_query_metric, a/b/home/x, 2026-12-23"),
])
def test_masking_hides_people_and_the_policy_engine(text, masked):
    assert mask(text) == masked and mask(masked) == masked


def test_a_sha256_and_a_plain_number_stay():
    digest = "e8ddff0ed2fd9c1701d6564bac73dac7dbeecf477fec1b8dc954d81f2ea3e154"
    assert mask(digest) == digest and mask_tree({"rows": [[111122223333]]}) == {"rows": [[111122223333]]}


@pytest.mark.parametrize("text", [
    "0.123456789012", "-12.123456789012", "share 0.123456789012.", '{"value":0.123456789012}', "[1.5,2.123456789012]",
])
def test_a_number_with_twelve_decimal_places_stays(text):
    assert mask(text) == text


@pytest.mark.parametrize(("text", "masked"), [
    ("arn:aws:iam::111122223333:role/x", "arn:aws:iam::<account>:role/x"),
    ("account.111122223333", "account.<account>"),
    ("the account is 111122223333.", "the account is <account>."),
    ("see step 2. 111122223333", "see step 2. <account>"),
    ("s3.eu-central-1.111122223333", "s3.eu-central-1.<account>"),
    ("1.111122223333.dkr.ecr", "1.<account>.dkr.ecr"),
    ("v1.2.111122223333", "v1.2.<account>"),
    (".111122223333", ".<account>"),
    ("111122223333.444455556666", "<account>.<account>"),
])
def test_an_account_id_after_a_dot_is_masked(text, masked):
    assert mask(text) == masked and mask(masked) == masked


# --- the Converse client --------------------------------------------------------------------------


class AwsError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.response = {"Error": {"Code": code, "Message": "in account 111122223333"}}


class Runtime:
    def __init__(self, *answers):
        self.answers, self.requests = list(answers), []

    def converse(self, **request):
        self.requests.append(request)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


class Time:
    def __init__(self):
        self.now, self.slept = 0.0, []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def response(text: str) -> dict:
    return {"output": {"message": {"role": "assistant", "content": [{"text": text}]}}, "stopReason": "end_turn",
            "usage": {"inputTokens": 10, "outputTokens": 2}, "metrics": {"latencyMs": 400}, "ResponseMetadata": {"RequestId": "x"}}


def live(*answers) -> tuple[LiveClient, Time]:
    clock = Time()
    return LiveClient("unused", "eu-north-1", runtime=Runtime(*answers), sleep=clock.sleep, clock=clock), clock


def test_live_calls_keep_the_pace_and_only_the_documented_fields():
    client, clock = live(response("account 111122223333"), response("b"))
    first = client.converse({"q": 1})
    client.converse({"q": 2})
    assert clock.slept == [MIN_INTERVAL_S]
    assert set(first.response) == {"output", "stopReason", "usage"} and first.latency_ms == 400
    assert first.response["output"]["message"]["content"][0]["text"] == "account <account>"


def test_throttling_is_retried_and_counted_and_then_given_up():
    client, clock = live(AwsError("ThrottlingException"), AwsError("ServiceUnavailableException"), response("ok"))
    assert client.converse({}).throttle_retries == 2 and clock.slept == [1, 2]
    client, _ = live(*[AwsError("ThrottlingException")] * (len(BACKOFF_S) + 1))
    with pytest.raises(Throttled):
        client.converse({})


@pytest.mark.parametrize("code", RETRYABLE)
def test_every_retryable_error_is_tried_again(code):
    client, clock = live(AwsError(code), response("ok"))
    call = client.converse({})
    assert call.throttle_retries == 1 and clock.slept == [1] and call.response["usage"]["inputTokens"] == 10


def test_the_retried_errors_are_these():
    assert set(RETRYABLE) == {"ThrottlingException", "ServiceUnavailableException", "InternalServerException",
                              "ModelNotReadyException", "ModelTimeoutException"}


def network_error(name: str) -> Exception:
    """A stand-in for a botocore error without a response; CI has no botocore."""
    return type(name, (Exception,), {"response": None})("no route")  # as botocore 1.45 has it


@pytest.mark.parametrize("name", TRANSPORT)
def test_a_network_error_is_tried_again_and_then_given_up(name):
    client, clock = live(network_error(name), response("ok"))
    assert client.converse({}).throttle_retries == 1 and clock.slept == [1]
    client, clock = live(*[network_error(name) for _ in range(len(BACKOFF_S) + 1)])
    with pytest.raises(Unreachable, match=name):
        client.converse({})
    assert [s for s in clock.slept if s != MIN_INTERVAL_S] == list(BACKOFF_S)


def test_the_retried_network_errors_are_these():
    assert set(TRANSPORT) == {"SSLError", "EndpointConnectionError", "ConnectionClosedError", "ReadTimeoutError", "ConnectTimeoutError", "ProxyConnectionError"}


def test_another_error_without_a_code_is_raised_at_once():
    client, clock = live(network_error("NoCredentialsError"))
    with pytest.raises(Exception, match="no route"):
        client.converse({})
    assert clock.slept == []


def test_a_model_error_is_an_answer_and_another_aws_error_is_raised():
    client, _ = live(AwsError("ModelErrorException"), AwsError("AccessDeniedException"))
    assert client.converse({}).response == {"error": {"code": "ModelErrorException", "message": "in account <account>"}}
    with pytest.raises(AwsError):
        client.converse({})


def test_a_replay_gives_the_recorded_calls_and_refuses_another_request():
    recorder = RecordingClient(live(response("a"), response("b"))[0])
    calls = [recorder.converse({"q": n}) for n in (1, 2)]
    records = json.loads(json.dumps(recorder.records))
    replay = ReplayClient(records)
    assert [replay.converse({"q": n}) for n in (1, 2)] == calls and replay.remaining == 0
    with pytest.raises(ReplayExhausted):
        replay.converse({"q": 3})
    with pytest.raises(PromptDrift):
        ReplayClient(records).converse({"q": 9})


def test_the_settings_are_complete_and_stay_in_the_region():
    loaded = settings.load()
    assert loaded.region == "eu-north-1" and not loaded.model_id.startswith(("eu.", "us.", "global."))
    assert loaded.max_model_calls > 3 and loaded.max_tokens_per_run > 0


# --- what the gateway answers -----------------------------------------------------------------------


def result(text: str | None = None, *, error: bool = False, structured: dict | None = None):
    blocks = [] if text is None else [SimpleNamespace(type="text", text=text)]
    return SimpleNamespace(content=blocks, is_error=error, structured_content=structured)


class RpcError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def test_the_endpoint_is_our_gateway_only():
    good = "https://rl-data-tools-ab12cd34ef.gateway.bedrock-agentcore.eu-north-1.amazonaws.com/mcp"
    assert gateway_client.check_endpoint(good) == good
    for bad in (None, "", good.replace("rl-data-tools", "rl-tools-cases"), good.replace("eu-north-1", "us-east-1"), good + "?x=1", good.replace("https", "http")):
        with pytest.raises(ValueError):
            gateway_client.check_endpoint(bad)
    assert gateway_client.expected_tools() == ["metric___describe_dataset", "metric___query_metric"]
    assert gateway_client.expected_tools(free_sql=True) == ["metric___describe_dataset", "sql___run_sql"]


def test_a_body_comes_as_structured_content_or_as_one_json_text():
    assert gateway_client.read_result(result(structured={"a": 1})) == {"a": 1}
    assert gateway_client.read_result(result('{"a": 1}')) == {"a": 1}
    for broken in (result("not json"), result(), result("[1]")):
        with pytest.raises(GatewayError):
            gateway_client.read_result(broken)


@pytest.mark.parametrize(("text", "kind"), [
    ("Tool Execution Denied: Tool call not allowed due to policy enforcement [No policy applies to the request (denied by default).]", "policy"),
    ("ValidationException - Missing required field(s): limit", "schema"),
    ("Input validation error: limit is not of type integer", "schema"),
    ("Authorization error - Insufficient permissions", "iam"),
])
def test_a_refusal_is_told_by_its_text_however_it_arrives(text, kind):
    with pytest.raises(Refused) as as_result:
        gateway_client.read_result(result(text, error=True))
    group = ExceptionGroup("tasks", [RuntimeError("x"), RpcError(-32002, text)])
    as_exception = gateway_client.refusal_of(group)
    assert as_result.value.kind == kind and isinstance(as_exception, Refused) and as_exception.kind == kind


def test_other_errors_are_not_refusals():
    assert isinstance(gateway_client.refusal_of(RpcError(-32603, "internal error for 111122223333")), GatewayError)
    assert "111122223333" not in str(gateway_client.refusal_of(RpcError(-32603, "internal error for 111122223333")))
    assert gateway_client.refusal_of(TimeoutError()) is None
    with pytest.raises(GatewayError):
        gateway_client.read_result(result("the function timed out", error=True))


# --- the tool backends --------------------------------------------------------------------------------


def test_the_local_backend_runs_the_real_function():
    tools = LocalTools()
    described, queried = tools.call("describe_dataset", {}), tools.call("query_metric", CALL)
    assert described.outcome == queried.outcome == OK and queried.body["rows"] == [[7]]
    refused = tools.call("query_metric", {**CALL, "metric": "revenue"})
    assert refused.outcome == "error:unknown_metric" and refused.body["metrics"]


def test_a_body_of_an_unknown_shape_ends_the_run():
    with pytest.raises(GatewayError):
        answer_of("query_metric", CALL, {"error": "new code", "retryable": False}, 0)


def test_a_tool_replay_ignores_the_session_and_nothing_else():
    recorder = RecordingTools(LocalTools())
    call = recorder.call("query_metric", CALL)
    records = json.loads(json.dumps(recorder.records))
    replayed = ReplayTools(records).call("query_metric", {**CALL, "session_id": "another-session"})
    assert replayed.body == call.body and replayed.outcome == OK
    with pytest.raises(PromptDrift):
        ReplayTools(records).call("query_metric", {**CALL, "limit": 5})
    used = ReplayTools(records)
    used.call("query_metric", CALL)
    with pytest.raises(ReplayExhausted):
        used.call("query_metric", CALL)


def test_a_gateway_error_is_recorded_and_raised_again():
    class Broken:
        def call(self, tool, arguments):
            raise GatewayError("internal error in 111122223333")

    recorder = RecordingTools(Broken())
    with pytest.raises(GatewayError):
        recorder.call("query_metric", CALL)
    assert "111122223333" not in json.dumps(recorder.records)
    with pytest.raises(GatewayError, match="<account>"):
        ReplayTools(recorder.records).call("query_metric", CALL)


# --- the transcript ------------------------------------------------------------------------------------


def test_the_answer_points_at_a_query_of_the_same_run():
    call = LocalTools().call("query_metric", CALL)
    run = Transcript("q", "2026-12-21", "test-session-1", tool_calls=[ToolCall("query_metric", CALL, DENIED, None, "x"), call])
    run.end("reported", answer=Answer("answered", call.body["evidence_id"]))
    assert run.answered_query() is call and run.bytes_scanned == [3_000_000]
    run.answer = Answer("answered", "ev:athena:00000000-0000-4000-8000-000000000009")
    assert run.answered_query() is None
    with pytest.raises(ValueError):
        run.end("no_report", answer=Answer("refused"))


class DirectPortal:
    """Stands for anyio's blocking portal: CI has no anyio."""

    def __init__(self, error: Exception):
        self.error = error

    def call(self, function, *args):
        raise self.error


def test_a_transport_that_failed_is_a_gateway_error_and_closing_does_not_replace_the_stop():
    tools = GatewayTools("https://rl-data-tools-ab12cd34ef.gateway.bedrock-agentcore.eu-north-1.amazonaws.com/mcp", "p")
    failed = ExceptionGroup("tasks", [ExceptionGroup("tasks", [OSError("account 111122223333")])])
    tools._portal, tools._client = DirectPortal(failed), SimpleNamespace(call_tool=None)

    def close():
        raise failed

    tools._stack = contextlib.ExitStack()
    tools._stack.callback(close)
    with pytest.raises(KeyError):  # not the ExceptionGroup of the close
        with contextlib.ExitStack() as stack:
            stack.push(tools)
            with pytest.raises(GatewayError, match="^the connection to the gateway failed: OSError$"):
                tools.call("query_metric", CALL)
            raise KeyError("the stop")
    assert tools._stack is None
