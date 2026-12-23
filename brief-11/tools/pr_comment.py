"""Write one comment per topic into a pull request, and update it on the next push.

    python -m tools.pr_comment terraform --pr 7 --stack 11-lake --outcome success --log <file>
    python -m tools.pr_comment dbt --pr 7 --outcome success --since <UTC time> --run-results <file> --mode slim

`terraform` publishes the output of init and plan. `dbt` publishes the models that were built, and the queries,
scanned bytes and cost of the build. It asks Athena for every query of the workgroup rl-data-ci since the start of
the build, because one model runs several queries and dbt reports only the last one.

A comment is public and "::add-mask::" does not reach it: the whole body goes through tools/mask.py of the
repository root right before it is sent, and nothing is sent when that fails. The comment is found by a hidden
marker, and only when github-actions[bot] wrote it, because anybody can write the marker.

GH_TOKEN, GITHUB_REPOSITORY and the run come from the environment of the job. Standard library, `gh` and the AWS CLI.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BOT = "github-actions[bot]"
LOG_LIMIT = 55_000  # GitHub refuses a comment above 65,536 characters
WORKGROUP = "rl-data-ci"
# reference-data-stack.md, sections 2.1 and 3: 5 USD per TB, rounded up to the next MB, at least 10 MB per query.
USD_PER_TB = 5.0
MB = 1024**2


class CommentError(Exception):
    """The comment cannot be written."""


def whole_words(text: str) -> str:
    """The start of an error. It is masked later, so no word may be cut: half an account ID is not recognised."""
    return " ".join(text.split()[:80])


def run(command: list[str], text: str | None = None) -> str:
    done = subprocess.run(command, input=text, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    if done.returncode:
        raise CommentError(f"{' '.join(command[:3])} failed: {whole_words(done.stderr)}")
    return done.stdout


def masked(text: str, tool: Path) -> str:
    return run([sys.executable, str(tool)], text)


# --- terraform ----------------------------------------------------------------------------------------------------


def fenced(text: str) -> str:
    """A code block that the text cannot end."""
    fence = "`" * max(3, 1 + max((len(ticks) for ticks in re.findall(r"`+", text)), default=0))
    if len(text) > LOG_LIMIT:
        text = f"[... the first {len(text) - LOG_LIMIT} characters are left out ...]\n{text[-LOG_LIMIT:]}"
    return f"{fence}text\n{text.rstrip()}\n{fence}"


def terraform_body(stack: str, outcome: str, log: str) -> str:
    summary = re.findall(r"^(?:Plan: .*|No changes\..*)$", log, re.MULTILINE)
    if outcome != "success":
        result = "**The plan failed or did not run.**"
    else:
        result = summary[-1] if summary else "The plan ended well, but its summary line is missing."
    destroyed = re.search(r"([1-9][0-9]*) to destroy", summary[-1]) if summary else None
    lines = [f"### Terraform plan of `{stack}`", "", result]
    if destroyed:
        lines += ["", f"**{destroyed.group(1)} to destroy: look at every one of them.**"]
    lines += [
        "",
        "This plan is never applied. After the merge `main` is planned again, and that plan waits for the approval.",
        "",
        "<details><summary>Output, masked</summary>",
        "",
        fenced(log.replace("\r", "")) if log.strip() else "There is no output.",
        "",
        "</details>",
    ]
    return "\n".join(lines)


# --- dbt ----------------------------------------------------------------------------------------------------------


def moment(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise CommentError(f"the time {value} has no time zone")
    return parsed


def queries_since(since: datetime, aws=run) -> list[dict]:
    """Every query of the workgroup from `since` on. Athena lists the newest first."""
    found, token = [], None
    while True:
        page = ["aws", "athena", "list-query-executions", "--work-group", WORKGROUP, "--max-results", "50",
                "--no-paginate", "--output", "json"]
        answer = json.loads(aws(page + (["--next-token", token] if token else [])))
        ids = answer.get("QueryExecutionIds", [])
        if not ids:
            return found
        details = json.loads(aws(["aws", "athena", "batch-get-query-execution", "--output", "json",
                                  "--query-execution-ids", *ids]))["QueryExecutions"]
        new = [query for query in details if moment(query["Status"]["SubmissionDateTime"]) >= since]
        found += new
        token = answer.get("NextToken")
        if len(new) < len(ids) or not token:
            return found


def cost(queries: list[dict]) -> dict:
    """An estimate by the published rules: DDL and failed queries are free, a cancelled query is billed."""
    scanned = billed = 0
    for query in queries:
        size = int((query.get("Statistics") or {}).get("DataScannedInBytes") or 0)
        scanned += size
        if query.get("StatementType") != "DDL" and query["Status"]["State"] in ("SUCCEEDED", "CANCELLED"):
            billed += max(10, math.ceil(size / MB))
    return {"queries": len(queries), "scanned": scanned, "billed_mb": billed, "usd": billed * MB / 1024**4 * USD_PER_TB}


def built(run_results: Path) -> list[tuple[str, str]]:
    """(node, status). The names of tests hold spaces and quotes, so only the readable part is kept."""
    if not run_results.is_file():
        return []
    results = json.loads(run_results.read_text(encoding="utf-8")).get("results", [])
    names = [(".".join(result["unique_id"].split(".")[:1] + result["unique_id"].split(".")[2:3]), result["status"]) for result in results]
    return [(re.sub(r"[^\w.]", "", name), re.sub(r"\W", "", status)) for name, status in names]


def dbt_body(outcome: str, mode: str, nodes: list[tuple[str, str]], numbers: dict) -> str:
    what = {
        "slim": "Changed models and everything below them; the rest is read from the tables of `main`.",
        "full": "There is no manifest of `main` yet, so every model was built from the committed fixtures.",
        "none": "The build did not get as far as choosing its models.",
    }[mode]
    models = [node for node in nodes if not node[0].startswith("test.")]
    tests = [node for node in nodes if node[0].startswith("test.")]
    lines = [
        "### dbt build on Athena", "",
        "The build succeeded." if outcome == "success" else "**The build failed.**", "", what, "",
        "| Queries | Scanned bytes | Billed MB | Cost in USD, estimated |", "|---|---|---|---|",
        f"| {numbers['queries']} | {numbers['scanned']:,} | {numbers['billed_mb']} | {numbers['usd']:.5f} |", "",
        f"Tests: {sum(status == 'pass' for _, status in tests)} of {len(tests)} passed.", "",
    ]
    lines += [f"- `{name}`: {status}" for name, status in models[:100]] or ["No model was built."]
    failed = [name for name, status in tests if status not in ("pass", "skipped")]
    lines += [f"- `{name}`: not passed" for name in failed[:50]]
    return "\n".join(lines)


# --- the comment --------------------------------------------------------------------------------------------------


def frame(marker: str, body: str, env) -> str:
    run_id, attempt = env.get("GITHUB_RUN_ID", ""), env.get("GITHUB_RUN_ATTEMPT", "")
    link = f"https://github.com/{env['GITHUB_REPOSITORY']}/actions/runs/{run_id}/attempts/{attempt}"
    return f"{marker}\n{body}\n\n[Run {run_id}, attempt {attempt}]({link})\n"


def post(pr: str, marker: str, body: str, repository: str, gh=run) -> str:
    comments = f"repos/{repository}/issues/{pr}/comments"
    pages = json.loads(gh(["gh", "api", "--paginate", "--slurp", f"{comments}?per_page=100"]))
    mine = [
        comment["id"] for page in pages for comment in page
        if comment["user"]["login"] == BOT and comment["body"].startswith(marker)
    ]
    text = json.dumps({"body": body})
    if mine:
        gh(["gh", "api", "--method", "PATCH", f"repos/{repository}/issues/comments/{int(mine[0])}", "--input", "-"], text)
        return "updated"
    gh(["gh", "api", "--method", "POST", comments, "--input", "-"], text)
    return "created"


def main(argv: list[str] | None = None, env=None, call=run) -> int:
    env = os.environ if env is None else env
    parser = argparse.ArgumentParser(allow_abbrev=False, description=__doc__.splitlines()[0])
    parser.add_argument("--mask", type=Path, default=ROOT / "tools" / "mask.py", help=argparse.SUPPRESS)
    commands = parser.add_subparsers(dest="topic", required=True)
    terraform = commands.add_parser("terraform", allow_abbrev=False)
    terraform.add_argument("--stack", required=True)
    terraform.add_argument("--log", type=Path, required=True)
    dbt = commands.add_parser("dbt", allow_abbrev=False)
    dbt.add_argument("--since", required=True)
    dbt.add_argument("--run-results", type=Path, required=True)
    dbt.add_argument("--mode", default="none")
    for command in (terraform, dbt):
        command.add_argument("--pr", required=True)
        command.add_argument("--outcome", required=True)
    args = parser.parse_args(argv)
    try:
        if not re.fullmatch(r"[1-9][0-9]*", args.pr):
            raise CommentError("--pr is not a number")
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", env.get("GITHUB_REPOSITORY", "")):
            raise CommentError("GITHUB_REPOSITORY is missing")
        if args.topic == "terraform":
            if not re.fullmatch(r"[0-9]{2}-[a-z]+", args.stack):
                raise CommentError("--stack looks like 11-lake")
            topic = f"terraform:{args.stack}"
            log = args.log.read_text(encoding="utf-8", errors="replace") if args.log.is_file() else ""
            # Masked before fenced() cuts it: half an account ID would not be recognised.
            body = terraform_body(args.stack, args.outcome, masked(log, args.mask))
        else:
            topic = "dbt"
            queries = queries_since(moment(args.since), call)
            mode = args.mode if args.mode in ("slim", "full") else "none"
            body = dbt_body(args.outcome, mode, built(args.run_results), cost(queries))
        marker = f"<!-- brief-11:{topic} -->"
        text = masked(frame(marker, body, env), args.mask)
        done = post(args.pr, marker, text, env["GITHUB_REPOSITORY"], call)
    except (CommentError, OSError, ValueError, KeyError) as error:
        message = str(error)
        try:
            message = masked(message, args.mask).strip()
        except (CommentError, OSError):
            message = "and its message could not be masked"
        print(f"pr_comment: {message}", file=sys.stderr)
        return 1
    print(f"{done} the comment {topic}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
