"""Save who called the gateway: its policy decisions since a time, from the log, masked (Brief 14, acceptance check
"every tool call went through the gateway with the role rl-data-agent"). Run by the owner after the demo.

    python -m tools.gateway_log --since 2027-01-05T18:00:00Z --calls 3 [--profile default] [--save]

--calls is the number of tool calls the saved transcript shows: with fewer decisions in the log, which can be late,
the tool waits, and then exits with 1.
"""

from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import sys
from pathlib import Path

from agent.gateway_client import REGION
from agent.masking import mask, mask_tree
from tools.policy_matrix import read_events

SAVED = Path(__file__).resolve().parents[1] / "results" / "data-agent" / "demo"


def moment(text: str) -> float:
    value = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    if value.tzinfo is None:
        raise ValueError("--since needs a time zone, for example 2027-01-05T18:00:00Z")
    return value.timestamp()


def role(principal: str | None) -> str:
    """The role name of an assumed-role ARN, which the live log writes without a session name; anything else masked."""
    parts = (principal or "").split("/")
    return parts[1] if len(parts) > 1 and parts[0].endswith(":assumed-role") else mask(principal or "unknown")


def summary(events: list[dict]) -> dict:
    counts = collections.Counter(f"{role(event['principal'])} {event['decision']}" for event in events)
    return {"events": len(events), "by_role_and_decision": dict(sorted(counts.items()))}


def main(argv: list[str] | None = None, logs=None, folder: Path = SAVED) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--since", required=True, help="UTC time before the first call, with Z")
    parser.add_argument("--profile", default="default", help="AWS profile that may query the gateway's log group")
    parser.add_argument("--calls", type=int, required=True, help="the tool calls the transcripts since then show")
    parser.add_argument("--save", action="store_true")
    args = parser.parse_args(argv)
    try:
        since = moment(args.since)
        if logs is None:
            import boto3

            logs = boto3.Session(profile_name=args.profile, region_name=REGION).client("logs")
        events = read_events(logs, since, args.calls)
    except Exception as exc:  # noqa: BLE001 - an AWS error names the account
        print(f"FAILED: {mask(f'{type(exc).__name__}: {exc}')}", file=sys.stderr)
        return 1
    complete = len(events) >= max(args.calls, 1)
    if not complete:
        print(f"INCOMPLETE: {len(events)} decisions for {args.calls} calls; run it again in a few minutes", file=sys.stderr)
    document = mask_tree({"since": args.since, "calls": args.calls, "complete": complete, **summary(events), "decisions": events})
    print(json.dumps({"since": args.since, **summary(events)}, indent=2))
    if args.save:
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"gateway-{dt.datetime.now(dt.timezone.utc):%Y%m%dT%H%M%SZ}.json"
        path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8", newline="\n")
        print(f"saved {path.name}")
    return 0 if complete else 1


if __name__ == "__main__":
    sys.exit(main())
