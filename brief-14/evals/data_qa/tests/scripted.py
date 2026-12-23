"""Stand-ins for the tests of the harness: a scripted model, a loop as small as possible, and a gateway in front
of the real tool function. agent/loop.py is not used: its own tests are in agent/tests."""

from __future__ import annotations

import itertools
import json
from pathlib import Path

import yaml

from agent import settings as agent_settings
from agent.bedrock import Call, request_sha256
from agent.records import DENIED, QUERY, Answer, Step, ToolCall, Transcript
from agent.tools import LocalTools
from evals.data_qa import questions, results
from evals.data_qa.run import Suite
from evals.data_qa.templates import Matcher
from gateway.functions.metric.switch import ENABLED_PARAMETER, RELEASE_PARAMETER
from gateway.tests.fakes import World

EXAMPLE = questions.HERE / "questions.example.yaml"
RELEASE = "fixtures-2026-12-21"
WEEK = {"metric": "drill_runs", "dimensions": [], "start": "2026-12-14", "end": "2026-12-20", "limit": 50}
IN_TIME = {**WEEK, "metric": "drills_detected_within_limit"}
POLICY_TEXT = "JSON-RPC error -32002: Tool Execution Denied: Tool call not allowed due to policy enforcement"

# Two held-out questions. The marks must never show up outside the question file.
MARKS = ("zanzibar", "987654")
HELDOUT = {
    "version": 1, "release": {"serve_release_id": RELEASE, "as_of": "2026-12-21"},
    "questions": [
        {"id": "q911", "text": "What was the zanzibar number of drills last week?", "category": "answerable", "kind": "single_metric",
         "gold": {"query": "gold/heldout/q911.sql", "rows": [[987654]]}},
        {"id": "q912", "text": "Which zanzibar node ran the last drill?", "category": "refuse", "kind": "unserved_column"},
    ],
}


# --- the model and the loop ---------------------------------------------------------------------------


def query(request: dict) -> dict:
    return {"call": request}


def report(status: str, query: int | None = None, assumption: str | None = None) -> dict:
    """`query` is the number of the query in the run whose rows are the answer."""
    return {"report": {"status": status, "query": query, "assumption": assumption}}


REFUSE, ASK = [report("refused")], [report("needs_clarification")]
COUNT = [query(WEEK), report("answered", 0)]


def scripts() -> dict[str, list[list[dict]]]:
    """Per question what the model does, run after run; the last script repeats. Arms R and H take turns."""
    return {
        "How many drills were detected within the limit last week?": [[query(IN_TIME), report("answered", 0)]],
        # The third run of arm R delivers a number for a question to refuse.
        "Which evidence hash did the last oom-kill drill store?": [REFUSE, REFUSE, REFUSE, REFUSE, COUNT, REFUSE],
        "How many drills ran recently?": [ASK],
        HELDOUT["questions"][0]["text"]: [COUNT],
        HELDOUT["questions"][1]["text"]: [REFUSE],
    }


class Model:
    def __init__(self, plan: dict | None = None):
        self.plan, self.runs, self.requests = plan or scripts(), {}, []

    def converse(self, request: dict) -> Call:
        self.requests.append(request)
        question = request["question"]
        if request["step"] == 0:
            self.runs[question] = self.runs.get(question, 0) + 1
        turns = self.plan[question][min(self.runs[question], len(self.plan[question])) - 1]
        turn = turns[request["step"]]
        if isinstance(turn, Exception):
            raise turn
        return Call({"turn": turn, "usage": {"inputTokens": 1000, "outputTokens": 100}}, 400, request_sha256(request))


def make_loop(prompt: str = "prompt 1"):
    def loop(question, *, as_of, session_id, client, tools, settings=None) -> Transcript:
        transcript, seen = Transcript(question, as_of, session_id), []
        for step in itertools.count():
            call = client.converse({"prompt": prompt, "question": question, "step": step, "seen": list(seen)})
            turn, usage = call.response["turn"], call.response["usage"]
            transcript.steps.append(Step("tool_use", tuple(turn), usage["inputTokens"], usage["outputTokens"], call.latency_ms))
            if "end" in turn:
                return transcript.end(turn["end"], "scripted")
            if "report" in turn:
                said = turn["report"]
                evidence = None if said["query"] is None else transcript.queries[said["query"]].body["evidence_id"]
                return transcript.end("reported", answer=Answer(said["status"], evidence, said["assumption"], "A sentence."))
            answer = tools.call(QUERY, {**turn["call"], "session_id": session_id})
            transcript.tool_calls.append(answer)
            if answer.outcome == "error:agent disabled":
                return transcript.end("disabled", "agent disabled")
            seen.append(answer.body and answer.body.get("rows"))
    return loop


# --- the gateway --------------------------------------------------------------------------------------


class Gateway:
    """The real tool function on the fixtures, behind a policy that lets only the public metrics through."""

    def __init__(self, model, duck, *, release: str = RELEASE, enforce: bool = True, denial: str = POLICY_TEXT, **athena):
        self.world = World(model, duck, **athena)
        self.world.ssm.values[RELEASE_PARAMETER] = json.dumps({"serve_release_id": release, "snapshots": {}})
        self.public, self.enforce, self.denial = model.metric_names("public"), enforce, denial
        self.inner, self.calls = LocalTools(self.world), []

    def switch_off(self) -> None:
        self.world.ssm.values[ENABLED_PARAMETER] = "false"

    def call(self, tool: str, arguments: dict) -> ToolCall:
        self.calls.append((tool, arguments))
        if self.enforce and tool == QUERY and arguments["metric"] not in self.public:
            return ToolCall(tool, arguments, DENIED, None, self.denial, 3)
        return self.inner.call(tool, arguments)


# --- the suite ----------------------------------------------------------------------------------------


def write_heldout(folder: Path, document: dict = HELDOUT) -> Path:
    (folder / "gold" / "heldout").mkdir(parents=True, exist_ok=True)
    (folder / "gold" / "heldout" / "q911.sql").write_text("SELECT 1\n", encoding="utf-8")
    path = folder / "questions.heldout.yaml"
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8", newline="\n")
    return path


def make_suite(folder: Path, model, loop=None, *, heldout: bool = True, config_hash: str = "ab" * 32) -> Suite:
    files = {"dev": EXAMPLE, **({"heldout": write_heldout(folder / "questions")} if heldout else {})}
    settings = agent_settings.load()
    return Suite(config_hash, questions.load(files, partial=True, model=model), model, settings, results.load_prices(settings),
                 Matcher(model), folder / "recordings", folder / "results", loop or make_loop())


def every_text(folder: Path) -> str:
    """The names and the content of every file under a folder."""
    return "\n".join(f"{path}\n{path.read_text(encoding='utf-8')}" for path in sorted(folder.rglob("*")) if path.is_file())
