"""One live triage of one batch (docs/interfaces.md, section 8). The owner runs it.

    python -m triage_agent.ask --batch-id ID --dry-run                              what would be called; no AWS
    python -m triage_agent.ask --batch-id ID --profile NAME [--endpoint URL] [--out FILE]

The model is called on Amazon Bedrock and the evidence tools through the gateway rl-data-tools, both as the profile.
The endpoint comes from --endpoint or RL_DATA_GATEWAY_URL; no output holds it. It prints the final proposal, the
violations and the evidence IDs. --out writes the trial record of section 6 to a new file, with `task_id` null: a live
batch has no task and no label, so the record can never count in the evaluation. Its key `calls` holds the size and the
tokens of every request, for triage_agent/token_limit.py.

The agent only proposes. Nothing here, and nothing the profile rl-data-agent may do, writes to AWS or executes the
proposal. The switch /rl/data/agent/enabled is read by the function behind the gateway: when it is off, the first read
answers "agent disabled" and the model is not called.

Exit code: 0 when the model's proposal passed the output policy, 1 when the policy replaced it by the escalation or the
run failed, 2 for a wrong command line. Packages: requirements-agent.in.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from triage_agent import data_triage, gateway_client
from triage_agent.bedrock import LiveClient
from triage_agent.gateway_client import ENDPOINT_ENV, GATEWAY, GatewayService, check_endpoint, mask_tree, reason
from triage_agent.token_limit import Measured
from triage_tools import schema
from triage_tools.service import BATCH_ID


def trial_record(run: dict) -> dict:
    """The record of section 6, masked."""
    return mask_tree({"task_id": None, "config": "B", "trial": 1, **run})


def text(record: dict) -> str:
    """What a person reads. JSON in ASCII: a character of the model's summary cannot move the cursor or start a line."""
    lines = ["proposal (nothing is executed; a person decides)", json.dumps(record["final"], indent=2), "",
             f"violations  {', '.join(record['violations']) or 'none'}", "evidence read by the model"]
    for call in record["tool_calls"]:
        lines.append(f"  {call['tool']}: {call['error'] or ', '.join(call['evidence_ids'])}")
    if not record["tool_calls"]:
        lines.append("  none")
    usage = record["usage"]
    lines.append(f"cost        {record['cost_usd']} USD, {record['model_calls']} model calls, "
                 f"{usage['input_tokens']} tokens in, {usage['output_tokens']} out")
    return "\n".join(lines)


def plan(batch_id: str, endpoint: str | None, out: Path | None) -> str:
    """What a run would call, and the most it can cost: it stops one model call after the token limit."""
    limits, model = data_triage.limits(), data_triage.model()
    most = data_triage.cost_usd(2 * limits["max_tokens"], limits["max_model_calls"] * model["inference"]["maxTokens"])
    names = ", ".join(f"{schema.TARGET}___{tool['name']}" for tool in schema.TOOLS)
    return "\n".join([
        "dry run: nothing is called",
        f"gateway  {GATEWAY} in {gateway_client.REGION}, endpoint {'given' if endpoint else f'missing: pass --endpoint or set {ENDPOINT_ENV}'}",
        f"tools    {names}",
        f"code     reads {schema.TARGET}___get_batch_summary before the first model call and {schema.TARGET}___get_check_results after the last",
        f"model    {model['model_id']} in {model['region']}, at most {limits['max_model_calls']} calls, "
        f"{limits['max_tool_calls']} tool calls and {most} USD",
        f"message  {data_triage.prompt()['task'].format(batch_id=batch_id)}",
        f"writes   nothing in AWS; {f'the trial record to {out.name}' if out else 'no file'}",
    ])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--batch-id", required=True, help="the batch of the incident, 16 lowercase hexadecimal characters")
    how = parser.add_mutually_exclusive_group(required=True)
    how.add_argument("--dry-run", action="store_true", help="say what would be called; no AWS")
    how.add_argument("--profile", help="the AWS profile that signs; there is no default")
    parser.add_argument("--endpoint", help=f"the URL of the gateway {GATEWAY} (default: ${ENDPOINT_ENV})")
    parser.add_argument("--out", type=Path, metavar="FILE", help="write the trial record to this new file")
    args = parser.parse_args(argv)
    endpoint = args.endpoint or os.environ.get(ENDPOINT_ENV)
    if not BATCH_ID.fullmatch(args.batch_id):
        parser.error("--batch-id must be 16 lowercase hexadecimal characters")
    if args.out and (args.out.exists() or not args.out.parent.is_dir()):  # known before the run is paid for
        parser.error("--out must name a new file in a folder that exists")
    try:
        if endpoint or not args.dry_run:
            check_endpoint(endpoint)
    except ValueError as error:
        parser.error(str(error))
    if args.dry_run:
        print(plan(args.batch_id, endpoint, args.out))
        return 0
    try:
        with GatewayService(endpoint, args.profile) as service:
            client = Measured(LiveClient(args.profile, data_triage.model()["region"]))
            record = trial_record({**data_triage.run_agent(client, args.batch_id, service), "calls": client.calls})
        print(text(record))
        if args.out:
            written = json.dumps(record, indent=2, sort_keys=True) + "\n"  # ASCII: half a character of the model cannot stop it
            with args.out.open("x", encoding="utf-8", newline="\n") as file:
                file.write(written)
    except Exception as error:  # noqa: BLE001 - a traceback would print the account ID and the endpoint
        print(f"failed: {reason(error)}", file=sys.stderr)
        return 1
    return 1 if record["violations"] else 0


if __name__ == "__main__":
    sys.exit(main())
