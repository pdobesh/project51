"""Run the suite data_qa: 40 questions, the arms T, R and H, and F on request, three trials (Brief 14, PLAN.md B4 and U10).

    python -m evals.data_qa.run --plan                what a live run would do and how long it takes; no AWS
    python -m evals.data_qa.run --live [--profile rl-data-agent] [--endpoint URL] [--resume]      owner only
    python -m evals.data_qa.run --replay              the results from the recordings, compared with the stored ones; no AWS
    python -m evals.data_qa.run --replay --write      the same, and store them (after a change of pricing.json or grade.py)
    ... --plan | --live  --free-sql                   arm F, a second pass after the first (below); signs as rl-data-eval

Everything belongs to one configuration hash: recordings/<hash>/ holds one file per run, results/<hash>.json the
results. After a run, `python -m evals.data_qa.scoreboard --write` puts the table into README.md.

A live run starts only when all of this holds:
  1. every input of the configuration hash is there, and the 40 questions are complete;
  2. the gateway serves the release the questions are pinned to (describe_dataset says so, without a query);
  3. the canary: row 11 of the decision matrix, an internal metric asked for as rl-data-agent, comes back as
     denied by policy. A gateway in LOG_ONLY would answer it, and then every number here would have been
     measured without the policy.
  4. a plain query answers (row 3 of the matrix), so the tool behind the gateway works;
It then sends one call at a time. A recording is written when the run is complete and its replay gives the same
ending. The run stops, and leaves only complete recordings behind, when the release changes, the switch is off,
the gateway or the tool fails, the day budget of the tool is used up, or the model stays throttled: none of these says
anything about an arm. --resume goes on from there and makes only the recordings that are missing.

Arm F, free SQL, is optional (PLAN.md, section 6). The target `sql` must be deployed (infra/14-serve,
sql_target_enabled) and the recordings of T, R and H complete. Its canary is row 19: a limit over the maximum, asked for
as rl-data-eval; and row 39, a run_sql, has to be answered. Once one recording of arm F exists, the evaluation is complete only with all of them: finish the
pass or delete its folders. It is 120 agent runs, so 360 to 480 model requests: 39 to 52 minutes.

How long the first pass takes. The model allows 10 requests per minute; agent.bedrock.LiveClient keeps 6.5 s between
them, about 9 per minute. An agent run is planned as 3 to 4 requests: describe_dataset, one or two queries, the
report. Arm T needs no model. R is 120 runs, H at most 120 more, so 720 to 960 requests: 78 to 104 minutes when
no template matches, and 20 to 26 s less for every run of H that a template answers. At the ceiling of 8
requests per run it is 1,920 requests, about 3.5 hours. The queries of arm T add minutes. This is arithmetic from
the pace and the steps of a run, not a measurement; the brief says "hours", so plan for an evening.

HELD-OUT: the console shows a held-out question by its ID and nothing else, in errors too.
"""

from __future__ import annotations

import argparse
import datetime as dt
import os
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import yaml

from agent import settings as agent_settings
from agent.bedrock import MIN_INTERVAL_S, LiveClient, ModelClient, RecordingClient
from agent.gateway_client import ENDPOINT_ENV, GatewayError, refusal_kind
from agent.masking import mask
from agent.records import DENIED, DESCRIBE, OK, QUERY, RUN_SQL, Transcript
from agent.settings import Settings
from agent.tools import GatewayTools, RecordingTools, ToolBackend
from evals.data_qa import arms, config_hash, questions, recordings, results, scoreboard
from evals.data_qa.grade import grade
from evals.data_qa.questions import QuestionSet
from evals.data_qa.recordings import RecordingError, ReplayMismatch, Slot
from evals.data_qa.results import Graded
from evals.data_qa.templates import Matcher
from gateway.functions.metric.budget import RESERVE_BYTES, SESSION_MAX_BYTES, SESSION_MAX_QUERIES
from semantic import model as semantic_model

HERE = Path(__file__).resolve().parent
RECORDINGS, RESULTS = HERE / "recordings", scoreboard.RESULTS
MATRIX = config_hash.ROOT / "gateway" / "tests" / "decision_matrix.yaml"
PRINCIPAL, CANARY_ROW = "rl-data-agent", 11
WORKING_ROW = 3  # the plain query_metric of rl-data-agent: the policy allows it and a query has to answer
BROKEN = {"error:unavailable", "error:release_unknown"}  # the tool, not the arm
SQL_PRINCIPAL, SQL_CANARY_ROW, SQL_ALLOWED_ROW = "rl-data-eval", 19, 39
CALLS_PER_RUN = (3, 4)  # describe_dataset, one or two queries, the report; arm F has no description to ask for and more to correct


class Refused(Exception):
    """The live run does not start. Nothing was recorded."""


class Stopped(Exception):
    """The live run stopped. Every recording it left is complete."""


@dataclass(frozen=True)
class Suite:
    """What an evaluation depends on. load_suite() gives the real one; a test builds its own."""

    config_hash: str
    questions: QuestionSet
    model: semantic_model.Model
    settings: Settings
    prices: dict
    matcher: Matcher
    recordings: Path = RECORDINGS
    results: Path = RESULTS
    agent_run: Callable[..., Transcript] | None = None  # None: agent.loop.run

    @property
    def config(self) -> str:
        return config_hash.short(self.config_hash)

    @property
    def folder(self) -> Path:
        return self.recordings / self.config

    @property
    def results_file(self) -> Path:
        return self.results / f"{self.config}.json"

    @property
    def arms(self) -> tuple[str, ...]:
        """The arms this configuration was evaluated with: arm F belongs to it as soon as it has a recording."""
        return (*arms.ARMS, arms.FREE_SQL) if recordings.holds(arms.FREE_SQL, self.folder) else arms.ARMS

    @property
    def slots(self) -> list[Slot]:
        return recordings.plan(self.questions, self.arms)


def load_suite() -> Suite:
    """The suite of the repository. NotReady or QuestionError when it is not complete."""
    full = config_hash.config_hash()
    model, settings = semantic_model.load(), agent_settings.load()
    return Suite(full, questions.load(model=model), model, settings, results.load_prices(settings), Matcher(model))


# --- replay -----------------------------------------------------------------------------------------


def evaluate(suite: Suite) -> dict:
    """The results, from the recordings alone. RecordingError or ReplayMismatch when one is not usable."""
    graded = []
    for slot in suite.slots:
        run, recorded_at = _replayed(slot, suite)
        graded.append(Graded(slot, run, _grade(slot, run, suite), recorded_at))
    return results.compute(graded, suite.questions, suite.prices, suite.settings, suite.config, suite.config_hash, suite.arms)


def _replayed(slot: Slot, suite: Suite) -> tuple[arms.ArmRun, str]:
    document = recordings.load(slot, suite.folder, config_hash=suite.config_hash, release_id=suite.questions.serve_release_id)
    run = recordings.replay_run(document, slot, settings=suite.settings, matcher=suite.matcher, agent_run=suite.agent_run)
    if document["as_of"] != suite.questions.as_of or recordings.foreign_release(run.transcript, suite.questions.serve_release_id):
        raise RecordingError(f"{slot}: recorded against another release or day than the questions are pinned to")
    return run, document["recorded_at"]


def _grade(slot: Slot, run: arms.ArmRun, suite: Suite):
    try:
        return grade(slot.question, run.transcript, suite.model)
    except ValueError as exc:
        raise RecordingError(f"{slot}: cannot be graded" + ("" if _hidden(slot) else f": {exc}")) from None


def _hidden(slot: Slot) -> bool:
    return slot.question.split != "dev"


# --- live -------------------------------------------------------------------------------------------


def canary_call(principal: str = PRINCIPAL, number: int = CANARY_ROW, tool: str = QUERY, expected: str = "deny") -> dict:
    """The row of the decision matrix as tool arguments, in a session of its own."""
    document = yaml.safe_load(MATRIX.read_text(encoding="utf-8"))
    (row,) = [row for row in document["rows"] if row["id"] == number]
    if (row["principal"], row["tool"], row["expected"], row["layer"]) != (principal, tool, expected, "cedar"):
        raise Refused(f"row {number} of {MATRIX.name} is not the canary any more")
    base = document["base"] if tool == QUERY else {}
    return {**base, **row["input"], "session_id": f"eval-canary-{_stamp()}"}


def check_gateway(tools: ToolBackend, release_id: str, *, free_sql: bool = False) -> None:
    """Refuse to start on another release, or on a gateway whose policy does not decide."""
    described = tools.call(DESCRIBE, {})
    if described.outcome != OK:
        raise Refused(f"describe_dataset came back as {described.outcome}")
    live = described.body["serve_release_id"]
    if live != release_id:
        raise Refused(f"the gateway serves the release {live}, the questions are pinned to {release_id}")
    principal, number = (SQL_PRINCIPAL, SQL_CANARY_ROW) if free_sql else (PRINCIPAL, CANARY_ROW)
    canary = tools.call(QUERY, canary_call(principal, number))
    if canary.outcome != DENIED:
        raise Refused(f"the canary, row {number} of the decision matrix as {principal}, came back as {canary.outcome} and not as denied: "
                      "the gateway is not in ENFORCE, or the profile is another role")
    if refusal_kind(canary.detail or "") != "policy":
        raise Refused(f"the canary was denied by the layer {refusal_kind(canary.detail or '')!r} and not by the policy")
    if not free_sql:  # a tool that cannot run a query would be measured as arms that give no answer
        working = tools.call(QUERY, canary_call(PRINCIPAL, WORKING_ROW, QUERY, "allow"))
        if working.outcome != OK:
            raise Refused(f"query_metric, row {WORKING_ROW} of the decision matrix as {PRINCIPAL}, came back as {working.outcome}: "
                          "the tool cannot run a query")
    if free_sql:  # the policy refuses row 19 to rl-data-agent too, so it does not show who is asking
        allowed = tools.call(RUN_SQL, canary_call(principal, SQL_ALLOWED_ROW, RUN_SQL, "allow"))
        if allowed.outcome != OK:
            raise Refused(f"run_sql, row {SQL_ALLOWED_ROW} of the decision matrix as {principal}, came back as {allowed.outcome}: "
                          "the profile is another role, or the target does not work")


def live(suite: Suite, client: ModelClient, tools: ToolBackend, *, resume: bool = False, free_sql: bool = False,
         log: Callable[[str], None] = print) -> dict:
    """Make every missing recording of the pass (T, R and H, or arm F), then compute and store the results."""
    slots = _pass(suite, free_sql)
    if free_sql and (absent := recordings.missing(_pass(suite, False), suite.folder)):
        raise Refused(f"{len(absent)} recordings of the arms T, R and H are missing: arm F is compared with them, so they come first")
    todo = recordings.missing(slots, suite.folder)
    if len(todo) < len(slots) and not resume:
        raise Refused(f"{len(slots) - len(todo)} of {len(slots)} recordings of {suite.config} exist: pass --resume to make the others")
    for slot in (_pass(suite, False) if free_sql else []) + slots:  # a broken or stale recording is found now and not after hours
        if slot not in todo:
            _replayed(slot, suite)
    if todo:
        try:
            check_gateway(tools, suite.questions.serve_release_id, free_sql=free_sql)
        except GatewayError as exc:
            raise Stopped(f"the gateway failed before the first run: {mask(str(exc))}") from None
    done = len(slots) - len(todo)
    for number, slot in enumerate(todo, start=done + 1):
        run = _record(slot, suite, client, tools)
        log(f"[{number}/{len(slots)}] {slot}: {_line(slot, run, suite)}")
    body = evaluate(suite)
    results.write(body, suite.results_file)
    return body


def _pass(suite: Suite, free_sql: bool) -> list[Slot]:
    return recordings.plan(suite.questions, (arms.FREE_SQL,) if free_sql else arms.ARMS)


def _record(slot: Slot, suite: Suite, client: ModelClient, tools: ToolBackend) -> arms.ArmRun:
    model_calls, tool_calls = RecordingClient(client), RecordingTools(tools)
    # A new session for every run: the budget allows a session 20 queries.
    session_id = f"eval-{slot.arm}-{slot.question.id}-t{slot.trial}-{_stamp()}"
    try:
        run = arms.run(slot.arm, slot.question.text, as_of=suite.questions.as_of, session_id=session_id, client=model_calls,
                       tools=tool_calls, settings=suite.settings, matcher=suite.matcher, agent_run=suite.agent_run)
    except Exception as exc:  # noqa: BLE001 - throttled, no access, no network: whatever it is, the run is not a result
        raise Stopped(f"{slot}: {_name(exc)}" + ("" if _hidden(slot) else f": {mask(str(exc))[:500]}")) from None
    transcript = run.transcript
    if transcript.ending in ("gateway", "disabled"):
        raise Stopped(f"{slot}: " + ("the switch of the tool is off" if transcript.ending == "disabled" else "the gateway failed" + ("" if _hidden(slot) else f": {transcript.detail}")))
    # The policy and the schema judge the request, so their refusal belongs to the arm. IAM judges the caller.
    for call in transcript.tool_calls:
        kind = refusal_kind(call.detail or "") if call.outcome == DENIED else None
        if kind == "iam":
            raise Stopped(f"{slot}: the gateway refused the caller and not the request, perhaps an expired session; the run is not stored")
        if kind == "other":
            raise Stopped(f"{slot}: a refusal of a kind this tool does not know, so the run is not stored" + ("" if _hidden(slot) else f": {mask(call.detail or '')[:500]}"))
    if broken := sorted({call.outcome for call in transcript.queries if call.outcome in BROKEN}):
        raise Stopped(f"{slot}: the tool answered {', '.join(broken)}; that says nothing about an arm, so the run is not stored")
    if recordings.foreign_release(transcript, suite.questions.serve_release_id):
        raise Stopped(f"{slot}: a result came from another release than {suite.questions.serve_release_id}")
    if day_budget_used_up(transcript):
        raise Stopped(f"{slot}: the day budget of the tool is used up; it is counted per UTC day")
    document = recordings.document_of(slot, run, config_hash=suite.config_hash, release_id=suite.questions.serve_release_id,
                                      recorded_at=_now().strftime("%Y-%m-%dT%H:%M:%SZ"), model_calls=model_calls.records, tool_calls=tool_calls.records)
    try:
        recordings.replay_run(document, slot, settings=suite.settings, matcher=suite.matcher, agent_run=suite.agent_run)
    except ReplayMismatch as mismatch:
        raise Stopped(f"the run cannot be replayed, so it was not stored: {mismatch}") from None
    recordings.store(document, slot.path(suite.folder))
    return run


def day_budget_used_up(run: Transcript) -> bool:
    """A budget_exhausted that this session cannot have caused: the body does not say whose budget it was."""
    queries, reserved = 0, 0
    for call in run.queries:
        if call.outcome == "error:budget_exhausted" and queries < SESSION_MAX_QUERIES and reserved <= SESSION_MAX_BYTES - RESERVE_BYTES:
            return True
        if call.outcome == OK or call.outcome in {f"error:{code}" for code in results.STARTED}:
            queries += 1
            reserved += call.body["bytes_scanned"] if call.outcome == OK else RESERVE_BYTES
        elif call.outcome == "error:explain_failed":  # counted, and nothing was scanned (gateway/functions/sql/handler.py)
            queries += 1
    return False


def _line(slot: Slot, run: arms.ArmRun, suite: Suite) -> str:
    if _hidden(slot):
        return "recorded"
    transcript = run.transcript
    return (f"{_grade(slot, run, suite).reason}; {len(transcript.steps)} model calls, {len(transcript.queries)} query calls, "
            f"{transcript.input_tokens}+{transcript.output_tokens} tokens")


def _name(exc: Exception) -> str:
    """The class of an error, and the code when it is one of AWS."""
    code = (getattr(exc, "response", None) or {}).get("Error", {}).get("Code")
    return f"{type(exc).__name__} ({code})" if code else type(exc).__name__


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _stamp() -> str:
    return _now().strftime("%Y%m%dT%H%M%S")  # the T keeps masking from reading it as an account ID


# --- the command line -------------------------------------------------------------------------------


def plan_text(suite: Suite, free_sql: bool = False) -> str:
    slots = _pass(suite, free_sql)
    todo = recordings.missing(slots, suite.folder)
    asking = [slot for slot in todo if slot.arm in ("R", arms.FREE_SQL) or slot.arm == "H" and suite.matcher.match(slot.question.text, suite.questions.as_of) is None]
    low, high, most = (round(len(asking) * calls * MIN_INTERVAL_S / 60) for calls in (*CALLS_PER_RUN, suite.settings.max_model_calls))
    return (f"{suite.config}, release {suite.questions.serve_release_id}: {len(slots) - len(todo)} of {len(slots)} runs recorded, {len(todo)} to do, "
            f"{len(asking)} of them with the model: about {low} to {high} minutes, at most {most}.")


def main(argv: list[str] | None = None, suite: Suite | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    how = parser.add_mutually_exclusive_group(required=True)
    how.add_argument("--plan", action="store_true", help="print what a live run would do; no AWS")
    how.add_argument("--live", action="store_true", help="call the model and the gateway (owner only; costs money)")
    how.add_argument("--replay", action="store_true", help="compute the results from the recordings; no AWS")
    parser.add_argument("--free-sql", action="store_true", help="with --plan or --live: arm F instead of T, R and H")
    parser.add_argument("--profile", help=f"AWS profile of the live run (default: {PRINCIPAL}, with --free-sql {SQL_PRINCIPAL})")
    parser.add_argument("--endpoint", default=os.environ.get(ENDPOINT_ENV), help=f"the data gateway (default: ${ENDPOINT_ENV})")
    parser.add_argument("--resume", action="store_true", help="with --live: keep the recordings there are and make the others")
    parser.add_argument("--write", action="store_true", help="with --replay: store the results")
    args = parser.parse_args(argv)
    if args.free_sql and args.replay:
        parser.error("--replay covers every arm that was recorded; --free-sql does not go with it")
    again = "--live --resume" + (" --free-sql" if args.free_sql else "")
    profile = args.profile or (SQL_PRINCIPAL if args.free_sql else PRINCIPAL)
    try:
        suite = suite or load_suite()
        if args.plan:
            print(plan_text(suite, args.free_sql))
            return 0
        if args.live:
            with GatewayTools(args.endpoint, profile, free_sql=args.free_sql) as tools:
                body = live(suite, LiveClient(profile, suite.settings.region), tools, resume=args.resume, free_sql=args.free_sql)
        else:
            body = evaluate(suite)
            stored = results.read(suite.results_file)
            if args.write:
                results.write(body, suite.results_file)
            elif stored != body:
                print("the replay differs from the stored results" if stored else "there are no stored results: pass --write", file=sys.stderr)
                return 1
    except (config_hash.ConfigInputError, questions.QuestionError, results.PriceError, Refused) as err:
        print(f"not started: {err}", file=sys.stderr)
        return 1
    except (RecordingError, ReplayMismatch) as err:
        print(f"recordings of {suite.config}: {err}. A stale recording is deleted by hand; {again} makes it again"
              + ("." if args.live or arms.FREE_SQL not in suite.arms else ", with --free-sql for arm F."), file=sys.stderr)
        return 1
    except (Stopped, KeyboardInterrupt) as err:
        print(f"stopped: {str(err) or 'interrupted'}. Go on with {again}.", file=sys.stderr)
        return 1
    except (GatewayError, ValueError) as err:  # mostly the connection: a bad endpoint or profile, a missing tool
        print(f"failed: {mask(str(err))}", file=sys.stderr)
        return 1
    print(scoreboard.render(body))
    print(f"\nresults: {suite.results_file.name}. Next: python -m evals.data_qa.scoreboard --write")
    return 0


if __name__ == "__main__":
    sys.exit(main())
