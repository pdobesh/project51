"""The checks between an approval and the start of one fixed action (docs/interfaces.md, section 9).

    python -m triage_ops.start_action --proposal-id ID --sha256 HEX --action ACTION

The job of data-action.yml runs it after the owner approved the run. Environment: LAKE_BUCKET, STATE_MACHINE_ARN,
GITHUB_RUN_ID, GITHUB_ACTOR. The order is fixed and every step can only stop the run:

    1 form of the arguments and the environment    invalid_arguments, unknown_action, invalid_environment
    2 read the object, once                        proposal_not_read, proposal_too_large
    3 SHA-256 of its bytes                         hash_mismatch
    4 form of the document and the proposal        invalid_proposal
    5 no violations, then the table of actions.py  proposal_replaced_by_policy, action_not_allowed_for_proposal
    6 the switch /rl/data/agent/enabled            switch_off (also when it cannot be read)
    7 StartExecution                               already_started, start_not_confirmed

The bytes that are hashed are the bytes that are parsed: a second read could return another object.

The log of the job is public. So the output is one line: "started <execution name>", or "refused: <code>" with exit code 1.
No text of an exception, no ARN, no bucket, no account ID, and nothing the model wrote.

`start_not_confirmed` means that Step Functions did not answer with a start. After a lost connection the action may run all
the same: look at the execution before you try again. A new try is safe, because the name of the execution is the same.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
from collections.abc import Callable, Mapping

from gateway.functions.evidence.switch import Switch
from triage_ops import actions, proposal_store

REGION = proposal_store.REGION
SHA256 = re.compile(r"[0-9a-f]{64}")
ENVIRONMENT = {
    "LAKE_BUCKET": re.compile(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]"),
    "STATE_MACHINE_ARN": re.compile(rf"arn:aws:states:{REGION}:[0-9]{{12}}:stateMachine:rl-data-action"),  # this one and no other
    "GITHUB_RUN_ID": re.compile(r"[0-9]{1,20}"),
    "GITHUB_ACTOR": re.compile(r"[A-Za-z0-9_-]{1,100}(\[bot\])?"),
}


class Refusal(Exception):
    """The run stops. str() is one of the codes above."""


def _check_arguments(proposal_id: str, sha256: str, action: str, env: Mapping[str, str]) -> None:
    try:
        proposal_store.created_at(proposal_id)
    except ValueError:
        raise Refusal("invalid_arguments") from None
    if not SHA256.fullmatch(sha256):
        raise Refusal("invalid_arguments")
    if action not in actions.ACTIONS:
        raise Refusal(actions.UNKNOWN_ACTION)
    if not all(form.fullmatch(env.get(name, "")) for name, form in ENVIRONMENT.items()):
        raise Refusal("invalid_environment")


def _read(client: Callable[[str], object], bucket: str, proposal_id: str) -> bytes:
    try:
        body = client("s3").get_object(Bucket=bucket, Key=proposal_store.key(proposal_id))["Body"]
        data = body.read(proposal_store.MAX_BYTES + 1)  # not ContentLength: this limit holds whatever the answer says
    except Exception:  # noqa: BLE001 - without s3:ListBucket a missing object is AccessDenied too, so there is one code
        raise Refusal("proposal_not_read") from None
    if len(data) > proposal_store.MAX_BYTES:
        raise Refusal("proposal_too_large")
    return data


def _document(data: bytes, proposal_id: str) -> dict:
    try:
        value = proposal_store.parse(data)
    except ValueError:
        raise Refusal("invalid_proposal") from None
    if proposal_store.problems(value, proposal_id):
        raise Refusal("invalid_proposal")
    return value


def start(proposal_id: str, sha256: str, action: str, *, env: Mapping[str, str], client: Callable[[str], object], now: Callable[[], dt.datetime]) -> str:
    """The name of the new execution, or a Refusal. `client(name)` returns a boto3 client."""
    _check_arguments(proposal_id, sha256, action, env)
    data = _read(client, env["LAKE_BUCKET"], proposal_id)
    if proposal_store.sha256(data) != sha256:
        raise Refusal("hash_mismatch")
    document = _document(data, proposal_id)
    code = actions.refusal(action, document["proposal"], document["violations"])
    if code:
        raise Refusal(code)
    if not Switch(lambda: client("ssm")).enabled():
        raise Refusal("switch_off")
    name = actions.execution_name(proposal_id, action)
    payload = {
        "proposal_id": proposal_id,
        "proposal_sha256": sha256,
        "batch_id": document["proposal"]["batch_id"],
        "action": action,
        "proposed_at": document["created_at"],
        "requested_at": proposal_store.time_text(now()),
        "approved_run": env["GITHUB_RUN_ID"],
        "requested_by": env["GITHUB_ACTOR"],
    }
    try:
        # For a running execution with the same name AND the same input Step Functions answers like for a new one. The input
        # holds the time of the request, so only a retry inside this call can get that answer, never a second run.
        client("stepfunctions").start_execution(stateMachineArn=env["STATE_MACHINE_ARN"], name=name, input=json.dumps(payload, sort_keys=True))
    except Exception as error:  # noqa: BLE001 - its text holds the ARN
        raise Refusal("already_started" if proposal_store.error_code(error) == "ExecutionAlreadyExists" else "start_not_confirmed") from None
    return name


def _client(name: str) -> object:
    import boto3

    return boto3.client(name, region_name=REGION)


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # the message of argparse repeats what was typed
        raise Refusal("invalid_arguments")


def main(argv: list[str] | None = None) -> int:
    parser = _Parser(description=__doc__.splitlines()[0], allow_abbrev=False)
    parser.add_argument("--proposal-id", required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--action", required=True, help=" or ".join(actions.ACTIONS))
    try:
        args = parser.parse_args(argv)
        name = start(args.proposal_id, args.sha256, args.action, env=os.environ, client=_client, now=lambda: dt.datetime.now(dt.UTC))
    except Refusal as refusal:
        print(f"refused: {refusal}", file=sys.stderr)
        return 1
    except Exception:  # noqa: BLE001 - a traceback in a public log
        print("refused: internal_error", file=sys.stderr)
        return 1
    print(f"started {name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
