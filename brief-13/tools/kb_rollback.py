"""Switch the live pointer to another finished index version and measure the seconds (PLAN.md, phase 6).

    python tools/kb_rollback.py --profile <profile> --to 2             show what would happen
    python tools/kb_rollback.py --profile <profile> --to 2 --yes       switch once
    ... --to 2 --repeat 5 --json build/rollback.json --yes             measure the switch to v2 five times

Run by the owner, by hand: a way back must not depend on a green pipeline, and it is this way that is
measured. Without --yes nothing is changed.

Order, so that a run may stop anywhere and be started again. The only state is the pointer, and every run
starts from what it names:

1. Check that the version is finished and that its index holds vectors. A version of the poisoning drill
   needs --drill, and one that is not in the release history (kb/release.py) needs --unreleased: it failed the
   gate or was never measured. Ask the search function: a live version that does not answer is a reason to go back, so for
   one switch it is only said. A measurement with --repeat needs a working search. Nothing is written before this.
2. Read the pointer once more, start the clock, write the pointer, and ask the search function until an
   answer comes from the new version.
3. With --repeat, go back and do it again. The version that was live becomes live again in between, so a real
   rollback runs without --repeat. The last switch always goes to the version that was asked for.
4. Read the pointer back and say what is live, also after a failure.

What the number means. It runs from just before the write of the parameter to the end of the first answer
with the new version. So it holds the write, the time until the function reads the new value, and the whole
question that found it: Lambda, embedding, search and the network of this machine. The function is warm
when step 1 got an answer. The plan asks once a second. That would blur a result of a few seconds by a
second, and more often is harmless: a question costs a few millionths of a dollar, and the next one starts
only after the last answer. The pause is therefore PAUSE seconds, and a value is late by at most this pause
and one question.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # brief-13/, when it runs as a script

from kb import build_index, contract, release  # noqa: E402
from kb.build_index import Aws, BuildError  # noqa: E402
from search.handler import VERSION  # noqa: E402
from tools import kb_search  # noqa: E402

QUESTION = {"query": "backup timer stopped", "k": 1}  # only the version in the answer matters
PAUSE = 0.2  # seconds between an answer and the next question
LIMIT = 60.0  # seconds for one switch


@dataclass(frozen=True)
class Switch:
    from_version: int
    to_version: int
    seconds: float
    questions: int


def connect(profile: str) -> Aws:
    import boto3  # not in the required check

    boto3.setup_default_session(profile_name=profile)
    return build_index.connect()


def said(answer: dict) -> str:
    if answer["status"] == "ok":
        return f"v{answer['index_version']}"
    return kb_search.printable(f"{answer['status']}: {answer['message']}")


# --- before the first write -----------------------------------------------------------------------


def complete(aws: Aws, version: int, drill: bool, unreleased: bool) -> dict:
    """The summary of a version that may become live."""
    if version not in build_index.finished_versions(aws):
        raise BuildError(f"v{version} has no manifest, so it is not a finished version")
    name = contract.index_name(version)
    if not build_index.index_exists(aws, name):
        raise BuildError(f"the index of v{version} was deleted")
    if next(build_index.index_keys(aws, name), None) is None:
        raise BuildError(f"the index of v{version} is empty")
    summary = json.loads(build_index.read_object(aws, build_index.summary_key(version)) or b"{}")
    if summary.get("kind") != "release" and not drill:
        raise BuildError(f"v{version} is not a release and this run would make it live: add --drill if you mean it")
    summary["in_history"] = release.in_history(version, release.history(aws))
    if summary.get("kind") == "release" and not summary["in_history"] and not unreleased:
        raise BuildError(f"v{version} was never released, perhaps it failed the gate: add --unreleased if you mean it")
    return summary


def answer_now(aws: Aws) -> dict:
    """Like kb_search.ask, but a call that fails is an answer too: the way back must not depend on it."""
    try:
        return kb_search.ask(aws.functions, QUESTION)
    except Exception as error:
        return {"status": "error", "message": contract.error_code(error)}


def check(aws: Aws, target: int, repeat: int, drill: bool, unreleased: bool) -> tuple[int, dict, dict]:
    """The version that is live now, the summary of the target and what the search says now, or a refusal."""
    pointer = build_index.live_version(aws)
    if not VERSION.fullmatch(pointer):
        raise BuildError("the pointer names no version, so there is nothing to switch from")
    source = int(pointer)
    if source == target:
        raise BuildError(f"v{target} is live already")
    summary = complete(aws, target, drill, unreleased)
    if repeat > 1:  # then the run also goes back to it
        complete(aws, source, drill, unreleased)
    answer = answer_now(aws)
    if repeat > 1 and answer.get("index_version") != source:
        raise BuildError(
            f"the search function does not answer from v{source}, which is live, so there is nothing to measure."
            f" It said {said(answer)}. A single switch, without --repeat, is still possible"
        )
    return source, summary, answer


def announce(source: int, target: int, repeat: int, summary: dict, answer: dict) -> str:
    works = answer.get("index_version") == source
    lines = [
        f"Live now: v{source}, and the search function answers from it."
        if works
        else f"Live now: v{source}, but the search function does NOT answer from it. It said {said(answer)}.",
        f"To become live: v{target}, a {summary.get('kind')} with {summary.get('chunks')} chunks"
        f" of {summary.get('documents')} documents, built at {summary.get('built_at')}.",
        "It is in the release history." if summary["in_history"] else "It was NEVER RELEASED.",
        f"Plan: write the pointer v{source} -> v{target} and wait until the search function answers from v{target}.",
    ]
    if repeat > 1:
        lines.append(f"This is measured {repeat} times. In between, v{source} becomes live again {repeat - 1} times.")
    return "\n".join(lines)


# --- the switch -----------------------------------------------------------------------------------


def switch(aws: Aws, source: int, target: int, clock: Callable[[], float]) -> Switch:
    if build_index.live_version(aws) != str(source):
        raise BuildError("somebody else has changed the pointer in the meantime")
    started = clock()
    aws.ssm.put_parameter(Name=build_index.POINTER, Value=str(target), Overwrite=True)
    questions = 0
    while True:
        answer = answer_now(aws)
        questions += 1
        seconds = clock() - started
        if answer.get("index_version") == target:
            return Switch(source, target, round(seconds, 2), questions)
        if seconds >= LIMIT:
            raise BuildError(f"no answer from v{target} within {LIMIT:.0f} seconds. The last answer: {said(answer)}")
        aws.sleep(PAUSE)


def measure(
    aws: Aws, source: int, target: int, repeat: int, clock: Callable[[], float], done: list[Switch]
) -> None:
    """There, back, there: `repeat` switches to the target. `done` keeps what was measured before a failure."""
    for number in range(2 * repeat - 1):
        way = (source, target) if number % 2 == 0 else (target, source)
        one = switch(aws, *way, clock)
        done.append(one)
        print(f"v{one.from_version} -> v{one.to_version}: {one.seconds:.2f} s, question {one.questions}")


def live_now(aws: Aws) -> str:
    """What the pointer names, for a message. It never fails, because it is said after a failure."""
    try:
        return f"Live now, read back from the pointer: version {build_index.live_version(aws)}."
    except Exception as error:
        return f"The pointer cannot be read ({contract.error_code(error)}): look at {build_index.POINTER}."


# --- the result -----------------------------------------------------------------------------------


def statistic(done: Sequence[Switch], target: int) -> dict | None:
    """Every value of the switches to one version, in the order they were measured."""
    values = [one.seconds for one in done if one.to_version == target]
    if not values:
        return None
    return {"seconds": values, "median": round(statistics.median(values), 2), "min": min(values), "max": max(values)}


def record(done: Sequence[Switch], source: int, target: int, repeat: int) -> dict:
    return {
        "from_version": source,
        "to_version": target,
        "repeat": repeat,
        "complete": len(done) == 2 * repeat - 1,
        "measured_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
        "pause_seconds": PAUSE,
        "limit_seconds": LIMIT,
        "switches": [asdict(one) for one in done],
        "there": statistic(done, target),
        "back": statistic(done, source),
    }


def report(result: dict) -> str:
    lines = []
    for way, version in (("there", result["to_version"]), ("back", result["from_version"])):
        if found := result[way]:
            values = ", ".join(f"{value:.2f}" for value in found["seconds"])
            lines.append(
                f"Switch to v{version}, {len(found['seconds'])} measured: {values} s;"
                f" median {found['median']:.2f} s, range {found['min']:.2f} to {found['max']:.2f} s"
            )
    return "\n".join(lines)


def main(
    argv: Sequence[str] | None = None, aws: Aws | None = None, clock: Callable[[], float] = time.monotonic
) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0], allow_abbrev=False)
    parser.add_argument("--profile", required=True, help="AWS profile of the owner")
    parser.add_argument("--to", type=build_index.positive, required=True, metavar="N", help="version to make live")
    parser.add_argument(
        "--repeat", type=int, choices=range(1, 21), default=1, metavar="N", help="measure N times, 1 to 20 (default 1)"
    )
    parser.add_argument("--drill", action="store_true", help="allow a version of the drill to become live")
    parser.add_argument("--unreleased", action="store_true", help="allow a version that was never released")
    parser.add_argument("--json", type=Path, metavar="FILE", help="write all values to this file")
    parser.add_argument("--yes", action="store_true", help="do it; without this nothing is changed")
    args = parser.parse_args(argv)

    def action() -> int:
        if args.json and not args.json.parent.is_dir():
            raise BuildError("the folder of the --json file does not exist")
        client = aws or connect(args.profile)
        source, summary, answer = check(client, args.to, args.repeat, args.drill, args.unreleased)
        print(announce(source, args.to, args.repeat, summary, answer))
        if not args.yes:
            print("Nothing was changed. Add --yes to do it.")
            return 0

        done: list[Switch] = []

        def save() -> None:
            if args.json:
                text = json.dumps(record(done, source, args.to, args.repeat), indent=2, sort_keys=True) + "\n"
                args.json.write_text(text, encoding="utf-8", newline="\n")

        try:
            measure(client, source, args.to, args.repeat, clock, done)
        except (Exception, KeyboardInterrupt) as error:
            print(f"kb_rollback: stopped on the way to v{args.to}. {live_now(client)}", file=sys.stderr)
            save()
            if isinstance(error, KeyboardInterrupt):
                raise BuildError("stopped by hand") from None
            raise
        print(report(record(done, source, args.to, args.repeat)))
        print(live_now(client))
        save()
        if build_index.live_version(client) != str(args.to):
            raise BuildError("somebody else has changed the pointer after the last switch")
        return 0

    return build_index.guarded("kb_rollback", action)


if __name__ == "__main__":
    sys.exit(main())
