"""Store the proposal of one live triage, so that an approval can name exactly these bytes (docs/interfaces.md, section 9).

    python -m triage_ops.proposal_store --record FILE --dry-run                       check the record; no AWS
    python -m triage_ops.proposal_store --record FILE --profile NAME [--bucket NAME]

FILE is the record that `python -m triage_agent.ask --out FILE` wrote. The owner runs this, never the agent. The bucket
comes from --bucket or LAKE_BUCKET; its name holds the account ID, so no output repeats it.

A proposal that the output policy replaced is refused: it is not the model's, no action may start for it, so there is nothing
to approve.

It prints the proposal, its ID, its hash and what to enter in the workflow. Read the proposal in this output: these are
the bytes that the approval covers.

Can masking change what is approved? `ask` masks its record before it writes it, so the stored proposal can differ from
what the model sent. For the hash it does not matter: the hash is made here, over the masked bytes, and they are the only
version that is stored, read by the owner and read again before the start. No hash of the unmasked text exists.
For the action it does not matter either: masking cannot change `batch_id`, `action` or `diagnosis`, because no valid value
of them looks like private data (a test tries every one). What it can change is text: `summary`, the culprits and the
evidence IDs. Then the owner reads the marker instead of the value. A marker can be longer than what it replaced, and two
evidence IDs can become equal. If that breaks the schema, the proposal is refused here and not cut to fit.

`created_at` is the time of this command, not of the model's answer: the record holds no time.

Exit code: 0 stored (or the dry run found nothing wrong), 1 refused or not stored, 2 for a wrong command line.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import sys
from pathlib import Path

from triage_ops import actions
from triage_ops import proposal as contract

REGION = "eu-north-1"
BUCKET_ENV = "LAKE_BUCKET"
PREFIX = "ops/proposals/brief-15/"
# A proposal with the longest summary, every character escaped, and hundreds of evidence IDs stays far below this.
MAX_BYTES = 64 * 1024
PROPOSAL_ID = re.compile(r"([0-9]{8}T[0-9]{6}Z)-([0-9a-f]{16})")
FIELDS = {"schema_version", "proposal_id", "created_at", "proposal", "violations"}
_VIOLATION = re.compile(r"[a-z_]{1,64}(:[a-z_]{1,64})?")  # a code of the output policy, never a text
_ID_TIME, _TIME = "%Y%m%dT%H%M%SZ", "%Y-%m-%dT%H:%M:%SZ"


class Refused(Exception):
    """The record is not stored. str() is a code or a problem that repeats no value."""


# --- the document: pure functions, also used by start_action.py ------------------------------------------


def time_text(moment: dt.datetime) -> str:
    return moment.astimezone(dt.UTC).strftime(_TIME)


def created_at(proposal_id: str) -> str:
    """The time inside an ID. ValueError when the text is not an ID or the time does not exist."""
    match = PROPOSAL_ID.fullmatch(proposal_id)
    if not match:
        raise ValueError("not a proposal ID")
    return dt.datetime.strptime(match[1], _ID_TIME).strftime(_TIME)


def key(proposal_id: str) -> str:
    created_at(proposal_id)  # only an ID may become a part of a key
    return f"{PREFIX}{proposal_id}.json"


def document(final: dict, violations: list[str], now: dt.datetime) -> dict:
    return {
        "schema_version": 1,
        "proposal_id": f"{now.astimezone(dt.UTC).strftime(_ID_TIME)}-{final['batch_id']}",
        "created_at": time_text(now),
        "proposal": final,
        "violations": violations,
    }


def to_bytes(value: dict) -> bytes:
    """The bytes of the object. ASCII is UTF-8 too, and an invisible character shows as its escape to whoever opens it."""
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False) + "\n").encode("ascii")


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _no_repeat(pairs: list[tuple[str, object]]) -> dict:
    out = dict(pairs)
    if len(out) != len(pairs):
        raise ValueError("a key is there twice")  # readers disagree which one counts
    return out


def _no_constant(name: str) -> object:
    raise ValueError("not JSON")


def parse(data: bytes) -> object:
    """Strict JSON. ValueError for anything else, without a part of the content."""
    try:
        return json.loads(data.decode("utf-8"), object_pairs_hook=_no_repeat, parse_constant=_no_constant)
    except (ValueError, RecursionError):
        raise ValueError("not strict JSON") from None


def problems(value: object, proposal_id: str) -> list[str]:
    """What is wrong with a stored document that was asked for under this ID. Empty when it is valid."""
    if not isinstance(value, dict) or set(value) != FIELDS:
        return ["document: not the expected fields"]
    found = contract.problems(value["proposal"])
    if type(value["schema_version"]) is not int or value["schema_version"] != 1:
        found.append("document.schema_version: is not 1")
    if value["proposal_id"] != proposal_id:
        found.append("document.proposal_id: is another ID")
    if value["created_at"] != created_at(proposal_id):
        found.append("document.created_at: is not the time of the ID")
    if not isinstance(value["violations"], list) or not all(isinstance(v, str) and _VIOLATION.fullmatch(v) for v in value["violations"]):
        found.append("document.violations: is not a list of codes")
    if not found and value["proposal"]["batch_id"] != PROPOSAL_ID.fullmatch(proposal_id)[2]:
        found.append("document.proposal.batch_id: is not the batch of the ID")
    return found


# --- the command -----------------------------------------------------------------------------------------


def from_record(record: object, now: dt.datetime) -> dict:
    """The document for a trial record of section 6. Refused unless the record comes from a live triage and is clean."""
    # Imported here: start_action.py uses the functions above in a job with an AWS role, which needs no more packages for it.
    from triage_agent.gateway_client import mask_tree
    from triage_tools.leak import private_data

    if not isinstance(record, dict) or not {"task_id", "final", "violations"} <= set(record):
        raise Refused("not_a_trial_record")
    if record["task_id"] is not None:
        raise Refused("not_a_live_record")  # a trial of the evaluation: its batch is a recorded task
    found = contract.problems(record["final"])
    if found:
        raise Refused(f"invalid_proposal ({'; '.join(found)})")
    value = document(record["final"], record["violations"], now)
    found = problems(value, value["proposal_id"])
    if found:
        raise Refused(f"invalid_document ({'; '.join(found)})")
    if value["violations"]:
        raise Refused(actions.REPLACED)
    # The record is masked when it is written. A finding means that it was changed later or written by something else.
    found = private_data(value, "document")
    if found:
        raise Refused(f"private_data ({'; '.join(found)})")
    if mask_tree(value) != value:  # also knows session names, user folders and gateway hosts
        raise Refused("private_data")
    if len(to_bytes(value)) > MAX_BYTES:
        raise Refused("too_large")
    return value


def store(s3: object, bucket: str, value: dict) -> None:
    """One write that never replaces an object."""
    s3.put_object(Bucket=bucket, Key=key(value["proposal_id"]), Body=to_bytes(value), ContentType="application/json", IfNoneMatch="*")


def error_code(error: Exception) -> str:
    """The AWS code of an error, or its class. Never its text: that can hold the bucket or an ARN."""
    response = getattr(error, "response", None)
    code = response.get("Error", {}).get("Code") if isinstance(response, dict) else None
    return code if isinstance(code, str) and re.fullmatch(r"[A-Za-z0-9]{1,64}", code) else type(error).__name__


def _client(profile: str) -> object:
    import boto3

    return boto3.session.Session(profile_name=profile, region_name=REGION).client("s3")


def text(value: dict) -> str:
    lines = [json.dumps(value["proposal"], indent=2, sort_keys=True), ""]
    if (names := actions.startable(value["proposal"])):
        return "\n".join([*lines, "Enter in the workflow brief-15-data-action:", f"proposal_id  {value['proposal_id']}",
                          f"sha256       {sha256(to_bytes(value))}", f"action       {' or '.join(names)}"])
    return "\n".join([*lines, f"proposal_id  {value['proposal_id']}", f"sha256       {sha256(to_bytes(value))}",
                      f"No action can be started for the action {value['proposal']['action']} with the diagnosis {value['proposal']['diagnosis']}."])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--record", type=Path, required=True, metavar="FILE", help="the file that triage_agent.ask --out wrote")
    parser.add_argument("--profile", help="the AWS profile that writes; there is no default")
    parser.add_argument("--bucket", help=f"the bucket lake (default: ${BUCKET_ENV})")
    parser.add_argument("--dry-run", action="store_true", help="check the record and show the proposal; no AWS")
    args = parser.parse_args(argv)
    bucket = args.bucket or os.environ.get(BUCKET_ENV)
    if not args.dry_run and not (args.profile and bucket):
        parser.error(f"--profile and a bucket (--bucket or {BUCKET_ENV}) are required, or --dry-run")
    try:
        value = from_record(parse(args.record.read_bytes()), dt.datetime.now(dt.UTC))
    except Refused as refused:
        print(f"refused: {refused}", file=sys.stderr)
        return 1
    except (OSError, ValueError) as error:
        print(f"refused: record_not_read ({type(error).__name__})", file=sys.stderr)
        return 1
    if args.dry_run:
        # The ID and with it the hash hold the time, so those of a dry run would be of no use.
        print(json.dumps(value["proposal"], indent=2, sort_keys=True))
        print(f"dry run: the record can be stored, nothing was written. Startable: {', '.join(actions.startable(value['proposal'])) or 'nothing'}.")
        return 0
    try:
        store(_client(args.profile), bucket, value)
    except Exception as error:  # noqa: BLE001 - the text of an AWS error can hold the bucket name or an ARN
        code = error_code(error)
        exists = code in ("PreconditionFailed", "ConditionalRequestConflict", "412", "409")
        print(f"not stored: {'already_exists, nothing was replaced; run again for a new ID' if exists else code}", file=sys.stderr)
        return 1
    print(text(value))
    return 0


if __name__ == "__main__":
    sys.exit(main())
