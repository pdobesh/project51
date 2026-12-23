"""How long it took from a proposal to the approved action, run by run (BRIEF.md, SHOULD).

    python -m triage_ops.action_report ROWS.json

ROWS.json is a JSON list with one object per row of rl_ops.ops_actions, the column names as keys. The owner exports it. The
times are texts as Athena writes them or in ISO 8601; a time without a zone is UTC.

Two times per run, both from `proposed_at`: to `requested_at`, when the job started the action after the approval, and to
the row `succeeded`, `refused` or `failed`. There is no average: six runs of one person carry none, and it would hide the one
run that waited overnight. A run without a clear start and end is listed with the reason and counts in no time.

Exit code: 0, or 1 when the file cannot be used.
"""

from __future__ import annotations

import argparse
import datetime as dt
import sys
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from triage_ops import actions, proposal_store

ENDS = ("succeeded", "refused", "failed")
STATUSES = ("started", *ENDS)
TEXTS = ("proposal_id", "action", "status", "execution_name")
TIMES = ("proposed_at", "requested_at", "recorded_at")
PLANNED = 6  # end-to-end runs in the brief
NOTE = ("One person started, approved and checked every run, in their own lab. The times show that the mechanism works. "
        "They say nothing about a team, an on-call duty or a separation of duties.")


class RowsError(Exception):
    """The file cannot be used. The text names the row and the column, never the value."""


@dataclass(frozen=True)
class Run:
    name: str
    status: str | None  # None: incomplete
    to_start: float | None = None
    to_end: float | None = None
    reason: str = ""


def _time(value: str) -> dt.datetime:
    moment = dt.datetime.fromisoformat(value.removesuffix(" UTC"))
    return moment.replace(tzinfo=dt.UTC) if moment.tzinfo is None else moment


def checked(rows: object) -> list[dict]:
    if not isinstance(rows, list):
        raise RowsError("the file is not a list of rows")
    out = []
    for n, row in enumerate(rows, 1):
        for column in TEXTS + TIMES:
            if not isinstance(row, dict) or not isinstance(row.get(column), str):
                raise RowsError(f"row {n}: {column} is missing or not a text")
        if row["status"] not in STATUSES or row["action"] not in actions.ACTIONS or not proposal_store.PROPOSAL_ID.fullmatch(row["proposal_id"]):
            raise RowsError(f"row {n}: status, action or proposal_id has an unknown form")
        if row["execution_name"] != actions.execution_name(row["proposal_id"], row["action"]):
            raise RowsError(f"row {n}: execution_name does not belong to the proposal and the action")
        try:
            out.append({**row, **{column: _time(row[column]) for column in TIMES}})
        except ValueError:
            raise RowsError(f"row {n}: a time cannot be read") from None
    return out


def _run(name: str, rows: list[dict]) -> Run:
    ends = {row["status"] for row in rows} & set(ENDS)
    if not any(row["status"] == "started" for row in rows):
        return Run(name, None, reason="no row started")
    if not ends:
        return Run(name, None, reason="no row with an end")
    if len(ends) > 1:
        return Run(name, None, reason=f"more than one end: {', '.join(sorted(ends))}")
    if len({(row["proposed_at"], row["requested_at"]) for row in rows}) > 1:
        return Run(name, None, reason="its rows disagree about proposed_at or requested_at")
    (status,) = ends
    proposed, requested = rows[0]["proposed_at"], rows[0]["requested_at"]
    ended = min(row["recorded_at"] for row in rows if row["status"] == status)  # a retried write can leave the row twice
    if not proposed <= requested <= ended:
        return Run(name, None, reason="its times are not in order")
    return Run(name, status, (requested - proposed).total_seconds(), (ended - proposed).total_seconds())


def runs(rows: object) -> list[Run]:
    by_name = defaultdict(list)
    for row in checked(rows):
        by_name[row["execution_name"]].append(row)
    return [_run(name, by_name[name]) for name in sorted(by_name)]


def render(found: list[Run]) -> str:
    complete = [run for run in found if run.status]
    incomplete = [run for run in found if not run.status]
    counts = ", ".join(f"{sum(run.status == status for run in found)} {status}" for status in ENDS)
    lines = [f"Runs: {len(found)} (the brief asks for {PLANNED}): {counts}, {len(incomplete)} incomplete.", ""]
    if complete:
        lines += ["| Run | End | Proposal to approved start, s | Proposal to end, s |", "|---|---|---|---|"]
        lines += [f"| `{run.name}` | {run.status} | {run.to_start:.0f} | {run.to_end:.0f} |" for run in complete]
        lines.append("")
    if incomplete:
        lines += ["Incomplete, in no time above:", *(f"- `{run.name}`: {run.reason}" for run in incomplete), ""]
    lines += ["The time starts when the proposal was stored, not when the model answered, and compares the clocks of several computers.",
              "No average is given.", "", NOTE]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("rows", type=Path, metavar="ROWS.json", help="the rows of rl_ops.ops_actions as a JSON list of objects")
    args = parser.parse_args(argv)
    try:
        print(render(runs(proposal_store.parse(args.rows.read_bytes()))))
    except RowsError as error:
        print(f"cannot be used: {error}", file=sys.stderr)
        return 1
    except (OSError, ValueError) as error:
        print(f"cannot be used: the file is not read ({type(error).__name__})", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
