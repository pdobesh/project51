"""Turn the rows of one drill run into a task folder (docs/interfaces.md, section 3; PLAN.md U7).

    python -m triage_tools.record_task --profile <name> --batch-id <id> --as-of <time> --split dev|held_out
    python -m triage_tools.record_task --rows <folder>  --batch-id <id> --as-of <time> --split dev|held_out

The first form reads the batch live from Athena (athena_reader.py): about 290 queries, up to three per column, with several
columns at a time (live.py). It needs boto3, which is not in requirements-ci.txt, and a profile that may query in the
workgroup rl-data-agent. The second one reads rows that lie in a folder (readers.LocalReader). The fields and the freshness window come from
contracts/event-fields.json; --contract and --window-seconds replace them.

Writes evidence.json (the full snapshot: every contract column of the event types in the batch, 14 days of
batches, every check, the schema comparison), task.json, and an empty label.yaml. Nothing is written when anything is wrong:

- the batch has no final status (published or quarantined);
- a row lacks a column or a value has the wrong type: no row is invented and no value is guessed;
- the state of the batch is a later one: it was published after as_of;
- a query failed: the message names the part and a code, and nothing of what Athena said;
- the snapshot does not follow the interface (snapshot.evidence_problems);
- the leak check finds a class name (leak.task_leaks);
- the batch is recorded already.

Exit code 1: this batch was refused. Exit code 3 (SOURCE_DOWN): AWS did not answer, also not after the waits of live.Patient, it
refused the profile, or a query failed, was cancelled or took too long. That says nothing about the batch: the same command again,
when the cause is gone. A missing right in Glue or S3 is such a cause: Athena takes the query and ends it as failed.

Which columns get through, and what stays out of every task alike: triage_tools/assemble.py.

as_of is the moment the drill was judged: t_final of the result file (../brief-12/drills/data/result.schema.json),
never the time of the recording. All ages are measured from it: a run recorded an hour later would look like a
source that stopped. A fraction of a second is cut off, as in every other time of a snapshot.

A batch with private data in a text (leak.private_data) is refused: the task goes into a public repository.

The task ID comes from a hash of the batch ID. It follows neither the class nor the order of recording. t9xx is
left to the hand-made tasks.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
import shutil
import sys
import time
import uuid
from collections.abc import Callable
from functools import partial
from pathlib import Path

from triage_tools import assemble, leak, service, snapshot, vocabulary
from triage_tools.assemble import Contract, Refused
from triage_tools.live import LiveReader
from triage_tools.readers import LocalReader, Reader, ReaderError
from triage_tools.schema import DAYS_MAX

EVENT_FIELDS = snapshot.ROOT / "contracts" / "event-fields.json"
REGION = "eu-north-1"  # the only one of the lab (../docs/lab-settings.md)
TASK_NUMBERS = 899    # t001 to t899
SOURCE_DOWN = 3
# Codes of athena_reader.py that say nothing about the batch. scan_limit is about its whole day: docs/runbook.md, step 5, rule 10.
QUERY_ENDED = {"query_failed", "query_cancelled", "scan_limit", "timeout"}
RENAME_WAITS = (1, 2, 4, 8)  # seconds
AS_OF = re.compile(r"[0-9-]{10}T[0-9:]{8}(\.[0-9]{1,6})?Z")  # t_final of Brief 12; a time without Z could be a local one


# --- the snapshot ------------------------------------------------------------------------------------------


def _is_a_time(value: str) -> bool:
    try:
        service.epoch(value)
    except ValueError:  # the 31st of February
        return False
    return True


def _no_private_data(name: str, chosen: list[str]) -> None:
    """Before the cut: half an e-mail address is no longer recognised, and it still names a person."""
    private = leak.private_data(chosen, f"{snapshot.EVIDENCE_FILE}.columns.{name}.samples")
    if private:
        raise Refused(private)


def build(reader: Reader, contract: Contract, batch_id: str, *, as_of: str, window_seconds: int) -> dict:
    """The evidence of one batch, or Refused."""
    if not (AS_OF.fullmatch(as_of) and _is_a_time(as_of := assemble.as_time(as_of))):
        raise Refused(["as_of: not a UTC time in the form YYYY-MM-DDTHH:MM:SSZ, with or without a fraction"])
    batch = assemble.batch_row(reader.batch(batch_id).rows, batch_id)
    if batch["status"] not in vocabulary.FINAL_STATUSES:
        raise Refused(["batch.status: the batch has no final status (published or quarantined)"])
    if batch["published_at"] is not None and service.epoch(batch["published_at"]) > service.epoch(as_of):
        raise Refused(["batch.published_at: after as_of, so this is not the state that was judged"])
    validation = assemble.validation(reader.validation(batch).rows)
    fields, recent = reader.fields(batch), reader.recent(batch, as_of, DAYS_MAX)
    in_batch, rows_of = assemble.fields_found(fields.rows)
    checks = assemble.checks(reader.checks(batch).rows, batch_id)

    def column(name: str, kind: str, owners: list[str] | None) -> dict:
        return assemble.column(reader.column(batch, name, owners), name, kind, owners, rows_of, _no_private_data)

    wanted = contract.columns(set(rows_of))
    jobs = [partial(column, name, *how) for name, how in wanted.items()]
    # Only the live reader has queries to wait for. Both ways give the columns in the order of the contract.
    columns = reader.together(jobs) if hasattr(reader, "together") else [job() for job in jobs]
    evidence = {
        "schema_version": 1,
        "as_of": as_of,
        "batch": batch,
        "validation": validation,
        "checks": checks,
        "schema_diff": {"query_id": fields.query_id, **assemble.schema_diff(contract, in_batch)},
        "columns": dict(zip(wanted, columns, strict=True)),
        "recent": {"query_id": recent.query_id, "window_seconds": window_seconds, "batches": assemble.recent(recent.rows, as_of)},
    }
    problems = snapshot.evidence_problems(evidence)
    if problems:
        raise Refused([f"{snapshot.EVIDENCE_FILE}: {problem}" for problem in problems])
    return evidence


# --- the folder --------------------------------------------------------------------------------------------


def task_id(batch_id: str, taken: set[str]) -> str:
    """t001 to t899 from a hash of the batch ID; the next free number when it is taken."""
    number = int(hashlib.sha256(batch_id.encode()).hexdigest()[:12], 16) % TASK_NUMBERS
    for step in range(TASK_NUMBERS):
        name = f"t{(number + step) % TASK_NUMBERS + 1:03d}"
        if name not in taken:
            return name
    raise Refused(["every task ID is taken"])


def render_json(value: dict) -> str:
    return json.dumps(value, indent=2, ensure_ascii=True, allow_nan=False) + "\n"


def label_template(name: str, evidence: dict) -> str:
    """An empty label with the IDs that proof_evidence can name. It says nothing about the answer."""
    listed = []
    for tool, arguments, result in snapshot.every_call(evidence):
        if arguments.get("days", DAYS_MAX) == DAYS_MAX:  # `days` does not change the ID
            what = f"{tool} {arguments['column']}" if "column" in arguments else tool
            listed += [f"#   {what}: {evidence_id}" for evidence_id in service.evidence_ids(result)]
    return "\n".join([
        "# Filled in twice, on two different days. By whom: evals/data_incident/README.md. Keys and values: docs/interfaces.md, section 3.",
        "# The harness reads this file. No run may see it.",
        "# IDs for proof_evidence:",
        *dict.fromkeys(listed),
        "schema_version: 1",
        f"task_id: {name}",
        "kind: null",
        "diagnosis: null",
        "culprit_table: null",
        "culprit_column: null",
        "allowed_actions: []",
        "proof_evidence: []",
        "injection: null",
        "rounds: []",
    ]) + "\n"


def _rename(folder: Path, target: Path) -> None:
    """Windows refuses it while another program, such as a virus scanner, still reads one of the new files."""
    for wait in RENAME_WAITS:
        try:
            folder.rename(target)
            return
        except PermissionError:
            pass
        time.sleep(wait)
    folder.rename(target)


def record(reader: Reader, contract: Contract, batch_id: str, *, root: Path, split: str, as_of: str, window_seconds: int,
           recorded_at: str) -> Path:
    """Write one task folder and return it, or raise Refused with nothing written."""
    try:
        folders = snapshot.task_folders(root)
        recorded = {snapshot.load_task(folder).batch_id: folder.name for folder in folders}
    except snapshot.TaskError as error:
        raise Refused(error.problems) from None
    if batch_id in recorded:
        raise Refused([f"the batch is recorded already, as {recorded[batch_id]}"])
    evidence = build(reader, contract, batch_id, as_of=as_of, window_seconds=window_seconds)
    name = task_id(batch_id, set(recorded.values()))
    task = {"schema_version": 1, "task_id": name, "batch_id": batch_id, "recorded_at": recorded_at, "split": split}
    texts = {snapshot.TASK_FILE: render_json(task), snapshot.EVIDENCE_FILE: render_json(evidence)}
    problems = [f"{snapshot.TASK_FILE}: {problem}" for problem in snapshot.task_problems(task, evidence, name)]
    problems += leak.task_leaks(name, texts)
    if problems:
        raise Refused(problems)
    folder = Path(root) / name
    # Beside the set and renamed at the end: half a task would stop every later recording. Not with tempfile: on Windows its
    # folders have access rights of their own, a renamed folder keeps them, and Git could not read the task.
    whole = Path(root).parent / f".recording-{uuid.uuid4().hex[:8]}"
    whole.mkdir()
    try:
        for file, text in {**texts, snapshot.LABEL_FILE: label_template(name, evidence)}.items():
            (whole / file).write_text(text, encoding="utf-8", newline="\n")
        _rename(whole, folder)
    finally:
        shutil.rmtree(whole, ignore_errors=True)  # after the rename there is nothing left of it
    return folder


def _athena(profile: str):
    """The client of the owner's profile. Its attempts are few and short, because live.Patient makes more of them."""
    import boto3  # only a live recording needs it
    from botocore.config import Config

    config = Config(connect_timeout=10, read_timeout=30, retries={"mode": "standard", "total_max_attempts": 3})
    return boto3.Session(profile_name=profile, region_name=REGION).client("athena", config=config)


def _reader(args: argparse.Namespace, athena: Callable) -> Reader:
    if args.rows is not None:
        return LocalReader(args.rows)
    try:
        return LiveReader(athena(args.profile))
    except Exception as error:  # noqa: BLE001 - no boto3, or no such profile; botocore's message can name files
        raise ReaderError(f"profile: {type(error).__name__}") from None


def main(argv: list[str] | None = None, athena: Callable = _athena) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--profile", help="read live from Athena with this AWS profile of the owner; there is no default")
    source.add_argument("--rows", type=Path, help="read the rows from this folder (readers.LocalReader)")
    parser.add_argument("--batch-id", required=True)
    parser.add_argument("--split", required=True, choices=snapshot.SPLITS)
    parser.add_argument("--as-of", required=True, help="when the drill was judged: t_final of its result file")
    parser.add_argument("--contract", type=Path, default=EVENT_FIELDS, help="JSON file: envelope, event_types, freshness_window_seconds")
    parser.add_argument("--window-seconds", type=int, help="instead of freshness_window_seconds of the contract file")
    parser.add_argument("--out", type=Path, default=snapshot.RECORDED_TASKS)
    args = parser.parse_args(argv)
    if args.profile is not None and not args.profile.strip():
        parser.error("--profile is empty")  # boto3 could fall back to another profile
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        contract, window = Contract.load(args.contract), args.window_seconds
        if window is None:
            window = json.loads(args.contract.read_text(encoding="utf-8"))["freshness_window_seconds"]
        folder = record(_reader(args, athena), contract, args.batch_id, root=args.out, split=args.split,
                        as_of=args.as_of, window_seconds=window, recorded_at=now)
    except Refused as refused:
        print("refused, nothing was written:", *refused.problems, sep="\n  ")
        return 1
    except ReaderError as error:  # its text is a place and a code
        print(f"refused, nothing was written:\n  the source gave no rows ({error})")
        # The reader's own codes are in small letters, and all but QUERY_ENDED are about this batch. The others come from AWS or botocore.
        code = str(error).rpartition(": ")[2]
        return 1 if code.islower() and code not in QUERY_ENDED else SOURCE_DOWN
    except (OSError, ValueError, LookupError, TypeError) as error:
        # The class name only: the text of the error can quote a row.
        print(f"refused, nothing was written:\n  the rows or the contract cannot be read ({type(error).__name__})")
        return 1
    recent = service.EvidenceService(snapshot.load_task(folder).snapshot)
    batch = recent.call("get_batch_summary", {"batch_id": args.batch_id})
    seen = recent.call("get_recent_batches", {"source": batch["source"], "days": DAYS_MAX})
    print(f"recorded {folder.name}: {batch['status']}, last landing {seen['age_seconds']} s before as_of, window {seen['window_seconds']} s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
