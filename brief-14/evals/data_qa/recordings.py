"""The recordings of the suite data_qa: one file per run, stored under the configuration hash (PLAN.md B4, B7).

    recordings/<cfg-hash>/<dev|heldout>/<arm>/<question>-t<trial>.json

A recording holds every model call (the response and the SHA-256 of the request), every tool call, and how the
run ended. It holds no question text: the ID names it. Everything is masked (agent/masking.py).

HELD-OUT: the folder heldout/ holds the transcripts of held-out questions. The gate needs them in the
repository, so the folder is the barrier: whoever writes the prompt or the templates does not open it.

replay_run() runs the same code as the live run, with the recorded answers in place of the model and the
gateway, and refuses (ReplayMismatch) when anything differs: a request, a tool call, a call too many or too few,
or the ending. The live run replays each recording before it stores it, so a recording that cannot be replayed
is found after one run and not after hours, and the results are always computed from replays.

A file appears under its name only when it is complete: it is written next to it as .tmp and renamed.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

from agent.bedrock import PromptDrift, ReplayClient, ReplayExhausted
from agent.masking import mask_tree
from agent.records import OK, Transcript
from agent.settings import Settings
from agent.tools import ReplayTools
from evals.data_qa import arms
from evals.data_qa.arms import ArmRun
from evals.data_qa.questions import Question, QuestionSet
from evals.data_qa.templates import Matcher

FORMAT = 1
TRIALS = 3
KEYS = {"format", "config_hash", "arm", "question", "trial", "serve_release_id", "as_of", "session_id", "recorded_at",
        "label", "ending", "detail", "answer", "model_calls", "tool_calls"}


class RecordingError(Exception):
    """A file is not a complete recording of its place. The message holds no content of it."""


class ReplayMismatch(Exception):
    """The current code does not reproduce the recording: record again."""


@dataclass(frozen=True)
class Slot:
    """One run of the plan."""

    trial: int
    question: Question
    arm: str

    def __str__(self) -> str:
        return f"arm {self.arm}, {self.question.id}, trial {self.trial}"

    def path(self, folder: Path) -> Path:
        return folder / self.question.split / self.arm / f"{self.question.id}-t{self.trial}.json"


def plan(questions: QuestionSet, of_arms: tuple[str, ...] = arms.ARMS) -> list[Slot]:
    """Every run, one whole pass over the questions after another, so an interrupted run leaves full passes."""
    return [Slot(trial, question, arm) for trial in range(1, TRIALS + 1) for question in questions.questions for arm in of_arms]


def document_of(slot: Slot, run: ArmRun, *, config_hash: str, release_id: str, recorded_at: str, model_calls: list, tool_calls: list) -> dict:
    whole = run.transcript.as_dict()
    # Through JSON, so the document in memory is the one a reader of the file gets.
    return json.loads(json.dumps(mask_tree({
        "format": FORMAT, "config_hash": config_hash, "arm": slot.arm, "question": slot.question.id, "trial": slot.trial,
        "serve_release_id": release_id, "as_of": whole["as_of"], "session_id": whole["session_id"], "recorded_at": recorded_at,
        "label": run.label, "ending": whole["ending"], "detail": whole["detail"], "answer": whole["answer"],
        "model_calls": model_calls, "tool_calls": tool_calls,
    }), ensure_ascii=False))


def store(document: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(document, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    os.replace(temporary, path)


def load(slot: Slot, folder: Path, *, config_hash: str, release_id: str) -> dict:
    try:
        document = json.loads(slot.path(folder).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise RecordingError(f"{slot}: not recorded") from None
    except (OSError, ValueError):
        raise RecordingError(f"{slot}: the file cannot be read as JSON") from None
    if not isinstance(document, dict) or set(document) != KEYS or document["format"] != FORMAT:
        raise RecordingError(f"{slot}: not a recording of format {FORMAT}")
    place = (document["config_hash"], document["arm"], document["question"], document["trial"], document["serve_release_id"])
    if place != (config_hash, slot.arm, slot.question.id, slot.trial, release_id):
        raise RecordingError(f"{slot}: the file is the recording of another run, configuration or release")
    if mask_tree(document) != document:
        raise RecordingError(f"{slot}: the file holds text that masking would remove")
    return document


def missing(slots: list[Slot], folder: Path) -> list[Slot]:
    return [slot for slot in slots if not slot.path(folder).is_file()]


def holds(arm: str, folder: Path) -> bool:
    """Is there any file of this arm? A half-written one counts too: it must be finished or deleted, not overlooked."""
    return any(any(split.iterdir()) for split in folder.glob(f"*/{arm}"))


def strangers(slots: list[Slot], folder: Path) -> list[str]:
    """Files under the folder that belong to no run of the plan: a fourth trial, a leftover .tmp."""
    planned = {slot.path(folder) for slot in slots}
    return sorted(path.relative_to(folder).as_posix() for path in _files(folder) if path not in planned)


def _files(folder: Path) -> Iterator[Path]:
    return (path for path in folder.rglob("*") if path.is_file())


def replay_run(document: dict, slot: Slot, *, settings: Settings, matcher: Matcher,
               agent_run: Callable[..., Transcript] | None = None) -> ArmRun:
    """The run again, from its recording alone. No AWS."""
    client, tools = ReplayClient(document["model_calls"]), ReplayTools(document["tool_calls"])
    try:
        run = arms.run(slot.arm, slot.question.text, as_of=document["as_of"], session_id=document["session_id"],
                       client=client, tools=tools, settings=settings, matcher=matcher, agent_run=agent_run)
    except (PromptDrift, ReplayExhausted) as drift:
        raise ReplayMismatch(f"{slot}: {drift}") from None
    except Exception as exc:  # noqa: BLE001 - its text may quote the question or a row, and this may be held out
        raise ReplayMismatch(f"{slot}: the replay raised {type(exc).__name__}") from None
    if client.remaining or tools.remaining:
        raise ReplayMismatch(f"{slot}: the run ends before its last recorded call: record again")
    whole = json.loads(json.dumps(mask_tree(run.transcript.as_dict())))
    ended = {"label": run.label, **{key: whole[key] for key in ("ending", "detail", "answer")}}
    changed = [key for key, value in ended.items() if value != document[key]]
    if changed:
        raise ReplayMismatch(f"{slot}: the run ends with another {' and '.join(changed)} than recorded: record again")
    return run


def foreign_release(run: Transcript, release_id: str) -> bool:
    """Did any result of the run come from another release than the pinned one? Its rows have no gold then."""
    return any(call.outcome == OK and call.body["serve_release_id"] != release_id for call in run.tool_calls)
