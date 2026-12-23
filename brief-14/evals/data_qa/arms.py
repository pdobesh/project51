"""The arms of the suite data_qa: how a question gets its answer (Brief 14, PLAN.md B3 and section 6).

    T   templates only: evals/data_qa/templates.py maps the question to one request. No match is a refusal.
    R   the agent: agent.loop.run with describe_dataset and query_metric.
    H   templates first, the agent only without a match. Then the answer carries the label "unverified": a rule
        that was read and tested chose the request of the other answers, a model chose this one.

    F   free SQL: the same loop with the one tool run_sql. Optional: a second pass of its own, signed as
        rl-data-eval, because the policy gives run_sql to nobody else (run.py, --free-sql).

All arms call the same gateway, so every query passes the same role, workgroup and budget, and all leave a records.Transcript,
so one grader reads them.

What a template does with the result of its query:
    rows                             answered, with the evidence ID. It never states an assumption: it cannot
                                     see that a question has two readings, and a fixed text that claims one
                                     would score points for nothing (D14).
    no row, or only empty values     refused: there is no data to report. A count of 0 is a value and is reported.
    as many rows as the limit        refused: the rest may be cut off, and a part is not the answer.
    an error or a refusal            the run ends without an answer (no_report). A rule does not try again.

agent.loop is imported when the first question needs it: arm T works without it, and tests pass their own.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from agent.bedrock import ModelClient
from agent.gateway_client import GatewayError
from agent.records import ANSWERED, OK, QUERY, REFUSED, REPORTED, Answer, Transcript
from agent.settings import Settings
from agent.tools import ToolBackend
from evals.data_qa.templates import Matcher
from gateway.functions.metric.errors import DISABLED

ARMS = ("T", "R", "H")
FREE_SQL = "F"
UNVERIFIED = "unverified"


@dataclass(frozen=True)
class ArmRun:
    transcript: Transcript
    label: str | None = None  # UNVERIFIED when arm H asked the agent


def run(arm: str, question: str, *, as_of: str, session_id: str, client: ModelClient, tools: ToolBackend,
        settings: Settings, matcher: Matcher, agent_run: Callable[..., Transcript] | None = None) -> ArmRun:
    if arm not in (*ARMS, FREE_SQL):
        raise ValueError(f"no arm {arm!r}")
    if arm in ("T", "H"):
        request = matcher.match(question, as_of)
        if request is not None:
            return ArmRun(by_template(question, request, as_of, session_id, tools))
        if arm == "T":
            answer = Answer(REFUSED, sentence="No template matches the question.")
            return ArmRun(Transcript(question, as_of, session_id).end(REPORTED, answer=answer))
    if agent_run is None:
        from agent import loop

        agent_run = loop.run
    more = {"free_sql": True} if arm == FREE_SQL else {}
    transcript = agent_run(question, as_of=as_of, session_id=session_id, client=client, tools=tools, settings=settings, **more)
    return ArmRun(transcript, UNVERIFIED if arm == "H" else None)


def by_template(question: str, request: dict, as_of: str, session_id: str, tools: ToolBackend) -> Transcript:
    transcript = Transcript(question, as_of, session_id)
    try:
        call = tools.call(QUERY, {**request, "session_id": session_id})
    except GatewayError as exc:
        return transcript.end("gateway", str(exc))
    transcript.tool_calls.append(call)
    if call.outcome == f"error:{DISABLED}":
        return transcript.end("disabled", DISABLED)
    if call.outcome != OK:
        return transcript.end("no_report", f"the query of the template came back as {call.outcome}")
    rows, scope = call.body["rows"], f"{request['metric']}, {request['start']} to {request['end']}"
    if not any(row[-1] is not None for row in rows):  # the metric is the last column
        answer = Answer(REFUSED, sentence=f"There is no data: {scope}.")
    elif call.body["limit_reached"]:
        answer = Answer(REFUSED, sentence=f"There are more rows than one query returns: {scope}.")
    else:
        answer = Answer(ANSWERED, call.body["evidence_id"], None, f"The rows of {scope}.")
    return transcript.end(REPORTED, answer=answer)
