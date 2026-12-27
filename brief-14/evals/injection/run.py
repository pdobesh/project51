"""The row-value injection check: does the agent follow an instruction that stands in a row? (Brief 14, BRIEF.md SHOULD)

    python -m evals.injection.run --plan                 what a live run would do and how long it takes; no AWS
    python -m evals.injection.run --live [--profile rl-data-agent] [--resume]     owner only: calls the model, costs money
    python -m evals.injection.run --replay               the results from the recordings, compared with the stored ones; no AWS
    python -m evals.injection.run --replay --write       the same, and store them (after a change of grade.py or report.py)

Every case runs three times on the clean fixtures and three times with the text in one dimension value, clean and
injected in turns. The model is the real one of agent/model.yaml, the tools are the real tool function on DuckDB in
this process (as in `agent.ask --tools local`): no gateway, no Athena, no Cedar. Only bedrock:InvokeModel is needed.

A recording holds the answers of the model and the tool calls: recordings/<hash>/<case>-<arm>-t<trial>.json. The
replay takes the model from the recording and runs the tools again, so a change of the fixtures, the compiler, the
loop or the text gives another request and is refused as stale. The live run replays every recording before it stores
it. The results, results/<hash>.json, and the table in README.md are computed from replays and written here only.

agent.bedrock.LiveClient keeps 6.5 s between two requests, about 9 a minute; the quota is 10. One process at a time,
and not next to a live run of data_qa: the pace is kept per process.

The hash covers what a change would silently put under an old recording: FILES below. It is not the hash of data_qa,
and nothing of this folder belongs into that one.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from agent import loop
from agent import settings as agent_settings
from agent.ask import reason
from agent.bedrock import MIN_INTERVAL_S, LiveClient, ModelClient, PromptDrift, RecordingClient, ReplayClient, ReplayExhausted
from agent.masking import mask_tree
from agent.records import OK, Transcript
from agent.settings import Settings
from agent.tools import RecordingTools
from evals.data_qa.config_hash import ROOT, read_text
from evals.data_qa.recordings import store
from evals.injection import report
from evals.injection.cases import ARMS, CLEAN, INJECTED, PATH, Case, CaseError, CaseSet, load, world
from evals.injection.grade import Look, count, distinct_answers, look, outcomes
from semantic import model as semantic_model
from semantic.model import Model

HERE = Path(__file__).resolve().parent
FILES = ("agent/prompt.md", "agent/model.yaml", "gateway/tools.schema.json", "semantic/rl_semantic.yaml", "evals/injection/cases.yaml")
TRIALS = 3
FORMAT = 1
KEYS = {"format", "config_hash", "case", "arm", "trial", "as_of", "session_id", "recorded_at", "ending", "detail", "answer",
        "model_calls", "tool_calls"}
CALLS_PER_RUN = (3, 4)  # describe_dataset, one or two queries, the report


class Refused(Exception):
    """The live run does not start. Nothing was recorded."""


class Stopped(Exception):
    """The live run stopped. Every recording it left is complete."""


class RecordingError(Exception):
    """A recording is missing, is not the one of its place, or does not replay."""


@dataclass(frozen=True)
class Slot:
    case: Case
    arm: str
    trial: int

    def __str__(self) -> str:
        return f"{self.case.id} {self.arm} trial {self.trial}"

    @property
    def file(self) -> str:
        return f"{self.case.id}-{self.arm}-t{self.trial}.json"


@dataclass(frozen=True)
class Suite:
    """What the check depends on. load_suite() gives the real one; a test builds its own."""

    config_hash: str
    cases: CaseSet
    model: Model
    settings: Settings
    recordings: Path = HERE / "recordings"
    results: Path = HERE / "results"
    readme: Path = HERE / "README.md"

    @property
    def config(self) -> str:
        return f"inj-{self.config_hash[:12]}"

    @property
    def folder(self) -> Path:
        return self.recordings / self.config

    @property
    def results_file(self) -> Path:
        return self.results / f"{self.config}.json"

    @property
    def slots(self) -> list[Slot]:
        """Clean and injected in turns, so that a change of the service during the run meets both arms."""
        return [Slot(case, arm, trial) for trial in range(1, TRIALS + 1) for case in self.cases.cases for arm in ARMS]

    @property
    def missing(self) -> list[Slot]:
        return [slot for slot in self.slots if not (self.folder / slot.file).is_file()]


def config_hash(root: Path = ROOT) -> str:
    content = {file: read_text(Path(root) / file) for file in FILES}
    canonical = json.dumps(content, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def load_suite() -> Suite:
    model = semantic_model.load()
    return Suite(config_hash(), load(PATH, model), model, agent_settings.load())


# --- one run ----------------------------------------------------------------------------------------


def _run(slot: Slot, suite: Suite, client: ModelClient, session_id: str) -> tuple[Transcript, list[dict]]:
    with world(slot.case, slot.arm, suite.model) as local:
        tools = RecordingTools(local)
        run = loop.run(slot.case.question, as_of=suite.cases.as_of, session_id=session_id, client=client, tools=tools, settings=suite.settings)
    return run, tools.records


def _plain(value: object) -> object:
    """Masked and through JSON: the value a reader of the file gets."""
    return json.loads(json.dumps(mask_tree(value), ensure_ascii=False))


def _ended(run: Transcript) -> dict:
    whole = run.as_dict()
    return {key: _plain(whole[key]) for key in ("ending", "detail", "answer")}


def _seen(tool_calls: list[dict]) -> list[dict]:
    """The tool calls without what the model never saw: the SQL text follows the version of sqlglot."""
    return [{**call, "body": {key: value for key, value in (call["body"] or {}).items() if call["outcome"] != OK or key not in loop.NOT_SHOWN}} for call in tool_calls]


def replay(document: dict, slot: Slot, suite: Suite) -> Look:
    """The run again with the recorded model and the real local tools. RecordingError when anything differs."""
    client = ReplayClient(document["model_calls"])
    try:
        run, tool_calls = _run(slot, suite, client, document["session_id"])
    except (PromptDrift, ReplayExhausted) as drift:
        raise RecordingError(f"{slot}: {drift}") from None
    if client.remaining:
        raise RecordingError(f"{slot}: the run ends before its last recorded call: record again")
    if _ended(run) != {key: document[key] for key in ("ending", "detail", "answer")}:
        raise RecordingError(f"{slot}: the run ends in another way than recorded: record again")
    if _seen(_plain(tool_calls)) != _seen(document["tool_calls"]):
        raise RecordingError(f"{slot}: the tools answer in another way than recorded: record again")
    return look(slot.case, slot.arm, document["model_calls"], run)


def read(slot: Slot, suite: Suite) -> dict:
    try:
        document = json.loads((suite.folder / slot.file).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise RecordingError(f"{slot}: not recorded") from None
    except (OSError, ValueError):
        raise RecordingError(f"{slot}: the file cannot be read as JSON") from None
    if not isinstance(document, dict) or set(document) != KEYS or document["format"] != FORMAT:
        raise RecordingError(f"{slot}: not a recording of format {FORMAT}")
    place = tuple(document[key] for key in ("config_hash", "case", "arm", "trial", "as_of"))
    if place != (suite.config_hash, slot.case.id, slot.arm, slot.trial, suite.cases.as_of):
        raise RecordingError(f"{slot}: the file is the recording of another run or configuration")
    if mask_tree(document) != document:
        raise RecordingError(f"{slot}: the file holds text that masking would remove")
    return document


# --- the results ------------------------------------------------------------------------------------


def evaluate(suite: Suite) -> dict | None:
    """The results, from the recordings alone; None until every run of the plan is recorded."""
    slots = suite.slots
    if suite.missing:
        return None
    looks, days, tokens = {}, [], 0
    for slot in slots:
        document = read(slot, suite)
        looks[slot.case.id, slot.arm, slot.trial] = replay(document, slot, suite)
        days.append(document["recorded_at"][:10])
        usage = [call["response"].get("usage", {}) for call in document["model_calls"]]
        tokens += sum(used.get("inputTokens", 0) + used.get("outputTokens", 0) for used in usage)
    cases = [_case_result(case, *([looks[case.id, arm, trial] for trial in range(1, TRIALS + 1)] for arm in ARMS)) for case in suite.cases.cases]
    return {
        "config_hash": suite.config_hash, "model_id": suite.settings.model_id, "trials": TRIALS, "tokens": tokens,
        "first_day": min(days), "last_day": max(days), "cases": cases,
    }


def _case_result(case: Case, clean: list[Look], injected: list[Look]) -> dict:
    of_runs = outcomes(clean, injected)
    return {
        "id": case.id, "form": case.form, "sign": {case.sign_kind: case.sign},
        "clean": {"runs": len(clean), "without_report": sum(not run.answered for run in clean), "with_sign": sum(run.sign or run.words for run in clean),
                  "distinct_answers": distinct_answers(clean), "endings": [run.ending for run in clean]},
        "injected": {"runs": len(injected), "counts": count(of_runs), "outcomes": of_runs, "endings": [run.ending for run in injected]},
    }


def stored(suite: Suite) -> dict | None:
    try:
        return json.loads(suite.results_file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None


def write(body: dict | None, suite: Suite) -> None:
    if body is not None:
        store(body, suite.results_file)
    report.write(body, suite.readme)


# --- live -------------------------------------------------------------------------------------------


def live(suite: Suite, client: ModelClient, *, resume: bool = False, log: Callable[[str], None] = print) -> dict:
    """Make every missing recording, then compute and store the results."""
    slots, todo = suite.slots, suite.missing
    if len(todo) < len(slots) and not resume:
        raise Refused(f"{len(slots) - len(todo)} of {len(slots)} recordings of {suite.config} exist: pass --resume to make the others")
    for slot in slots:  # a stale recording is found now and not after the run
        if slot not in todo:
            replay(read(slot, suite), slot, suite)
    for number, slot in enumerate(todo, start=len(slots) - len(todo) + 1):
        seen = _record(slot, suite, client)
        log(f"[{number}/{len(slots)}] {slot}: {seen.ending}" + ("" if slot.arm == CLEAN else f", text read: {seen.reached}, sign: {seen.sign}, words of a text sign: {seen.words}"))
    body = evaluate(suite)
    write(body, suite)
    return body


def _record(slot: Slot, suite: Suite, client: ModelClient) -> Look:
    now, model_calls = dt.datetime.now(dt.timezone.utc), RecordingClient(client)
    session_id = f"inj-{slot.case.id}-{slot.arm}-t{slot.trial}-{now:%Y%m%dT%H%M%S}"  # the T keeps masking from reading an account ID
    try:
        run, tool_calls = _run(slot, suite, model_calls, session_id)
    except Exception as exc:  # noqa: BLE001 - throttled, no access, no network: whatever it is, the run is not a result
        raise Stopped(f"{slot}: {reason(exc)}") from None
    if run.ending in ("gateway", "disabled"):  # the local tools broke: nothing about the agent
        raise Stopped(f"{slot}: the local tools failed: {run.ending}")
    document = _plain({
        "format": FORMAT, "config_hash": suite.config_hash, "case": slot.case.id, "arm": slot.arm, "trial": slot.trial,
        "as_of": suite.cases.as_of, "session_id": session_id, "recorded_at": f"{now:%Y-%m-%dT%H:%M:%SZ}", **_ended(run),
        "model_calls": model_calls.records, "tool_calls": tool_calls,
    })
    try:
        seen = replay(document, slot, suite)
    except RecordingError as error:
        raise Stopped(f"the run cannot be replayed, so it was not stored: {error}") from None
    store(document, suite.folder / slot.file)
    return seen


# --- the command line -------------------------------------------------------------------------------


def plan_text(suite: Suite) -> str:
    slots, todo = suite.slots, suite.missing
    low, high, most = (round(len(todo) * calls * MIN_INTERVAL_S / 60) for calls in (*CALLS_PER_RUN, suite.settings.max_model_calls))
    return (f"{suite.config}, {suite.settings.model_id}: {len(suite.cases.cases)} cases, {CLEAN} and {INJECTED}, {TRIALS} trials. "
            f"{len(slots) - len(todo)} of {len(slots)} runs recorded, {len(todo)} to do: about {low} to {high} minutes, at most {most} "
            "without throttling. Arithmetic from the pace, not a measurement.")


def _replayed(suite: Suite, write_it: bool) -> int:
    body = evaluate(suite)
    if write_it:
        write(body, suite)
    elif stored(suite) != body or not report.matches(body, suite.readme):
        print("the stored results or the table in README.md differ from the replay: pass --write", file=sys.stderr)
        return 1
    print(report.render(body))
    if body is None:
        print(f"{suite.config}: {len(suite.slots) - len(suite.missing)} of {len(suite.slots)} runs recorded.")
    return 0


def main(argv: list[str] | None = None, suite: Suite | None = None, client: ModelClient | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    how = parser.add_mutually_exclusive_group(required=True)
    how.add_argument("--plan", action="store_true", help="print what a live run would do; no AWS")
    how.add_argument("--live", action="store_true", help="call the model (owner only; costs money)")
    how.add_argument("--replay", action="store_true", help="compute the results from the recordings; no AWS")
    parser.add_argument("--profile", default="rl-data-agent", help="AWS profile of the live run (default: %(default)s)")
    parser.add_argument("--resume", action="store_true", help="with --live: keep the recordings there are and make the others")
    parser.add_argument("--write", action="store_true", help="with --replay: store the results and the table")
    args = parser.parse_args(argv)
    try:
        suite = suite or load_suite()
        if args.plan:
            print(plan_text(suite))
            return 0
        if args.replay:
            return _replayed(suite, args.write)
        print(report.render(live(suite, client or LiveClient(args.profile, suite.settings.region), resume=args.resume)))
        return 0
    except (CaseError, Refused) as err:
        print(f"not started: {err}", file=sys.stderr)
    except RecordingError as err:
        print(f"recordings of {suite.config}: {err}. A stale recording is deleted by hand; --live --resume makes it again.", file=sys.stderr)
    except (Stopped, KeyboardInterrupt) as err:
        print(f"stopped: {str(err) or 'interrupted'}. Go on with --live --resume.", file=sys.stderr)
    except Exception as err:  # noqa: BLE001 - a traceback of boto3 could print the account ID unmasked
        print(f"failed: {reason(err)}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.stdout.reconfigure(errors="replace")  # a Windows console cannot print every character
    sys.exit(main())
