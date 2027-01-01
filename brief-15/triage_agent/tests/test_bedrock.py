"""The live client when the network, a proxy or the service gives no answer. No AWS, and nothing sleeps."""

from __future__ import annotations

import pytest

from triage_agent import bedrock, data_triage
from triage_agent.bedrock import BACKOFF_S, LiveClient, Throttled, Unreachable
from triage_agent.tests.scripted import turn

ANSWER = turn(text="yes")
TEXT = "arn:aws:sts::111122223333:assumed-role/rl-data-agent/jan is not reachable"


def network_error(name: str) -> Exception:
    """A stand-in for a botocore error without a response; CI has no botocore."""
    return type(name, (Exception,), {"response": None})(TEXT)


class AwsError(Exception):
    """The shape of botocore's ClientError."""

    def __init__(self, code: str | None, status: int = 400):
        super().__init__(TEXT)
        self.response = {"Error": {"Code": code, "Message": TEXT}, "ResponseMetadata": {"HTTPStatusCode": status}}


class Live:
    """A LiveClient with these replies of the service, one after the other."""

    def __init__(self, *replies: object):
        self.replies, self.slept, self.said, self.sent = list(replies), [], [], []
        self.client = LiveClient(None, "eu-north-1", sleep=self.slept.append, clock=lambda: 0.0, runtime=self, log=self.said.append)

    def converse(self, **request) -> dict:  # of the runtime
        self.sent.append(request)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    def ask(self) -> bedrock.Call:
        return self.client.converse({"a": 1})


NO_ANSWER = [
    *[(network_error(name), Unreachable, name) for name in bedrock.TRANSPORT],
    *[(AwsError(code), Throttled, code) for code in bedrock.RETRYABLE],
    (AwsError("503", 503), Unreachable, "HTTP 503"),  # botocore's code for a page of a proxy
    (AwsError(None, 502), Unreachable, "HTTP 502"),
    ({"ResponseMetadata": {"HTTPStatusCode": 200}}, Unreachable, "not one of the model"),  # a page of a proxy with status 200
]


@pytest.mark.parametrize(("reply", "error", "name"), NO_ANSWER, ids=[name for _, _, name in NO_ANSWER])
def test_a_call_without_an_answer_is_made_again_and_then_given_up(reply, error, name):
    live = Live(reply, ANSWER)
    call = live.ask()
    assert call.response == ANSWER and call.throttle_retries == 1 and live.slept == [1]
    assert len(live.said) == 1 and name in live.said[0] and "arn:" not in live.said[0]

    live = Live(*[reply] * (len(BACKOFF_S) + 1), ANSWER)
    with pytest.raises(error, match=name) as stopped:
        live.ask()
    assert live.slept == list(BACKOFF_S) and live.replies == [ANSWER], "the number of attempts has a limit"
    assert "arn:" not in str(stopped.value) and "111122223333" not in str(stopped.value)


@pytest.mark.parametrize("error", [AwsError("AccessDeniedException", 403), AwsError("ExpiredTokenException", 403), AwsError("ValidationException"),
                                   network_error("NoCredentialsError"), KeyError("x")])
def test_what_another_attempt_cannot_repair_is_raised_at_once(error):
    live = Live(error)
    with pytest.raises(type(error)) as raised:
        live.ask()
    assert raised.value is error and live.slept == []


def test_the_text_of_a_model_error_is_recorded_without_an_arn():
    live = Live(AwsError(bedrock.MODEL_ERROR, 424))
    assert live.ask().response == {"error": {"code": bedrock.MODEL_ERROR, "message": "<arn> is not reachable"}} and live.slept == []


def test_a_refusal_is_recorded_only_when_the_request_holds_an_answer_of_the_model():
    """It would be refused every time, so a run of the evaluation would never get past this trial."""
    question, answer = {"role": "user", "content": [{"text": "x"}]}, {"role": "assistant", "content": [{"text": "yes"}]}
    first, later = {"messages": [question]}, {"messages": [question, answer, question]}
    live = Live(AwsError("ValidationException"))
    assert live.client.converse(later).response == {"error": {"code": "ValidationException", "message": "<arn> is not reachable"}}
    assert live.slept == [] and len(live.said) == 1 and "arn:" not in live.said[0]
    for request, code in ((first, "ValidationException"), (later, "AccessDeniedException")):
        with pytest.raises(AwsError):
            Live(AwsError(code)).client.converse(request)


def test_the_service_gets_exactly_the_request_that_is_recorded():
    """bedrock.py is not in the configuration hash, and a replay sees only the hash of the request."""
    live, messages = Live(AwsError("ThrottlingException"), ANSWER), [{"role": "user", "content": [{"text": "x"}]}]
    call = live.client.converse(data_triage.build_request(messages, data_triage.tool_specs()))
    wanted = data_triage.build_request(messages, data_triage.tool_specs())
    assert live.sent == [wanted, wanted] and call.request_sha256 == bedrock.request_sha256(wanted)


def test_an_answer_without_a_message_is_still_an_answer():
    """The service may stop for a reason of its own; then the trial ends as no_proposal and is not made again."""
    reply = {"stopReason": "content_filtered", "usage": {"inputTokens": 10, "outputTokens": 0}}
    assert Live(reply).ask().response == reply
