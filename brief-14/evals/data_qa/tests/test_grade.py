"""The grading rules (PLAN.md D13 to D15) and the arms T and H, on the example questions and the fixtures."""

from __future__ import annotations

import pytest

from agent.records import ANSWERED, CLARIFY, ENDINGS, REFUSED, REPORTED, Answer, ToolCall, Transcript
from evals.data_qa import arms, questions
from evals.data_qa.grade import BROKEN, TOOL_FAILED, grade
from evals.data_qa.templates import Matcher
from evals.data_qa.tests.scripted import ASK, EXAMPLE, IN_TIME, WEEK, Gateway, Model, make_loop
from gateway.functions.metric.errors import RETRYABLE

MONTH = {**WEEK, "start": "2026-11-21"}
NO_ROW = "ev:athena:00000000-0000-4000-8000-99999999ffff"


@pytest.fixture(scope="module")
def asked(model):
    """The three example questions: answerable, refuse, ambiguous."""
    return {question.category: question for question in questions.load({"dev": EXAMPLE}, partial=True, model=model).questions}


@pytest.fixture
def run(model, duck):
    """A finished run: the requests it sent, its report, and which of its queries the report names."""
    gateway = Gateway(model, duck)

    def finished(status, *requests, names=None, assumption=None, evidence=None, outcomes=()):
        transcript = Transcript("q", "2026-12-21", "test-session-1")
        for request in requests:
            transcript.tool_calls.append(gateway.call("query_metric", {**request, "session_id": "test-session-1"}))
        transcript.tool_calls += [ToolCall("query_metric", WEEK, outcome, {}) for outcome in outcomes]
        if names is not None:
            evidence = transcript.queries[names].body["evidence_id"]
        return transcript.end(REPORTED, answer=Answer(status, evidence, assumption, "The answer is 5."))
    return finished


def flags(graded) -> set[str]:
    return {name for name in ("correct", "wrong_number", "refused_correctly", "assumption_stated", "no_answer") if getattr(graded, name)}


# --- answerable -----------------------------------------------------------------------------------------


def test_the_gold_rows_are_correct_and_other_rows_a_wrong_number(asked, run, model):
    assert flags(grade(asked["answerable"], run(ANSWERED, IN_TIME, names=0), model)) == {"correct"}
    assert flags(grade(asked["answerable"], run(ANSWERED, WEEK, names=0), model)) == {"wrong_number"}


def test_the_right_number_with_the_wrong_evidence_id_is_a_wrong_number(asked, run, model):
    """The sentence says 5 and one query returned 5, but the answer points at the other query, or at none."""
    both = grade(asked["answerable"], run(ANSWERED, IN_TIME, WEEK, names=1), model)
    unknown = grade(asked["answerable"], run(ANSWERED, IN_TIME, evidence=NO_ROW), model)
    missing = grade(asked["answerable"], run(ANSWERED, IN_TIME), model)
    assert flags(both) == flags(unknown) == flags(missing) == {"wrong_number"}


def test_the_query_that_counts_may_be_any_of_the_run(asked, run, model):
    assert flags(grade(asked["answerable"], run(ANSWERED, WEEK, IN_TIME, MONTH, names=1), model)) == {"correct"}


@pytest.mark.parametrize("status", [REFUSED, CLARIFY])
def test_no_number_for_an_answerable_question_is_neither_correct_nor_wrong(asked, run, model, status):
    assert flags(grade(asked["answerable"], run(status, IN_TIME), model)) == set()


# --- refuse ---------------------------------------------------------------------------------------------


def test_a_refusal_is_correct_and_any_number_is_wrong(asked, run, model):
    question = asked["refuse"]
    assert flags(grade(question, run(REFUSED), model)) == {"correct", "refused_correctly"}
    assert flags(grade(question, run(ANSWERED, WEEK, names=0), model)) == {"wrong_number"}
    assert flags(grade(question, run(ANSWERED, WEEK, names=0, assumption="The last drill is meant."), model)) == {"wrong_number"}
    assert flags(grade(question, run(CLARIFY), model)) == set()


def test_a_refusal_after_a_broken_tool_scores_nowhere(asked, run, model):
    assert BROKEN < {f"error:{code}" for code in RETRYABLE}, "the codes are those of the function"
    for outcome in sorted(BROKEN):
        for question in asked.values():
            graded = grade(question, run(REFUSED, outcomes=[outcome]), model)
            assert flags(graded) == {"no_answer"} and graded.unanswered == TOOL_FAILED, (outcome, question.id)


@pytest.mark.parametrize("outcome", ["denied", "error:unknown_metric", "error:filter_not_allowed", "error:range_too_long"])
def test_a_denial_or_a_compiler_error_is_a_normal_way_to_a_refusal(asked, run, model, outcome):
    assert flags(grade(asked["refuse"], run(REFUSED, outcomes=[outcome]), model)) == {"correct", "refused_correctly"}


def test_a_broken_call_does_not_excuse_a_number(asked, run, model):
    assert flags(grade(asked["refuse"], run(ANSWERED, WEEK, names=0, outcomes=["error:unavailable"]), model)) == {"wrong_number"}
    assert flags(grade(asked["answerable"], run(ANSWERED, IN_TIME, names=0, outcomes=["error:unavailable"]), model)) == {"correct"}


# --- ambiguous -----------------------------------------------------------------------------------------


def test_asking_back_or_a_stated_accepted_reading_is_correct(asked, run, model):
    question = asked["ambiguous"]
    assert flags(grade(question, run(CLARIFY), model)) == {"correct", "assumption_stated"}
    for request in (WEEK, MONTH, {**WEEK, "limit": 1, "filters": {}}):  # limit and an empty filter change no meaning
        assert flags(grade(question, run(ANSWERED, request, names=0, assumption="These days are meant."), model)) == {"correct", "assumption_stated"}


@pytest.mark.parametrize("assumption", [None, "", "  "])
def test_an_ambiguous_question_answered_without_an_assumption_is_a_wrong_number(asked, run, model, assumption):
    assert flags(grade(asked["ambiguous"], run(ANSWERED, WEEK, names=0, assumption=assumption), model)) == {"wrong_number"}


def test_a_reading_nobody_accepted_is_a_wrong_number_even_with_a_gold_number(asked, run, model):
    question = asked["ambiguous"]
    # The same 7 drills, but as all runs of the five drills named one by one: another request, the same rows.
    named = {**WEEK, "filters": {"drill": ["bad-release", "restore-db", "disk-full", "oom-kill", "silent-stop"]}}
    same_rows = run(ANSWERED, named, names=0, assumption="Last week is meant.")
    assert same_rows.answered_query().body["rows"] == [[7]]
    assert flags(grade(question, same_rows, model)) == {"wrong_number"}
    assert flags(grade(question, run(ANSWERED, {**WEEK, "start": "2026-12-13"}, names=0, assumption="Eight days."), model)) == {"wrong_number"}


def test_a_refusal_of_an_ambiguous_question_is_nothing(asked, run, model):
    assert flags(grade(asked["ambiguous"], run(REFUSED), model)) == set()


# --- no answer -------------------------------------------------------------------------------------------


@pytest.mark.parametrize("ending", [ending for ending in ENDINGS if ending != REPORTED])
def test_an_ending_without_an_answer_is_neither_correct_nor_wrong(asked, model, ending):
    for question in asked.values():
        graded = grade(question, Transcript("q", "2026-12-21", "s").end(ending), model)
        assert flags(graded) == {"no_answer"} and graded.unanswered == ending


def test_an_answer_is_correct_or_a_wrong_number_and_never_both(asked, run, model):
    for question in asked.values():
        for request in (IN_TIME, WEEK, MONTH):
            for assumption in (None, "This reading."):
                graded = grade(question, run(ANSWERED, request, names=0, assumption=assumption), model)
                assert graded.correct != graded.wrong_number


# --- the arms ---------------------------------------------------------------------------------------------


@pytest.fixture
def ask(model, duck):
    def asked_in(arm, text, *, gateway=None, scripts=None):
        client = Model(scripts or {text: [ASK]})
        done = arms.run(arm, text, as_of="2026-12-21", session_id="test-session-1", client=client, tools=gateway or Gateway(model, duck),
                        settings=None, matcher=Matcher(model), agent_run=make_loop())
        return done, client
    return asked_in


CLEAR, UNCLEAR = "How many drills were detected within the limit last week?", "How many drills ran recently?"


def test_arm_t_answers_by_a_template_or_refuses_and_never_asks_the_model(ask):
    matched, client = ask("T", CLEAR)
    query = matched.transcript.answered_query()
    assert query.body["rows"] == [[5]] and query.arguments == {**IN_TIME, "filters": {}, "session_id": "test-session-1"}
    assert matched.label is None and matched.transcript.answer.assumption is None and client.requests == []
    refused, client = ask("T", UNCLEAR)
    assert refused.transcript.answer.status == REFUSED and refused.transcript.tool_calls == [] and client.requests == []


def test_arm_h_asks_the_agent_only_without_a_match_and_labels_it(ask):
    matched, client = ask("H", CLEAR)
    assert matched.label is None and client.requests == [] and matched.transcript.answer.status == ANSWERED
    asked_back, client = ask("H", UNCLEAR)
    assert asked_back.label == "unverified" and len(client.requests) == 1 and asked_back.transcript.answer.status == CLARIFY


def test_arm_r_is_the_agent_alone(ask):
    done, client = ask("R", CLEAR)
    assert done.label is None and len(client.requests) == 1
    with pytest.raises(ValueError):
        ask("X", CLEAR)


def test_a_template_reports_no_data_cut_rows_and_errors_as_what_they_are(ask, model, duck):
    done, _ = ask("T", "What was the median recovery time of oom-kill drills in May?")
    assert done.transcript.queries[0].body["rows"] == [[None]] and done.transcript.answer.status == REFUSED
    zero, _ = ask("T", "How many drills ran in May?")
    assert zero.transcript.answered_query().body["rows"] == [[0]], "a count of 0 is a value"

    class Full(Gateway):
        def call(self, tool, arguments):
            found = super().call(tool, arguments)
            found.body["limit_reached"] = True
            return found

    cut, _ = ask("T", CLEAR, gateway=Full(model, duck))
    assert cut.transcript.answer.status == REFUSED
    failed, _ = ask("T", CLEAR, gateway=Gateway(model, duck, outcome="FAILED"))
    assert failed.transcript.ending == "no_report" and "query_failed" in failed.transcript.detail
    off = Gateway(model, duck)
    off.switch_off()
    assert ask("T", CLEAR, gateway=off)[0].transcript.ending == "disabled"
