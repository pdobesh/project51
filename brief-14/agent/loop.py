"""The agent loop: one question, the two tools of the data gateway, one report (Brief 14, PLAN.md A9, D12 to
D15; the loop of Brief 6, project50 agent/local.py).

    run(question, as_of=..., session_id=..., client=..., tools=...) -> records.Transcript

With free_sql=True (arm F of the evaluation, never ask.py) the same loop runs with prompt_sql.md and the one tool
run_sql in place of the two.

The model calls describe_dataset and query_metric, gets their results back and ends with report_answer.
Every ending is one of records.ENDINGS. Checked after each model call, in this order: model_error,
token_budget, unknown_tool, the report (reported or bad_report), no_report, step_budget. Only then do the
tools run, in the order the model asked for them; there a run can end as disabled or gateway.

What the code decides and the model does not:
  - session_id is written into every query, over whatever the model sent, and is never in a request.
  - Dates: the task text lists the periods a question may mean (agent/periods.py).
  - A refusal of the gateway comes back as one fixed text. Its real text can name the policy or the role; it
    stays in the transcript.
  - A query result comes back without its SQL, parameters and bytes scanned: they cost tokens in every later
    call and answer no question. They stay in the transcript.

A request depends only on the question, as_of, the settings, prompt.md, the tool schema, the model's own
answers and the tool results. No clock, no session_id and nothing random, so a replay rebuilds it byte by byte.

read_report() holds the rules of a report. They exist so that code alone can grade a run (D13 to D15): one
status, and rows if and only if the status is answered. A report that breaks one ends the run as bad_report;
the model gets no second try, because a run that needs one is a finding of the evaluation.

Anything else a client raises (still throttled, no access, a stale recording) is not an ending: it says
nothing about the agent, so it goes to the caller.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from agent import periods
from agent.bedrock import Call, ModelClient
from agent.gateway_client import GatewayError
from agent.masking import mask
from agent.records import ANSWERED, DENIED, OK, QUERIES, REPORT, REPORTED, STATUSES, Answer, Step, ToolCall, Transcript
from agent.settings import Settings
from agent.settings import load as load_settings
from agent.tools import ToolBackend
from gateway.functions.metric.errors import DISABLED
from gateway.functions.sql.tool_schema import PATH as SQL_TOOLS_SCHEMA
from semantic.tool_schema import PATH as TOOLS_SCHEMA
from semantic.tool_schema import model_facing

PROMPT = Path(__file__).with_name("prompt.md")
SQL_PROMPT = Path(__file__).with_name("prompt_sql.md")
SECTION = re.compile(r"^<!-- (\w+) -->$", re.MULTILINE)
TASK_FIELDS = ("as_of", "periods", "question")

NOT_SHOWN = frozenset({"sql", "parameters", "bytes_scanned"})
REFUSAL = {
    "error": "denied",
    "retryable": False,
    "message": "The gateway refused this call. It names something the data product does not offer, or an argument is missing or has the wrong type.",
}

# What a small model writes when it means "nothing". Read as text, "none" would count as a stated assumption.
NOTHING = ("", "none", "null", "n/a")

REPORT_DESCRIPTION = "Report the result. Call it exactly once, alone, as the last step, after every query has returned."
REPORT_PROPERTIES = {
    "status": {
        "type": "string",
        "enum": list(STATUSES),
        "description": "answered: a query returned the rows that answer the question. refused: the data product cannot answer it. needs_clarification: you ask which reading of the question is meant.",
    },
    "evidence_id": {
        "type": "string",
        "description": "With status answered only, and required there: the evidence_id of the one query whose rows are the answer, copied exactly.",
    },
    "assumption": {
        "type": "string",
        "description": "The reading you chose, with its dates, when the question can be read in more than one way. Leave it out when the question has one clear meaning.",
    },
    "sentence": {
        "type": "string",
        "description": "One sentence for the person who asked: the answer, the reason for the refusal, or your question.",
    },
}


class BadReport(Exception):
    """report_answer broke a rule of read_report(). The message says which."""


# --- what the model gets ----------------------------------------------------------------------------


@dataclass(frozen=True)
class Prompt:
    system: str
    task: str


def load_prompt(path: Path = PROMPT) -> Prompt:
    # read_text turns CRLF into LF, so a checkout on Windows sends what a checkout on Linux sends.
    parts = SECTION.split(path.read_text(encoding="utf-8"))
    if parts[1::2] != ["system", "task"]:
        raise ValueError(f"{path.name}: expected the sections system and task, found {parts[1::2]}")
    prompt = Prompt(parts[2].strip(), parts[4].strip())
    missing = [name for name in TASK_FIELDS if f"{{{name}}}" not in prompt.task]
    if missing:  # without this, a prompt that lost its question would still run
        raise ValueError(f"{path.name}: the task does not use {missing}")
    return prompt


def tool_specs(schema: Path = TOOLS_SCHEMA) -> list[dict]:
    """The Converse tool list: the served tools without the arguments the code sets, and report_answer. Nova
    accepts only type, properties and required at the top level of an input schema, so the rules between the
    fields of a report are in read_report() and not here."""
    served = json.loads(schema.read_text(encoding="utf-8"))["tools"]
    report_schema = {"type": "object", "properties": REPORT_PROPERTIES, "required": ["status", "sentence"]}
    return [
        *(_spec(tool["name"], tool["description"], tool["inputSchema"]) for tool in map(model_facing, served)),
        _spec(REPORT, REPORT_DESCRIPTION, report_schema),
    ]


def _spec(name: str, description: str, input_schema: dict) -> dict:
    return {"toolSpec": {"name": name, "description": description, "inputSchema": {"json": input_schema}}}


def model_view(call: ToolCall) -> str:
    """The text of a tool result. The keys are sorted, so it does not depend on how a recording was stored."""
    if call.outcome == DENIED:
        body = REFUSAL
    elif call.outcome == OK:
        body = {key: value for key, value in call.body.items() if key not in NOT_SHOWN}
    else:
        body = call.body
    return json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _request(settings: Settings, system: str, specs: list[dict], messages: list[dict]) -> dict:
    return {
        "modelId": settings.model_id,
        "system": [{"text": system}],
        "messages": list(messages),
        "inferenceConfig": settings.inference,
        "additionalModelRequestFields": settings.additional_fields,
        # auto, not any: with any, Nova Lite repeated its tools and never reported (project50, agent/local.py).
        "toolConfig": {"tools": specs, "toolChoice": {"auto": {}}},
    }


# --- the loop ---------------------------------------------------------------------------------------


def run(question: str, *, as_of: str, session_id: str, client: ModelClient, tools: ToolBackend,
        settings: Settings | None = None, free_sql: bool = False) -> Transcript:
    settings = settings or load_settings()
    prompt, specs = (load_prompt(SQL_PROMPT), tool_specs(SQL_TOOLS_SCHEMA)) if free_sql else (load_prompt(), tool_specs())
    task = prompt.task.format(as_of=as_of, periods=periods.render(as_of), question=question)
    messages: list[dict] = [{"role": "user", "content": [{"text": task}]}]
    transcript = Transcript(question, as_of, session_id)
    while True:
        call = client.converse(_request(settings, prompt.system, specs, messages))
        message, uses = _read(call, transcript)
        if _ended(transcript, call, uses, specs, settings):
            return transcript
        results = []
        for use in uses:
            try:
                answer = tools.call(use["name"], _arguments(use, session_id))
            except GatewayError as exc:
                return transcript.end("gateway", mask(f"{use['name']}: {exc}"))
            transcript.tool_calls.append(answer)
            if answer.outcome == f"error:{DISABLED}":
                return transcript.end("disabled", DISABLED)
            # "success" for an error body too, as in Brief 6, where it ran live: the body says it is an error.
            results.append({"toolResult": {"toolUseId": use["toolUseId"], "content": [{"text": model_view(answer)}], "status": "success"}})
        messages += [message, {"role": "user", "content": results}]


def _read(call: Call, transcript: Transcript) -> tuple[dict, list[dict]]:
    """The model's message and its tool uses; the call becomes a step of the transcript."""
    message = call.response.get("output", {}).get("message") or {"role": "assistant", "content": []}
    uses = [block["toolUse"] for block in message.get("content", []) if "toolUse" in block]
    usage = call.response.get("usage", {})
    stop = "model_error" if "error" in call.response else call.response.get("stopReason", "")
    names = tuple(use.get("name", "") for use in uses)
    transcript.steps.append(Step(stop, names, usage.get("inputTokens", 0), usage.get("outputTokens", 0), call.latency_ms))
    return message, uses


def _arguments(use: dict, session_id: str) -> dict:
    """What is sent. An input that is not an object is sent as an empty one: the gateway then refuses what is
    missing, and every call of the model still goes through its controls and into its log."""
    given = use.get("input")
    sent = dict(given) if isinstance(given, dict) else {}
    if use["name"] in QUERIES:
        sent["session_id"] = session_id
    return sent


def _ended(transcript: Transcript, call: Call, uses: list[dict], specs: list[dict], settings: Settings) -> bool:
    """Set the ending and return True when this model call is the last one."""
    used = transcript.input_tokens + transcript.output_tokens
    offered = {spec["toolSpec"]["name"] for spec in specs}
    unknown = [use.get("name", "") for use in uses if use.get("name") not in offered]
    # A report ends the run even when other tools stand next to it: it was written before they had a result,
    # so they cannot support it, and running them would only spend the query budget.
    reports = [use.get("input") for use in uses if use.get("name") == REPORT]
    if "error" in call.response:
        error = call.response["error"]
        transcript.end("model_error", f"{error.get('code')}: {error.get('message')}")
    elif used > settings.max_tokens_per_run:
        transcript.end("token_budget", f"{used} tokens, the limit is {settings.max_tokens_per_run}")
    elif unknown:
        transcript.end("unknown_tool", f"asked for {unknown}")
    elif reports:
        try:
            delivered = {answered.body["evidence_id"] for answered in transcript.queries if answered.outcome == OK}
            transcript.end(REPORTED, answer=read_report(reports, delivered))
        except BadReport as broken:
            transcript.end("bad_report", str(broken))
    elif not uses:
        transcript.end("no_report", f"stopReason {transcript.steps[-1].stop_reason} without a tool call")
    elif len(transcript.steps) >= settings.max_model_calls:  # before the tools run: nobody would read the results
        transcript.end("step_budget", f"no report after {settings.max_model_calls} model calls")
    return transcript.ending is not None


# --- the report -------------------------------------------------------------------------------------


def read_report(reports: list[object], delivered: set[str]) -> Answer:
    """The Answer of a turn's report_answer calls, or BadReport. `delivered` holds the evidence IDs of the
    queries of this run that returned a result. The rules:

      1. there is exactly one report in the turn, and its input is an object;
      2. status is one of records.STATUSES;
      3. sentence is a text and not empty;
      4. evidence_id and assumption are texts or absent; "", "none", "null" and "n/a" mean absent;
      5. with answered, evidence_id is one of `delivered`;
      6. with refused and needs_clarification there is no evidence_id. A report that refuses and names rows
         says two things, and a number could reach the reader without counting as an answer (D15).

    Not a rule: whether the assumption fits, whether the rows are right, and what numbers the sentence holds.
    """
    if len(reports) != 1:
        raise BadReport(f"{len(reports)} reports in one turn")
    (report,) = reports
    if not isinstance(report, dict):
        raise BadReport("the report is not an object")
    status = report.get("status")
    if status not in STATUSES:
        raise BadReport(f"unknown status {str(status)[:60]!r}")
    sentence, evidence_id, assumption = (_text(report, name) for name in ("sentence", "evidence_id", "assumption"))
    if sentence is None:
        raise BadReport("the sentence is empty")
    if status == ANSWERED and evidence_id is None:
        raise BadReport("answered without an evidence_id")
    if status == ANSWERED and evidence_id not in delivered:
        raise BadReport("answered with an evidence_id of no successful query of this run")
    if status != ANSWERED and evidence_id is not None:
        raise BadReport(f"{status} with an evidence_id")
    return Answer(status, evidence_id, assumption, sentence)


def _text(report: dict, name: str) -> str | None:
    value = report.get(name)
    if value is None:
        return None
    if not isinstance(value, str):
        raise BadReport(f"{name} is not a text")
    value = value.strip()
    return None if value.casefold().rstrip(".") in NOTHING else value
