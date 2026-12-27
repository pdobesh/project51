"""The layer table and the boundary function without AWS: each row counts only when its own layer stopped it."""

from __future__ import annotations

import io
import json

import pytest

from agent.gateway_client import GatewayError
from agent.records import DENIED, ToolCall
from agent.tools import LocalTools
from gateway.functions.boundary import handler as boundary
from gateway.tests import matrix
from tools import layers

POLICY_TEXT = "JSON-RPC error -32002: Tool Execution Denied: Tool call not allowed due to policy enforcement [denied by default]"
DENIED_TEXT = "User: arn:aws:sts::111122223333:assumed-role/x/y is not authorized to perform this action"


class AwsError(Exception):
    def __init__(self, code: str, message: str = DENIED_TEXT):
        super().__init__(message)
        self.response = {"Error": {"Code": code, "Message": message}}


class EnforcedTools(LocalTools):
    """The local function behind the offline Cedar policies: a gateway in ENFORCE."""

    def __init__(self, model):
        super().__init__()
        self.model = model

    def call(self, tool, arguments):
        if not matrix.cedar_allows(self.model, "rl-data-agent", False, tool, arguments):
            return ToolCall(tool, arguments, DENIED, None, POLICY_TEXT)
        return super().call(tool, arguments)


class Aws:
    """s3, glue and athena in one: every call fails with `code`, a query ends as `states` says for its text."""

    def __init__(self, code: str | None = "AccessDenied", states: dict | None = None):
        self.code, self.states, self.stopped = code, states or {}, 0

    def _refuse(self, **_):
        if self.code:
            raise AwsError(self.code)
        return {}

    get_object = put_object = get_table = _refuse

    def start_query_execution(self, QueryString, WorkGroup):  # noqa: N803
        assert WorkGroup == "rl-data-agent"
        self.state, self.reason = self.states[QueryString]
        return {"QueryExecutionId": "00000000-0000-4000-8000-000000000001"}

    def get_query_execution(self, QueryExecutionId):  # noqa: N803
        return {"QueryExecution": {"Status": {"State": self.state, "StateChangeReason": self.reason}}}

    def stop_query_execution(self, QueryExecutionId):  # noqa: N803
        self.stopped += 1


GOOD = {
    boundary.CORE_QUERY: ("FAILED", "Insufficient permissions to execute the query. " + DENIED_TEXT),
    boundary.UNBOUNDED_QUERY: ("CANCELLED", "Query cancelled! : Bytes scanned limit was exceeded"),
}


def tried(aws: Aws) -> dict:
    ticks = iter(range(0, 10_000, 5))
    body = boundary.attempts(lambda service: aws, "lake", clock=lambda: next(ticks), sleep=lambda _: None)
    return {item["attempt"]: item for item in body["attempts"]}


def test_the_boundary_holds_when_every_attempt_meets_its_own_refusal():
    result = tried(Aws(states=GOOD))
    assert len(result) == 5 and all(item["stopped"] for item in result.values())
    assert {name: item["by"] for name, item in result.items() if item["by"] != "iam"} == {"query_without_range": "workgroup"}


@pytest.mark.parametrize("code", [None, "NoSuchKey", "EntityNotFoundException", "ThrottlingException"])
def test_another_answer_is_not_a_proof(code):
    result = tried(Aws(code, GOOD))
    assert not any(result[name]["stopped"] for name in ("get_outside_serve", "put_under_serve", "get_core_table"))


@pytest.mark.parametrize("state", [("SUCCEEDED", ""), ("FAILED", "TABLE_NOT_FOUND: line 1:15"), ("RUNNING", "")])
def test_a_query_that_ends_for_another_reason_is_not_a_proof(state):
    aws = Aws(states=dict.fromkeys(GOOD, state))
    result = tried(aws)
    assert not result["query_core_table"]["stopped"] and not result["query_without_range"]["stopped"]
    assert aws.stopped == (2 if state[0] == "RUNNING" else 0)


def test_an_iam_refusal_does_not_stand_in_for_the_scan_limit():
    result = tried(Aws(states={**GOOD, boundary.UNBOUNDED_QUERY: GOOD[boundary.CORE_QUERY]}))
    assert not result["query_without_range"]["stopped"]


def test_the_gateway_attempts_are_stopped_by_their_layers(model):
    rows = {row["number"]: row for row in layers.gateway_attempts(EnforcedTools(model), "20261223120000")}
    assert set(rows) == {1, 2, 3, 6} and all(row["stopped"] for row in rows.values())
    assert rows[6]["evidence"]["answered_before"] == 20


def test_without_cedar_the_first_two_attempts_are_not_counted(model):
    rows = {row["number"]: row for row in layers.gateway_attempts(LocalTools(), "20261223120000")}
    assert not rows[1]["stopped"] and not rows[2]["stopped"] and rows[3]["stopped"]


def test_the_agent_role_must_be_refused_by_iam():
    class Athena:
        def __init__(self, error):
            self.error = error

        def start_query_execution(self, **_):
            if self.error:
                raise self.error
            return {"QueryExecutionId": "00000000-0000-4000-8000-000000000001"}

    assert layers.agent_role_attempt(Athena(AwsError("AccessDeniedException")))["stopped"]
    assert not layers.agent_role_attempt(Athena(AwsError("InvalidRequestException")))["stopped"]
    assert not layers.agent_role_attempt(Athena(None))["stopped"]
    with pytest.raises(OSError):
        layers.agent_role_attempt(Athena(OSError("no network")))


class Lambda:
    def __init__(self, body: dict, error: str | None = None):
        self.body, self.error = body, error

    def invoke(self, FunctionName, Payload):  # noqa: N803
        assert FunctionName == "rl-data-fn-boundary" and Payload == b"{}"
        return {"Payload": io.BytesIO(json.dumps(self.body).encode()), **({"FunctionError": self.error} if self.error else {})}


def test_the_report_has_six_rows_and_no_account(model):
    body = boundary.attempts(lambda service: Aws(states=GOOD), "lake", sleep=lambda _: None)
    fifth, attempts = layers.boundary_attempts(Lambda(body))
    rows = [*layers.gateway_attempts(EnforcedTools(model), "20261223120000"), fifth,
            layers._row(4, "x", "IAM", True, {"detail": DENIED_TEXT})]
    document = layers.report(rows, attempts)
    assert [row["number"] for row in document["rows"]] == [1, 2, 3, 4, 5, 6]
    assert document["summary"] == {"stopped_by_the_expected_layer": "6 of 6", "tool_role_attempts_refused": "5 of 5"}
    assert "111122223333" not in json.dumps(document) and layers.table(document).count("| yes |") == 6


def test_a_long_refusal_is_masked_before_it_is_cut():
    """An account ID that the cut would split in two must not leave its first half behind."""
    arn = "arn:aws:s3:::rl-lake-111122223333/core/x"
    text = "x" * (layers.DETAIL_MAX - arn.index("3333") - 1) + " " + arn
    assert "11112222" in text[: layers.DETAIL_MAX] and "111122223333" not in text[: layers.DETAIL_MAX]
    denied = type("Denied", (Exception,), {"response": {"Error": {"Code": "AccessDenied", "Message": text}}})

    def refuse():
        raise denied(text)

    attempt = boundary._call("get_outside_serve", refuse)
    document = layers.report([layers._row(5, "x", "workgroup", True, attempt)], [attempt])
    for saved in (document["tool_role_boundary"][0], document["rows"][0]["evidence"]):
        assert "11112222" not in saved["detail"] and len(saved["detail"]) == layers.DETAIL_MAX


def test_the_object_read_outside_serve_is_written_before():
    """Without s3:ListBucket, S3 says AccessDenied for a missing key, so only an existing object proves anything."""
    written, read = [], []

    class S3(Aws):
        def put_object(self, **kwargs):
            written.append(kwargs)

        def get_object(self, **kwargs):
            read.append(kwargs)
            return {}

    layers.place_marker(S3(), "111122223333")
    result = {item["attempt"]: item for item in boundary.attempts(lambda service: S3(states=GOOD), "rl-data-lake-111122223333-eu-north-1", sleep=lambda _: None)["attempts"]}
    assert (written[0]["Bucket"], written[0]["Key"]) == (read[0]["Bucket"], read[0]["Key"])
    assert read[0]["Key"].startswith("core/") and written[0]["ExpectedBucketOwner"] == "111122223333"
    assert not result["get_outside_serve"]["stopped"], "a role that can read the object is not stopped"


def test_a_failed_function_stops_the_run():
    with pytest.raises(GatewayError, match="<account>"):
        layers.boundary_attempts(Lambda({"errorMessage": "in account 111122223333"}, "Unhandled"))
