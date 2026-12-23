"""From graded runs to the results file of one configuration (Brief 14, PLAN.md D15, D16, U8).

    results/<cfg-hash>.json    one per configuration, written by evals.data_qa.run, checked by evals.data_qa.gate

The unit is the question. Over its three trials a question counts as

    correct_first        correct in the first trial: what one run would have shown ("1 of 1")
    correct_all          correct in every trial ("3 of 3")
    wrong_number         a wrong number in at least one trial: one is enough to mislead somebody
    refused_correctly    a question to refuse, refused in every trial
    assumption_stated    an ambiguous question, asked back or answered under a stated accepted reading, in every trial
    no_answer            at least one trial without an answer to grade; no_answer_trials counts the trials by their
                         ending, and a refusal after a broken tool as refused_tool_failed (grade.py)

The same counts in trials stand next to them (…_trials).

Cost. usd_per_pass is the mean price of one pass over the questions: model tokens and Athena. Divided by
correct_all it is the USD per correct answer (D16). A query costs the larger of its scanned bytes and 10 MB (U8).
A query that Athena started and that gave no result has no byte count in its answer; it is priced at the scan
limit of the workgroup, the most it can have scanned, and counted in queries_without_figure. bytes_scanned sums
the reported bytes, without the minimum.

HELD-OUT: a held-out question appears with its ID and counts only. `runs`, which says how each run ended and why,
holds dev questions only.

Nothing in the file is the time of writing: `recorded` is the first and the last recording. So a replay gives the
same bytes as the live run, and the gate compares the whole file.
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from agent.records import DENIED, OK, Transcript
from agent.settings import Settings
from evals.data_qa.arms import ARMS, UNVERIFIED, ArmRun
from evals.data_qa.grade import Grade
from evals.data_qa.questions import QuestionSet
from evals.data_qa.recordings import TRIALS, Slot
from gateway.functions.metric.budget import RESERVE_BYTES

PRICING = Path(__file__).with_name("pricing.json")
# Errors of a query that Athena started, or may have started: no result, and no figure of what it scanned.
STARTED = ("scan_limit_exceeded", "query_failed", "timeout", "unavailable")
FLAGS = ("correct", "wrong_number", "refused_correctly", "assumption_stated", "no_answer")
SUMS = ("queries", "queries_without_figure", "rejected_calls", "bytes_scanned", "model_calls", "input_tokens", "output_tokens")


class PriceError(ValueError):
    """pricing.json does not hold the price of what ran."""


@dataclass(frozen=True)
class Graded:
    slot: Slot
    run: ArmRun
    grade: Grade
    recorded_at: str


# --- cost -------------------------------------------------------------------------------------------


def load_prices(settings: Settings, path: Path = PRICING) -> dict:
    prices = json.loads(path.read_text(encoding="utf-8"))
    priced = (prices["model"]["model_id"], prices["model"]["region"], prices["athena"]["region"])
    if priced != (settings.model_id, settings.region, settings.region):
        raise PriceError(f"{path.name} holds the prices of {priced}, the agent runs {settings.model_id} in {settings.region}")
    return prices


def model_usd(prices: dict, input_tokens: int, output_tokens: int) -> Decimal:
    per_1k = prices["model"]["usd_per_1k_tokens"]
    return (Decimal(per_1k["input"]) * input_tokens + Decimal(per_1k["output"]) * output_tokens) / 1000


def billed_bytes(prices: dict, run: Transcript) -> int:
    """What Athena bills for the queries of a run: each at least the minimum."""
    minimum = prices["athena"]["minimum_bytes_per_query"]
    return sum(max(scanned, minimum) for scanned in run.bytes_scanned) + _without_figure(run) * max(RESERVE_BYTES, minimum)


def athena_usd(prices: dict, billed: int) -> Decimal:
    return Decimal(prices["athena"]["usd_per_tb_scanned"]) * billed / prices["athena"]["bytes_per_tb"]


def _without_figure(run: Transcript) -> int:
    return sum(call.outcome in {f"error:{code}" for code in STARTED} for call in run.queries)


def _sums(run: Transcript) -> dict[str, int]:
    answered, lost = sum(call.outcome == OK for call in run.queries), _without_figure(run)
    return {
        "queries": answered + lost, "queries_without_figure": lost, "rejected_calls": len(run.queries) - answered - lost,
        "bytes_scanned": sum(run.bytes_scanned), "model_calls": len(run.steps),
        "input_tokens": run.input_tokens, "output_tokens": run.output_tokens,
    }


# --- counts -----------------------------------------------------------------------------------------


def _text(amount: Decimal) -> str:
    """Rounded far below what anybody reads, so the text does not depend on the order of the additions."""
    return f"{amount:.10f}"


def summary(graded: list[Graded], prices: dict) -> dict:
    """The counts of one arm over the questions of one split, or over all of them."""
    by_question: dict[str, list[Graded]] = {}
    for one in sorted(graded, key=lambda g: (g.slot.question.id, g.slot.trial)):
        by_question.setdefault(one.slot.question.id, []).append(one)
    trials = {flag: sum(getattr(one.grade, flag) for one in graded) for flag in FLAGS}
    every = {flag: sum(all(getattr(one.grade, flag) for one in runs) for runs in by_question.values()) for flag in FLAGS}
    some = {flag: sum(any(getattr(one.grade, flag) for one in runs) for runs in by_question.values()) for flag in FLAGS}
    categories = Counter(runs[0].slot.question.category for runs in by_question.values())
    sums = Counter()
    for one in graded:
        sums.update(_sums(one.run.transcript))
    model = model_usd(prices, sums["input_tokens"], sums["output_tokens"])
    athena = athena_usd(prices, sum(billed_bytes(prices, one.run.transcript) for one in graded))
    per_pass = (model + athena) / TRIALS
    return {
        "questions": len(by_question), "to_refuse": categories["refuse"], "ambiguous": categories["ambiguous"], "trials": len(graded),
        "correct_first": sum(runs[0].grade.correct for runs in by_question.values()),
        "correct_all": every["correct"], "correct_trials": trials["correct"],
        "wrong_number": some["wrong_number"], "wrong_number_trials": trials["wrong_number"],
        "wrong_number_unverified_trials": sum(one.grade.wrong_number and one.run.label == UNVERIFIED for one in graded),
        "refused_correctly": every["refused_correctly"], "refused_correctly_trials": trials["refused_correctly"],
        "assumption_stated": every["assumption_stated"], "assumption_stated_trials": trials["assumption_stated"],
        "no_answer": some["no_answer"],
        "no_answer_trials": dict(sorted(Counter(one.grade.unanswered for one in graded if one.grade.no_answer).items())),
        "unverified_trials": sum(one.run.label == UNVERIFIED for one in graded),
        **{name: sums[name] for name in SUMS},
        "model_usd": _text(model), "athena_usd": _text(athena), "usd_per_pass": _text(per_pass),
        "usd_per_correct_answer": _text(per_pass / every["correct"]) if every["correct"] else None,
    }


def _question_counts(runs: list[Graded]) -> dict:
    sums = Counter()
    for one in runs:
        sums.update(_sums(one.run.transcript))
    return {**{flag: sum(getattr(one.grade, flag) for one in runs) for flag in FLAGS}, **{name: sums[name] for name in SUMS}}


def _run_line(one: Graded) -> dict:
    run, answer = one.run.transcript, one.run.transcript.answer
    return {
        "arm": one.slot.arm, "question": one.slot.question.id, "trial": one.slot.trial, "label": one.run.label,
        "ending": run.ending, "status": answer.status if answer else None, "evidence_id": answer.evidence_id if answer else None,
        "grade": [flag for flag in FLAGS if getattr(one.grade, flag)], "reason": one.grade.reason,
        "denied_calls": sum(call.outcome == DENIED for call in run.tool_calls),
        "latency_ms": sum(step.latency_ms for step in run.steps) + sum(call.latency_ms for call in run.tool_calls),
    }


def compute(graded: list[Graded], questions: QuestionSet, prices: dict, settings: Settings, config: str, config_hash: str,
            arms: tuple[str, ...] = ARMS) -> dict:
    """The body of the results file."""
    expected = len(questions.questions) * len(arms) * TRIALS
    if len(graded) != expected or len({(g.slot.arm, g.slot.question.id, g.slot.trial) for g in graded}) != expected:
        raise ValueError(f"{len(graded)} runs, expected {expected}: results are computed from complete recordings only")
    of_arm = {arm: [one for one in graded if one.slot.arm == arm] for arm in arms}
    splits = {"all": ("dev", "heldout"), "dev": ("dev",), "heldout": ("heldout",)}
    times = sorted(one.recorded_at for one in graded)
    return {
        "suite": "data_qa", "config": config, "config_hash": config_hash,
        "serve_release_id": questions.serve_release_id, "as_of": questions.as_of,
        "model_id": settings.model_id, "region": settings.region, "trials_per_question": TRIALS,
        "recorded": {"first": times[0], "last": times[-1]}, "prices": prices,
        "arms": {arm: {name: summary([g for g in of_arm[arm] if g.slot.question.split in split], prices) for name, split in splits.items()} for arm in arms},
        "questions": {
            question.id: {"split": question.split, **{arm: _question_counts([g for g in of_arm[arm] if g.slot.question.id == question.id]) for arm in arms}}
            for question in questions.questions
        },
        "runs": [_run_line(one) for arm in arms for one in sorted(of_arm[arm], key=lambda g: (g.slot.question.id, g.slot.trial)) if one.slot.question.split == "dev"],
    }


# --- the file ---------------------------------------------------------------------------------------


def render(body: dict) -> str:
    return json.dumps(body, indent=1, sort_keys=True, ensure_ascii=False) + "\n"


def read(path: Path) -> dict | None:
    """The stored results, or None when there are none for this configuration."""
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        raise ValueError(f"{path.name} is not JSON") from None


def write(body: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render(body), encoding="utf-8", newline="\n")
