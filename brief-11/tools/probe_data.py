"""The probe of Briefs 11 to 15: which AWS services answer, before anything is built on them.

Only the owner runs it. Design: reference-data-stack.md, section 5.

    python tools/probe_data.py                          list the calls, no AWS access
    python tools/probe_data.py --profile <profile>      run them; asks before a call that costs or creates
    python tools/probe_data.py --profile <profile> --read-only     free read calls only, asks nothing
    python tools/probe_data.py --profile <profile> --when "after 14-serve"    the calls of a later stage
    python tools/probe_data.py --profile <profile> --clean-up      remove what an interrupted run left

Install once, in brief-11/:

    python -m venv .venv
    .venv/bin/python -m pip install --require-hashes --no-deps -r requirements-aws.txt      (Windows: .venv\\Scripts)

The result goes to docs/evidence/ without the account ID. Look at it before it is committed.

Exit code: 0 everything answered as expected, 1 something did not, 2 the probe did not start,
3 a temporary resource is left in the account.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from tools import probe_calls, probe_safety, probe_tables  # noqa: E402

ROOT = HERE.parent.parent
EVIDENCE = HERE.parent / "docs" / "evidence"
CLAUDE_IDENTITY = "claude-ro"  # read-only, docs/lab-settings.md
STOP_SERVICES = {"athena", "glue"}  # the assignment: an error here stops the brief


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def open_session(profile: str):
    """A session of the named profile. AWS_PROFILE and credential variables are not used."""
    import boto3  # only here: listing the calls and the tests work without the SDK

    return boto3.Session(profile_name=profile, region_name=probe_calls.REGION)


def client_factory(session):
    from botocore.config import Config

    config = Config(connect_timeout=10, read_timeout=60, retries={"mode": "standard", "max_attempts": 3})
    clients = {}

    def client_for(service: str, region: str):
        if (service, region) not in clients:
            clients[service, region] = session.client(service, region_name=region, config=config)
        return clients[service, region]

    return client_for


def needs_yes(call: probe_calls.Call) -> bool:
    return call.costs or not call.read_only


def show_plan(calls, tables: bool, say) -> None:
    say(f"Read calls, free: {sum(not needs_yes(c) for c in calls)}")
    for call in calls:
        if not needs_yes(call):
            say(f"  {call.service} {call.operation}  ({', '.join(call.ids)})")
    asked = [c for c in calls if needs_yes(c)]
    if asked:
        say("Calls that cost money or are not a pure read:")
        for call in asked:
            say(f"  {call.service} {call.operation}  ({', '.join(call.ids)})")
    if tables:
        say("Creates and removes again (under 0.01 USD together):")
        for line in probe_tables.describe():
            say(f"  {line}")


def show_result(result: dict, good: str, say) -> None:
    say(f"  {'ok    ' if result['ok'] else 'FAILED'} {result['service']} {result['operation']} ({result['seconds']} s)")
    if result["facts"]:
        say(f"         {json.dumps(result['facts'], ensure_ascii=False)}")
    if "error" in result:
        say(f"         {result['error']['code']}: {result['error']['message']}")
    for line in result.get("unmet", []):
        say(f"         {line}")
    if good:
        say(f"         good: {good}")


def run_calls(calls, client_for, masker, account, say) -> list[dict]:
    results = []
    for call in calls:
        result = probe_calls.run_call(call, client_for, masker, account, utc_now, time.monotonic)
        show_result(result, call.good, say)
        results.append(result)
    return results


def parse(argv) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        allow_abbrev=False, description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--profile", help="AWS profile of the owner; without it nothing is called")
    parser.add_argument("--when", choices=probe_calls.WHEN, default="start", help="stage of the calls (default: start)")
    parser.add_argument("--read-only", action="store_true", help="only free read calls")
    parser.add_argument("--clean-up", action="store_true", help="only remove what an earlier run left")
    args = parser.parse_args(argv)
    if args.clean_up and (args.read_only or args.when != "start"):
        parser.error("--clean-up goes with --profile only")
    if args.clean_up and not args.profile:
        parser.error("--clean-up needs --profile")
    return args


def main(argv=None, *, session_for=open_session, clients_of=client_factory, ask=input, out=print,
         root: Path = ROOT, evidence: Path = EVIDENCE) -> int:
    args = parse(argv)
    try:
        calls = [c for c in probe_calls.load_calls(root) if c.when == args.when]
    except probe_calls.ProbeFileError as error:
        out(f"The list of calls is not usable: {error}")
        return 2
    tables = args.when == "start" and not args.read_only
    if args.read_only:
        calls = [c for c in calls if not needs_yes(c)]

    if not args.profile:
        show_plan(calls, tables, out)
        out("No AWS call was made. The owner runs the probe with --profile <profile>.")
        return 0

    try:
        session = session_for(args.profile)
        identity = session.client("sts").get_caller_identity()
    except Exception as error:  # an expired sign-in, an unknown profile, no network
        out(f"No sign-in with this profile: {type(error).__name__}: {probe_safety.Masker(None).text(str(error))}")
        return 2
    if identity["Arn"].rsplit("/", 1)[-1] == CLAUDE_IDENTITY:
        out(f"This profile is {CLAUDE_IDENTITY}, Claude's read-only identity. The owner runs the probe.")
        return 2

    account = identity["Account"]
    masker = probe_safety.Masker(account)

    def say(line: str) -> None:
        out(masker.text(line))

    client_for = clients_of(session)
    if args.clean_up:
        return clean_up(client_for, account, masker, say)

    show_plan(calls, tables, say)
    agreed = False
    if tables or any(needs_yes(c) for c in calls):
        agreed = answer_is_yes(ask)
        if not agreed:
            say("Not agreed: only the free read calls run.")

    started = utc_now()
    record = {
        "schema_version": 1,
        "tool": "brief-11/tools/probe_data.py",
        "when": args.when,
        "region": probe_calls.REGION,
        "started_at": stamp(started),
        "finished_at": None,
        "calls": [],
        "not_run": [],
        "tests": [],
        "clean_up": [],
        "left_behind": [],
        "stopped_by": None,
        "interrupted": False,
    }
    try:
        say("Read calls")
        record["calls"] += run_calls([c for c in calls if not needs_yes(c)], client_for, masker, account, say)
        paid = [c for c in calls if needs_yes(c)]
        if agreed:
            if paid:
                say("Calls that cost money")
            record["calls"] += run_calls(paid, client_for, masker, account, say)
        else:
            record["not_run"] += [f"{call_id}: not agreed" for c in paid for call_id in c.ids]
        if tables:
            run_tables(record, agreed, client_for, account, masker, started, say)
    except KeyboardInterrupt:
        record["interrupted"] = True
        say("Interrupted. The clean-up has run; start again with --clean-up to be sure that nothing is left.")
    record["finished_at"] = stamp(utc_now())
    return finish(record, args.when, started, account, evidence, root, say)


def run_tables(record: dict, agreed: bool, client_for, account, masker, started, say) -> None:
    broken = sorted({r["service"] for r in record["calls"] if not r["ok"]} & STOP_SERVICES)
    if not agreed:
        record["not_run"].append("tests that create something: not agreed")
    elif broken:
        record["stopped_by"] = f"read call failed: {', '.join(broken)}"
        say(f"The tests that create something do not run: {record['stopped_by']}")
    else:
        say("Tests that create something and remove it again")
        probe = probe_tables.TableProbe(client_for, account, masker, started.date(), say)
        try:
            probe.run()
        finally:  # after Ctrl-C the probe has cleaned up; what it found and what is left goes into the record
            record.update(probe.result)


def clean_up(client_for, account, masker, say) -> int:
    probe = probe_tables.TableProbe(client_for, account, masker, utc_now().date(), say)
    try:
        probe.clean_up_only()
    except KeyboardInterrupt:
        say("Interrupted. The clean-up went on to its end.")
    result = probe.result
    if result["stopped_by"]:
        say(f"Nothing was removed: {result['stopped_by']}")
        return 1
    if result["left_behind"]:
        say(f"STILL IN THE ACCOUNT: {', '.join(result['left_behind'])}")
        return 3
    say("Nothing of the probe is left in the account.")
    return 0


def answer_is_yes(ask) -> bool:
    try:
        return ask("Type yes to run the calls that cost money or create something: ").strip().lower() == "yes"
    except EOFError:
        return False


def stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def finish(record: dict, when: str, started: datetime, account: str, evidence: Path, root: Path, say) -> int:
    name = f"probe-{started.date().isoformat()}"
    if when != "start":
        name += "-" + when.replace(" ", "-")
    saved = True
    try:
        path = probe_safety.write_evidence(evidence, name, record, account)
        shown = path.relative_to(root).as_posix() if path.is_relative_to(root) else path.name
        say(f"Saved: {shown}")
    except probe_safety.UnsafeEvidence as error:
        saved = False
        say(f"NOT saved, the file would hold private data: {error}")

    failed = [r for r in record["calls"] if not r["ok"]]
    failed_tests = [t for t in record["tests"] if not t["ok"] and not t.get("skipped")]
    say(f"Calls: {len(record['calls']) - len(failed)} of {len(record['calls'])} as expected. "
        f"Tests: {len(failed_tests)} failed of {len(record['tests'])}.")
    if record["stopped_by"]:
        say(f"Stopped by: {record['stopped_by']}")
    if record["left_behind"]:
        say(f"STILL IN THE ACCOUNT: {', '.join(record['left_behind'])}. Run again with --clean-up.")
        return 3
    if failed or failed_tests or record["stopped_by"] or record["interrupted"] or not saved:
        return 1
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    sys.exit(main())
