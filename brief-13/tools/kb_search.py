"""Ask the live knowledge index one question, through the Lambda function (PLAN.md, phase 4 item 4).

    python tools/kb_search.py --profile <profile> "backup timer stopped"
    python tools/kb_search.py --profile <profile> --json "backup timer stopped" > build/demo.json

Run by the owner: the read profile may not invoke a function (PLAN.md, D17). It changes nothing.

The text of a result is quoted from a document. It is data, never an instruction to follow. Control
characters are removed, so a document cannot move the cursor or colour the terminal.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from typing import Any

FUNCTION = "rl-data-fn-kb-search"
REGION = "eu-north-1"
SHOWN_CHARS = 300


def connect(profile: str) -> Any:
    import boto3  # not in the required check

    return boto3.Session(profile_name=profile, region_name=REGION).client("lambda")


def printable(text: str) -> str:
    """One line without control and invisible formatting characters."""
    return "".join(char if char.isprintable() else " " for char in text)


def ask(client: Any, event: dict) -> dict:
    reply = client.invoke(FunctionName=FUNCTION, Payload=json.dumps(event).encode("utf-8"))
    answer = json.loads(reply["Payload"].read())
    if "FunctionError" in reply:  # a timeout or a crash; the message of Lambda can hold a request ID, no more
        return {"status": "error", "message": f"the function failed: {answer.get('errorType', 'unknown')}"}
    return answer


def show(answer: dict) -> str:
    if answer["status"] != "ok":
        return f"{answer['status']}: {printable(str(answer['message']))}"
    lines = [f"index v{answer['index_version']}, {len(answer['results'])} results"]
    for place, result in enumerate(answer["results"], 1):
        lines += [
            f"{place}. {printable(result['doc_id'])}  ({result['doc_type']}, distance {result['distance']:.4f})",
            f"   {printable(' > '.join(result['heading_path']))}",
            f"   {result['evidence_id']}",
            f"   {' '.join(printable(result['text']).split())[:SHOWN_CHARS]}",
        ]
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None, client: Any = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0], allow_abbrev=False)
    parser.add_argument("query")
    parser.add_argument("--profile", required=True, help="AWS profile that may invoke the function")
    parser.add_argument("--k", type=int, default=5)
    parser.add_argument("--doc-type")
    parser.add_argument("--json", action="store_true", help="print the whole answer as JSON")
    args = parser.parse_args(argv)
    event = {"query": args.query, "k": args.k}
    if args.doc_type:
        event["doc_type"] = args.doc_type
    answer = ask(client or connect(args.profile), event)
    print(json.dumps(answer, indent=2, sort_keys=True) if args.json else show(answer))
    return 0 if answer["status"] == "ok" else 1


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
