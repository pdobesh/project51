"""What one run of a question leaves behind: the shared types of the agent, the evaluation and the live matrix.

A run answers one question. It ends with an Answer, or with a reason why there is none. The rows that count are
the rows of the query the answer names by its evidence ID (PLAN.md D13): the sentence is for a person and is
not graded.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

DESCRIBE = "describe_dataset"
QUERY = "query_metric"
RUN_SQL = "run_sql"  # arm F of the evaluation only: neither ask.py nor the arms R and H offer it
QUERIES = (QUERY, RUN_SQL)  # the tools that return rows with an evidence ID
REPORT = "report_answer"  # the agent's own tool: it ends the run and never reaches the gateway

ANSWERED, REFUSED, CLARIFY = "answered", "refused", "needs_clarification"
STATUSES = (ANSWERED, REFUSED, CLARIFY)

# Why a run ended. Only REPORTED comes with an Answer.
REPORTED = "reported"
ENDINGS = (
    REPORTED,
    "bad_report",      # report_answer broke its rules (agent.loop says which)
    "no_report",       # the model stopped without calling a tool
    "unknown_tool",    # the model asked for a tool that does not exist
    "model_error",     # Bedrock rejected the model's own output
    "step_budget",     # max_model_calls
    "token_budget",    # max_tokens_per_run
    "disabled",        # the kill switch: the function answered "agent disabled"
    "gateway",         # the gateway gave neither a result, nor an expected error, nor a refusal
)

OK, DENIED = "ok", "denied"


@dataclass(frozen=True)
class ToolCall:
    """One call of a gateway tool. outcome: "ok", "error:<code>" (an expected error of the function) or
    "denied" (the gateway refused, by policy or by the tool schema; `detail` is its masked text)."""

    tool: str
    arguments: dict  # as sent, session_id included
    outcome: str
    body: dict | None = None  # the function's body, for "ok" and "error:<code>"
    detail: str | None = None
    latency_ms: int = 0

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class Answer:
    """status answered: evidence_id names the query whose rows are the answer. assumption is the reading the
    agent chose for an ambiguous question, None when it states none."""

    status: str
    evidence_id: str | None = None
    assumption: str | None = None
    sentence: str = ""


@dataclass(frozen=True)
class Step:
    """One model call."""

    stop_reason: str
    tool_uses: tuple[str, ...]
    input_tokens: int
    output_tokens: int
    latency_ms: int


@dataclass
class Transcript:
    question: str
    as_of: str
    session_id: str
    steps: list[Step] = field(default_factory=list)
    tool_calls: list[ToolCall] = field(default_factory=list)
    ending: str | None = None
    detail: str | None = None  # why, when ending is not REPORTED
    answer: Answer | None = None

    @property
    def input_tokens(self) -> int:
        return sum(step.input_tokens for step in self.steps)

    @property
    def output_tokens(self) -> int:
        return sum(step.output_tokens for step in self.steps)

    @property
    def queries(self) -> list[ToolCall]:
        return [call for call in self.tool_calls if call.tool in QUERIES]

    @property
    def bytes_scanned(self) -> list[int]:
        """Of each query that returned rows. A failed query has no figure in its body."""
        return [call.body["bytes_scanned"] for call in self.queries if call.outcome == OK]

    def answered_query(self) -> ToolCall | None:
        """The query the answer names: the one whose rows are graded and shown."""
        if self.answer is None or self.answer.evidence_id is None:
            return None
        for call in self.queries:
            if call.outcome == OK and call.body["evidence_id"] == self.answer.evidence_id:
                return call
        return None

    def end(self, ending: str, detail: str | None = None, answer: Answer | None = None) -> Transcript:
        if ending not in ENDINGS or (ending == REPORTED) != (answer is not None):
            raise ValueError(f"not an ending of a run: {ending!r}")
        self.ending, self.detail, self.answer = ending, detail, answer
        return self

    def as_dict(self) -> dict:
        return asdict(self)
