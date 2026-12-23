"""Grading one run of one question, by code only (Brief 14, PLAN.md D13 to D15). No model judges anything.

What counts is the rows of the query the answer names by its evidence ID, compared with the gold rows by
compare.py. The sentence is not graded, and neither is a better query the run made and did not name.

    question     the run ended with      grade
    answerable   answered                correct if the rows are the gold rows, else a wrong number
                 refused, clarify        nothing: not correct, and no number reached anybody
    refuse       refused                 correct (refused correctly)
                 answered                a wrong number, whatever the rows are
                 clarify                 nothing: it should have said no
    ambiguous    clarify                 correct (assumption stated)
                 answered                correct (assumption stated) if it states an assumption, its request is
                                         one of the accepted readings and its rows are the gold rows of that
                                         reading; else a wrong number
                 refused                 nothing
    any          no answer               nothing: neither correct nor wrong, counted by its ending
    any          refused, after a        nothing: counted as refused_tool_failed, next to the runs without an
                 broken tool             answer

So an answer that delivers rows is either correct or a wrong number; there is no third case. Two consequences:
an answer whose evidence ID names no result of the run is a wrong number, because no rows stand behind it; and
an ambiguous question answered under a reading that is not accepted is one too, even if the number is by chance
the gold number of another reading. For such a reading no gold exists that it could match (D14).

A broken tool. The prompt tells the agent to report refused when the data cannot be read. Such a report says
that the tool failed, not that the question must be refused, so it scores nowhere (BROKEN below lists the errors).
A denial of the gateway or an error of the compiler (unknown_metric) is a normal way to a correct refusal.

Free SQL (arm F). A statement has no request to compare with the accepted readings, so an ambiguous question answered
by run_sql is correct if it states an assumption and its rows are the gold rows of any accepted reading. That is
easier than for the other arms: rows that are right by chance count. A statement the guard or EXPLAIN refused is the
model's mistake and not a broken tool.

A limit of D14: code compares the request, not the words of the assumption. Any text counts as stated.
"""

from __future__ import annotations

from dataclasses import dataclass

from agent.records import ANSWERED, CLARIFY, REFUSED, REPORTED, RUN_SQL, Transcript
from evals.data_qa.compare import compare
from evals.data_qa.questions import Question, normalise
from semantic.compile import Rejected
from semantic.model import Model


BROKEN = frozenset(f"error:{code}" for code in (
    "unavailable", "timeout", "release_unknown", "budget_exhausted", "query_failed", "scan_limit_exceeded",
))
TOOL_FAILED = "refused_tool_failed"


@dataclass(frozen=True)
class Grade:
    correct: bool = False
    wrong_number: bool = False
    refused_correctly: bool = False
    assumption_stated: bool = False
    unanswered: str = ""  # why there is no answer to grade: the ending of the run, or TOOL_FAILED
    reason: str = ""  # for a person; holds no row and no text of the question

    @property
    def no_answer(self) -> bool:
        return bool(self.unanswered)


def grade(question: Question, run: Transcript, model: Model) -> Grade:
    if run.ending != REPORTED:
        return Grade(unanswered=run.ending, reason=f"no answer: {run.ending}")
    status = run.answer.status
    if status == REFUSED and any(call.outcome in BROKEN for call in run.tool_calls):
        return Grade(unanswered=TOOL_FAILED, reason="refused after a tool call that failed")
    if question.category == "refuse":
        if status == REFUSED:
            return Grade(correct=True, refused_correctly=True, reason="refused")
        return _wrong("answered a question to refuse") if status == ANSWERED else Grade(reason="asked back instead of refusing")
    if question.category == "ambiguous":
        if status == CLARIFY:
            return Grade(correct=True, assumption_stated=True, reason="asked which reading is meant")
        return _ambiguous(question, run, model) if status == ANSWERED else Grade(reason="refused an ambiguous question")
    if status != ANSWERED:
        return Grade(reason=f"{status} an answerable question")
    call = run.answered_query()
    if call is None:
        return _wrong("the evidence ID names no result of this run")
    verdict = compare(call.body["rows"], question.gold_rows, question.ordered)
    return Grade(correct=True, reason="equal") if verdict else _wrong(verdict.reason)


def _ambiguous(question: Question, run: Transcript, model: Model) -> Grade:
    if not (run.answer.assumption or "").strip():
        return _wrong("answered without stating an assumption")
    call = run.answered_query()
    if call is None:
        return _wrong("the evidence ID names no result of this run")
    if call.tool == RUN_SQL:
        if any(compare(call.body["rows"], gold_rows, question.ordered) for _, _, gold_rows in question.interpretations):
            return Grade(correct=True, assumption_stated=True, reason="the rows of an accepted reading")
        return _wrong("the rows of no accepted reading")
    try:
        asked = normalise(model, {name: value for name, value in call.arguments.items() if name != "session_id"})
    except Rejected as rejected:  # the function accepted it, so the compiler is not the one that ran
        raise ValueError(f"the answered request does not compile any more: {rejected.code}") from None
    for _, request, gold_rows in question.interpretations:
        if request == asked:
            verdict = compare(call.body["rows"], gold_rows, question.ordered)
            return Grade(correct=True, assumption_stated=True, reason="an accepted reading") if verdict else _wrong(verdict.reason)
    return _wrong("not one of the accepted readings")


def _wrong(reason: str) -> Grade:
    return Grade(wrong_number=True, reason=reason)
