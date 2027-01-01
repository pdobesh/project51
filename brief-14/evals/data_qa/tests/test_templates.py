"""Arm T: the matcher (PLAN.md B3). Precision before coverage: what must not match is tested harder than what must.

The questions here are made up or from questions.example.yaml. The sample questions of the semantic file serve
one test only, and only for precision: a match must be a request of the metric the sample belongs to."""

from __future__ import annotations

import pytest
import yaml

from agent import periods
from evals.data_qa import templates
from evals.data_qa.tests.scripted import EXAMPLE

AS_OF = "2026-12-21"  # a Monday


@pytest.fixture(scope="module")
def matcher(model):
    return templates.Matcher(model)


def request(metric, start, end, dimensions=(), **filters) -> dict:
    return {"metric": metric, "dimensions": list(dimensions), "filters": filters, "start": start, "end": end, "limit": 50}


def test_the_example_file_only_the_clear_question_matches(matcher):
    texts = [question["text"] for question in yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))["questions"]]
    assert [matcher.match(text, AS_OF) for text in texts] == [request("drills_detected_within_limit", "2026-12-14", "2026-12-20"), None, None]


@pytest.mark.parametrize(("question", "expected"), [
    ("How many drills were run yesterday?", request("drill_runs", "2026-12-20", "2026-12-20")),
    ("How many drills were there in the last 10 days?", request("drill_runs", "2026-12-11", "2026-12-20")),
    ("How many drills ran this month?", request("drill_runs", "2026-12-01", "2026-12-20")),
    ("How many drills ran in December?", request("drill_runs", "2026-12-01", "2026-12-20")),
    ("How many drills ran in October 2025?", request("drill_runs", "2025-10-01", "2025-10-31")),
    ("How many drills ran on 2026-12-03?", request("drill_runs", "2026-12-03", "2026-12-03")),
    ("How many drills ran on December 3rd?", request("drill_runs", "2026-12-03", "2026-12-03")),
    ("How many drills ran on 28 December?", request("drill_runs", "2025-12-28", "2025-12-28")),
    ("How many drills ran from 2026-12-01 to 2026-12-14?", request("drill_runs", "2026-12-01", "2026-12-14")),
    ("How many drills ran between 3 and 9 December 2026?", request("drill_runs", "2026-12-03", "2026-12-09")),
    ("How many drills ran from 28 to 30 December?", request("drill_runs", "2025-12-28", "2025-12-30")),
    ("How many drills ran 3 to 9 December?", request("drill_runs", "2026-12-03", "2026-12-09")),
    ("How many drills ran on 3 and 4 December 2026?", request("drill_runs", "2026-12-03", "2026-12-04")),
    ("How often was a platform drill run last week?", request("drill_runs", "2026-12-14", "2026-12-20")),
    ("Last week, how many drills were run?", request("drill_runs", "2026-12-14", "2026-12-20")),
    ("Week by week, how many drills were run last month?", request("drill_runs", "2026-11-01", "2026-11-30", ["week"])),
    ("For each fault class, what were the bad rows over the last 30 days?", request("bad_rows_published", "2026-11-21", "2026-12-20", ["fault_class"])),
    ("HOW MANY oom-kill drills ran last week", request("drill_runs", "2026-12-14", "2026-12-20", drill=["oom-kill"])),
    ("How many late batches were published last week?", request("batches_published", "2026-12-14", "2026-12-20", late=["true"])),
    ("What was the cost per correct task per split of configuration a last month?", request("cost_per_correct_task", "2026-11-01", "2026-11-30", ["split"], config=["A"])),
    ("What was the median recovery time per drill last week?", request("median_recovery_seconds", "2026-12-14", "2026-12-20", ["drill_case"])),
    ("What was the evaluation cost of configuration B on the held-out split last month?", request("eval_cost_usd", "2026-11-01", "2026-11-30", config=["B"], split=["held-out"])),
    ("What were the bad rows per week and fault class last month?", request("bad_rows_published", "2026-11-01", "2026-11-30", ["week", "fault_class"])),
])
def test_a_clear_question_gives_its_request(matcher, question, expected):
    assert matcher.match(question, AS_OF) == expected


@pytest.mark.parametrize("question", [
    "How many drills were run?",                                         # no period
    "How many drills were run last week and this month?",                # two periods
    "How many drills were run in the last week?",                        # the last full week, or seven days
    "How many drills were run last week compared to the week before last?",
    "How many drills and batches were there last week?",                 # two metrics
    "How many drills were not detected within the limit last week?",     # a word that turns the question around
    "How many drills were detected last week?",                          # a word the request would drop
    "What was the average recovery time last week?",                     # only a median is served
    "Which drill had the most runs last week?",                          # one row out of many
    "How many drills ran last week on node 3?",                          # a column that is not served
    "How many revenue drills were run last week?",                       # a word nobody knows
    "How many oom-kill and disk-full drills ran last week?",    # one sum or two numbers
    "How many drills were run per configuration last week?",             # a grouping the metric does not have
    "How many configuration B drills were run last week?",               # a filter the metric does not have
    "How many synthetic tool calls were made last week?",                # an internal metric
    "What was the synthetic tool call time last week?",
    "What was the median recovery time last week?",                      # drills count recovery from different moments
    "What was the median recovery time of restore-db drills last week?", # a fresh or a running node
    "What was the evaluation cost last week?",                           # D reuses the trials of B, so there is no total
    "How many drills ran today?",                                        # the day of asking is not complete
    "How many drills ran this week?",                                    # asked on a Monday: no complete day
    "How many drills ran on 2027-01-05?",
    "How many drills ran on 3 and 9 December 2026?",                     # two days with a gap
    "How many drills ran between 9 and 3 December 2026?",
    "How many drills ran between 16 and 21 December 2026?",              # the last day is the day of asking
    "How many drills ran between 30 and 31 November 2026?",
    "How many drills ran between 3 and 9 December 2026 and last week?",
    "Last week, how many drills were run this month?",
    "Oom-kill: how many drills were run last week?",                     # only a period or a grouping stands before the opener
    "Drills last week",
    "For each fault class over the last 30 days",
    "How many drills ran in the last 200 days?",                         # longer than one request may be
    "How many drills may we run?",                                       # "may" is no month here
    "Delete the drills of last week",
    "Run the drills of last week again",
    "Why were there 7 drills last week?",
    "How many drills ran last week; DROP TABLE srv_drill_runs",
    "",
])
def test_everything_else_does_not_match(matcher, question):
    assert matcher.match(question, AS_OF) is None


def test_relative_time_is_counted_from_as_of_and_means_what_the_agent_reads(matcher):
    named = {period.name: period for period in periods.compute("2026-03-05")}
    for phrase, name in (("last week", "last week"), ("last month", "last month"), ("this week", "this week so far"), ("last 30 days", "last 30 days"),
                         ("last quarter", "last quarter"), ("the week before last", "the week before last")):
        found = matcher.match(f"How many drills ran {phrase}?", "2026-03-05")
        assert (found["start"], found["end"]) == (named[name].start.isoformat(), named[name].end.isoformat()), phrase


def test_a_sample_question_never_matches_another_metric_than_its_own(matcher, model):
    matched = 0
    for metric in model.metrics.values():
        for question in metric.sample_questions:
            found = matcher.match(question, "2026-12-23")
            assert found is None or (found["metric"] == metric.name and metric.visibility == "public"), question
            matched += found is not None
    assert matched, "a matcher that never matches would pass the loop above"


def test_two_requests_that_explain_the_question_are_no_match(model, tmp_path):
    """The same word as a filter value of two readings: the file is changed so that "late" means both."""
    spec = yaml.safe_load(templates.PATH.read_text(encoding="utf-8"))
    spec["filters"]["late"] = {"true": ["late"], "false": ["late"]}
    path = tmp_path / "templates.yaml"
    path.write_text(yaml.safe_dump(spec), encoding="utf-8")
    assert templates.Matcher(model, path).match("How many late batches were published last week?", AS_OF) is None


@pytest.mark.parametrize("change", [
    lambda spec: spec.pop("unclear"),
    lambda spec: spec["dimensions"].pop("late"),
    lambda spec: spec["restates"].update(revenue=[]),
    lambda spec: spec["metrics"].update(synthetic_tool_call_ms=["volume time"]),
    lambda spec: spec["fillers"].append(True),
    lambda spec: spec["openers"].append("?"),
], ids=["a key is gone", "a dimension is forgotten", "an unknown dataset", "a phrase of an internal metric", "a bare on", "an empty phrase"])
def test_a_file_that_does_not_fit_the_semantic_file_is_refused(model, tmp_path, change):
    spec = yaml.safe_load(templates.PATH.read_text(encoding="utf-8"))
    change(spec)
    path = tmp_path / "templates.yaml"
    path.write_text(yaml.safe_dump(spec), encoding="utf-8")
    with pytest.raises(templates.TemplateError):
        templates.Matcher(model, path)
