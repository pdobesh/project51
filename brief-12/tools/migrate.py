#!/usr/bin/env python3
"""Run the ops-table migrations on Athena, in order, idempotently.

    python tools/migrate.py --lake-bucket <name> --workgroup rl-data-etl --output s3://<results>/migrate/
    python tools/migrate.py ... --dry-run          # print the statements, call nothing

Each file in ops/migrations/ holds statements separated by a line "-- ;". Placeholders are
Terraform's ``${name}``; only the documented ones are accepted. Every statement runs in the given
workgroup and is waited for; a FAILED or CANCELLED state stops the run with the Athena reason.
DDL is free in Athena. boto3 is imported only when a client is needed, so the tests and the CI job
run without it.
"""

from __future__ import annotations

import argparse
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MIGRATIONS = ROOT / "ops" / "migrations"
SEPARATOR = "-- ;"
PLACEHOLDER = re.compile(r"\$\{(\w+)\}")
ALLOWED = {"lake_bucket", "ops_prefix"}
_BUCKET = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")
_PREFIX = re.compile(r"^(?:[a-z0-9_-]+/)*$")


def mask(text: str) -> str:
    """The log of a workflow in this repository is public: no ARN and no account ID in it."""
    return re.sub(r"(?<![0-9])[0-9]{12}(?![0-9])", "<account>", re.sub(r"arn:aws[^\s\"',)]*", "<arn>", text))


class MigrateError(RuntimeError):
    pass


def statements(text: str, variables: dict[str, str]) -> list[str]:
    for key, pattern in (("lake_bucket", _BUCKET), ("ops_prefix", _PREFIX)):
        if not pattern.match(variables.get(key, "")):
            raise MigrateError(f"{key}={variables.get(key)!r} is not valid")

    def repl(m: re.Match) -> str:
        name = m.group(1)
        if name not in ALLOWED:
            raise MigrateError(f"unknown placeholder ${{{name}}}")
        return variables[name]

    body = PLACEHOLDER.sub(repl, text)
    out = []
    for chunk in body.split(f"\n{SEPARATOR}\n"):
        lines = [ln for ln in chunk.splitlines() if not ln.strip().startswith("--")]
        sql = "\n".join(lines).strip()
        if sql:
            out.append(sql)
    return out


_SEQUENCE = re.compile(r"^(\d{4})_[a-z0-9_]+\.sql$")


def migration_files(dirs: list[Path] | None = None) -> list[Path]:
    """Every migration of every folder, in filename order (the four-digit prefix is repository-wide:
    rl_ops has one owner, this runner, however many briefs add files). A name without the prefix
    or a prefix used twice stops the run."""
    files = []
    for d in dirs or [MIGRATIONS]:
        files += [p for p in Path(d).glob("*.sql")]
    seen: dict[str, Path] = {}
    for p in files:
        m = _SEQUENCE.match(p.name)
        if not m:
            raise MigrateError(f"{p}: migration names are NNNN_<snake_case>.sql")
        if m.group(1) in seen:
            raise MigrateError(f"sequence {m.group(1)} used twice: {seen[m.group(1)]} and {p}")
        seen[m.group(1)] = p
    return sorted(files, key=lambda p: p.name)


def run_statement(athena, sql: str, workgroup: str, output: str, poll_seconds: float = 2.0, timeout_seconds: float = 600) -> str:
    """Start one query, wait for it, return the query execution ID. Raise on failure."""
    started = athena.start_query_execution(QueryString=sql, WorkGroup=workgroup,
                                           ResultConfiguration={"OutputLocation": output})
    qid = started["QueryExecutionId"]
    deadline = time.monotonic() + timeout_seconds
    while True:
        status = athena.get_query_execution(QueryExecutionId=qid)["QueryExecution"]["Status"]
        state = status["State"]
        if state == "SUCCEEDED":
            return qid
        if state in ("FAILED", "CANCELLED"):
            raise MigrateError(f"{qid}: {state}: {mask(status.get('StateChangeReason') or '')}")
        if time.monotonic() > deadline:
            raise MigrateError(f"{qid}: still {state} after {timeout_seconds:.0f} s")
        time.sleep(poll_seconds)


def migrate(athena, variables: dict[str, str], workgroup: str, output: str, dry_run: bool = False, log=print,
            dirs: list[Path] | None = None) -> list[tuple[str, int, str]]:
    done = []
    for path in migration_files(dirs):
        for i, sql in enumerate(statements(path.read_text(encoding="utf-8"), variables), start=1):
            first = sql.splitlines()[0]
            if dry_run:
                log(f"[dry-run] {path.name} #{i}: {first}")
                done.append((path.name, i, "dry-run"))
                continue
            qid = run_statement(athena, sql, workgroup, output)
            log(f"{path.name} #{i}: {first} -> {qid}")
            done.append((path.name, i, qid))
    return done


def main() -> int:
    ap = argparse.ArgumentParser(allow_abbrev=False, description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--lake-bucket", required=True)
    ap.add_argument("--ops-prefix", default="tables/rl_ops/")  # Brief 11, PLAN.md 10.2; the policies allow only this one
    ap.add_argument("--workgroup", default="rl-data-etl")
    ap.add_argument("--output", help="s3://<results bucket>/<prefix>/ for the DDL results", default="")
    ap.add_argument("--region", default="eu-north-1")
    ap.add_argument("--profile", default=None, help="AWS profile (the owner's; never an admin profile exported)")
    ap.add_argument("--dir", action="append", type=Path, default=None,
                    help="a migrations folder; repeatable (default: ops/migrations of this brief). Files of all folders run in filename order.")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    variables = {"lake_bucket": args.lake_bucket, "ops_prefix": args.ops_prefix}
    if args.dry_run:
        try:
            migrate(None, variables, args.workgroup, args.output, dry_run=True, dirs=args.dir)
        except MigrateError as e:
            print(f"migration failed: {e}", file=sys.stderr)
            return 1
        return 0
    if not args.output:
        print("--output is required unless --dry-run", file=sys.stderr)
        return 2
    import boto3  # noqa: WPS433  (only here)
    from botocore.exceptions import BotoCoreError, ClientError
    try:
        session = boto3.Session(profile_name=args.profile, region_name=args.region)
        migrate(session.client("athena"), variables, args.workgroup, args.output, dirs=args.dir)
    except MigrateError as e:
        print(f"migration failed: {e}", file=sys.stderr)
        return 1
    except (BotoCoreError, ClientError) as e:  # a traceback would put ARNs with the account ID into a public log
        print(f"migration failed: {type(e).__name__}: {mask(str(e))}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
