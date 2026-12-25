"""Ask the data product one question (Brief 14, PLAN.md A9).

    python -m agent.ask "How many tasks were evaluated last month?"
                        [--profile rl-data-agent] [--endpoint URL] [--tools gateway|local]
                        [--as-of YYYY-MM-DD] [--json]

Prints the sentence, the status, the assumption, and for an answer the rows of the query it names with their
evidence ID, release and bytes scanned. --json prints the whole transcript instead. With the switch off it
prints "agent disabled".

--tools gateway (the default) sends every tool call through the gateway rl-data-tools, signed as the profile;
the endpoint comes from --endpoint or RL_DATA_GATEWAY_URL. --tools local runs the tool function on the
fixtures, which end on 2026-12-20: use --as-of 2026-12-21. The model is live in both cases and needs the
profile. Packages: requirements-agent.in.

Every run is a new session with its own query budget. Exit code: 0 when a report was delivered, also one that
refuses or asks back; 1 when there is no report or the run failed; 2 for a wrong command line.

What is printed is masked, the text of an error too: an AWS error names the account.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import json
import os
import sys
import uuid
from pathlib import Path

from agent import loop, periods, settings
from agent.bedrock import LiveClient
from agent.gateway_client import ENDPOINT_ENV, refusal_of
from agent.masking import mask, mask_tree
from agent.records import REPORTED, Transcript
from agent.tools import GatewayTools, LocalTools
from gateway.functions.metric.errors import DISABLED


SAVED = Path(__file__).resolve().parents[1] / "results" / "data-agent" / "demo"


def save(run: Transcript, profile: str, tools: str, folder: Path) -> Path:
    """The masked transcript as evidence, in a file of its own."""
    folder.mkdir(parents=True, exist_ok=True)
    now = dt.datetime.now(dt.timezone.utc)
    path = folder / f"ask-{now:%Y%m%dT%H%M%SZ}-{run.session_id[-8:]}.json"
    document = {"saved_at": f"{now:%Y-%m-%dT%H:%M:%SZ}", "profile": profile, "tools": tools, "transcript": run.as_dict()}
    path.write_text(json.dumps(mask_tree(document), indent=2) + "\n", encoding="utf-8", newline="\n")
    return path


def shown(text: str) -> str:
    """One masked line. A line break or a terminal escape in a row value or in the model's sentence could
    otherwise print a line that looks like ours, such as another evidence ID."""
    return mask("".join(char if char.isprintable() else " " for char in text))


def cell(value: object) -> str:
    if isinstance(value, str):
        return shown(value)
    return json.dumps(value)  # null, true and false as in the tool's body; a number has nothing to mask


def table(columns: list[dict], rows: list[list]) -> list[str]:
    lines = [[shown(column["name"]) for column in columns], *([cell(value) for value in row] for row in rows)]
    widths = [max(map(len, column)) for column in zip(*lines, strict=True)]
    lines.insert(1, ["-" * width for width in widths])
    return ["  ".join(text.ljust(width) for text, width in zip(line, widths, strict=True)).rstrip() for line in lines]


def text(run: Transcript) -> str:
    if run.ending == "disabled":
        return DISABLED
    if run.answer is None:
        return f"no answer: {run.ending}\n{shown(run.detail or '')}".rstrip()
    lines = [
        shown(run.answer.sentence),
        "",
        f"status         {run.answer.status}",
        f"assumption     {shown(run.answer.assumption) if run.answer.assumption else 'none stated'}",
    ]
    query = run.answered_query()
    if query is not None:
        body = query.body
        lines += ["", *table(body["columns"], body["rows"]), ""]
        if body["limit_reached"]:
            lines.append(f"The result was cut at the limit of {len(body['rows'])} rows: there may be more.")
        lines += [
            f"evidence       {shown(body['evidence_id'])}",
            f"release        {shown(body['serve_release_id'])}",
            f"bytes scanned  {body['bytes_scanned']}",
        ]
    return "\n".join(lines)


def reason(exc: BaseException) -> str:
    """What went wrong, in one masked line. The MCP client wraps the error in exception groups."""
    refused = refusal_of(exc)
    if refused is not None:
        return shown(str(refused))
    while isinstance(exc, BaseExceptionGroup):
        exc = exc.exceptions[0]
    return shown(f"{type(exc).__name__}: {exc}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("question")
    parser.add_argument("--profile", default="rl-data-agent", help="AWS profile that signs the model and gateway calls (default: %(default)s)")
    parser.add_argument("--endpoint", default=os.environ.get(ENDPOINT_ENV), help=f"URL of the gateway rl-data-tools (default: ${ENDPOINT_ENV})")
    parser.add_argument("--tools", choices=("gateway", "local"), default="gateway", help="local: the tool function on the fixtures (default: %(default)s)")
    parser.add_argument("--as-of", type=periods.day, help="the day the question is asked, YYYY-MM-DD (default: today, UTC)")
    parser.add_argument("--json", action="store_true", help="print the whole transcript as JSON")
    parser.add_argument("--save", action="store_true", help="save the masked transcript under results/data-agent/demo/")
    args = parser.parse_args(argv)
    if not args.question.strip():
        parser.error("the question is empty")
    try:
        backend = GatewayTools(args.endpoint, args.profile) if args.tools == "gateway" else contextlib.nullcontext(LocalTools())
    except ValueError as exc:  # the endpoint is missing or is not our gateway
        parser.error(str(exc))
    as_of = args.as_of or dt.datetime.now(dt.timezone.utc).date()  # the serving tables count days in UTC
    try:
        used = settings.load()
        with backend as tools:
            run = loop.run(args.question, as_of=as_of.isoformat(), session_id=f"ask-{uuid.uuid4().hex}",
                           client=LiveClient(args.profile, used.region), tools=tools, settings=used)
    except Exception as exc:  # noqa: BLE001 - a traceback would print the account ID unmasked
        print(f"failed: {reason(exc)}", file=sys.stderr)
        return 1
    print(json.dumps(mask_tree(run.as_dict()), indent=2) if args.json else text(run))
    if args.save:
        print(f"saved          {save(run, args.profile, args.tools, SAVED).name}", file=sys.stderr)
    return 0 if run.ending == REPORTED else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(errors="replace")  # a Windows console cannot print every character
    sys.exit(main())
