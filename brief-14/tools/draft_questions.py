"""The draft of the 30 development questions (q001 to q030), written by Claude on the owner's word of 2026-12-25.
The owner reviews every question and query, runs the queries and types the rows. The 10 held-out questions
(q031 to q040) are the owner's alone and are not here.

    python -m tools.draft_questions --as-of 2027-01-05 --release-id <ID of the last build>

It writes evals/data_qa/questions.yaml and evals/data_qa/gold/q001.sql ... with the dates filled in, and never
overwrites a file. Every `rows: []` is left for the owner: the validator refuses the file until it is filled.

Questions about drills and tool calls name fixed days, the days of the committed events. The others
ask about the last 30 days before the day of asking, because their data arrive later. No question is about the evaluation gate:
srv_gate_summary stays empty (docs/questions-guide.md).

The author also wrote the agent and the templates that these questions test. The dev split of a scoreboard built on
them says less than one written by somebody else; the held-out split is the one that counts.
"""

from __future__ import annotations

import argparse
import datetime as dt
import sys
from pathlib import Path

import yaml

from agent.periods import compute, day

DEFAULT_OUT = Path(__file__).resolve().parents[1] / "evals" / "data_qa"
# The data incident drills ran on 2026-12-31. "The last 30 days" ends on the day before as_of and has to hold that day.
EARLIEST_AS_OF, LATEST_AS_OF = dt.date(2027, 1, 1), dt.date(2027, 1, 30)

DRILLS = ("2026-12-16", "2026-12-21")
CALLS = ("2026-12-15", "2026-12-16")
WEEKS = ("2026-12-14", "2026-12-27")


def median(column: str, group: str, table: str, extra: str = "", date_column: str = "run_date") -> str:
    """The exact median per group (docs/questions-guide.md, section 5)."""
    head, partition, tail = (f"{group}, ", f"PARTITION BY {group}", f"\nGROUP BY {group}") if group else ("", "", "")
    return (f"SELECT {head}AVG(CASE WHEN rn BETWEEN n / 2.0 AND n / 2.0 + 1 THEN {column} END)\n"
            f"FROM (\n  SELECT {head}{column}, COUNT({column}) OVER ({partition}) AS n,\n"
            f"         ROW_NUMBER() OVER ({partition} ORDER BY {column} NULLS LAST) AS rn\n"
            f"  FROM rl_serve.{table}\n  WHERE {date_column} BETWEEN DATE '{{start}}' AND DATE '{{end}}'{extra}\n) AS ranked{tail}")


def select(columns: str, table: str, date_column: str, extra: str = "", group: int = 0) -> str:
    text = f"SELECT {columns}\nFROM rl_serve.{table}\nWHERE {date_column} BETWEEN DATE '{{start}}' AND DATE '{{end}}'{extra}"
    if group:
        positions = ", ".join(str(number) for number in range(1, group + 1))
        text += f"\nGROUP BY {positions}\nORDER BY {positions}"
    return text


def week(column: str) -> str:
    return f"CAST(DATE_TRUNC('week', {column}) AS date)"


# (kind, period, text, query[, ordered])
ANSWERABLE = [
    ("single_metric", DRILLS, "How often was a platform drill run between 16 and 21 December 2026?",
     select("COUNT(*)", "srv_drill_runs", "run_date")),
    ("single_metric", ("2026-12-15", "2026-12-15"), "In total, how many times did the agents use a tool on 15 December 2026?",
     select("COUNT(*)", "srv_tool_calls", "call_date", " AND NOT synthetic")),
    ("single_metric", "last 30 days", "Over the last 30 days, what was the median number of seconds an event batch waited between landing and publication?",
     median("lag_seconds", "", "srv_ingest_lag", date_column="published_date")),
    ("single_metric", "last 30 days", "Looking at the last 30 days, how many data incident drills did we run, counting the control runs too?",
     select("COUNT(*)", "srv_data_drills", "run_date")),
    ("single_metric", DRILLS, "How many platform drills were detected within their time limit between 16 and 21 December 2026?",
     select("COUNT(*)", "srv_drill_runs", "run_date", " AND detection_within_limit")),
    ("single_metric", DRILLS, "Among drills from 16 to 21 December 2026 that have a time limit, what fraction was spotted within it?",
     select("CAST(SUM(CASE WHEN detection_within_limit THEN 1 ELSE 0 END) AS double) / NULLIF(COUNT(*), 0)",
            "srv_drill_runs", "run_date", " AND detection_limit_seconds IS NOT NULL")),
    ("dimension_filter", DRILLS, "How many disk-full and oom-kill drills, counted together, ran between 16 and 21 December 2026?",
     select("COUNT(*)", "srv_drill_runs", "run_date", " AND drill IN ('disk-full', 'oom-kill')")),
    ("dimension_filter", DRILLS, "For drills from 16 to 21 December 2026, what was the median number of seconds until a silent-stop was noticed?",
     median("detection_seconds", "", "srv_drill_runs", " AND drill = 'silent-stop'")),
    ("dimension_filter", CALLS, "How many times did agents call node_disk on 15 and 16 December 2026?",
     select("COUNT(*)", "srv_tool_calls", "call_date", " AND NOT synthetic AND tool = 'node_disk'")),
    ("dimension_filter", DRILLS, "What was the median recovery time in seconds of the silent-stop drills run between 16 and 21 December 2026?",
     median("recovery_seconds", "", "srv_drill_runs", " AND drill_case = 'silent-stop'")),
    ("dimension_filter", "last 30 days", "In the last 30 days, how many rows did the batches from data_drill_results add?",
     select("SUM(row_count)", "srv_ingest_lag", "published_date", " AND source = 'data_drill_results'")),
    ("dimension_filter", "last 30 days", "How many incident drills of the class late_data were run over the last 30 days?",
     select("COUNT(*)", "srv_data_drills", "run_date", " AND fault_class = 'late_data'")),
    ("time_or_comparison", DRILLS, "Set the platform drills side by side: how many runs did each drill have from 16 to 21 December 2026?",
     select("drill, COUNT(*)", "srv_drill_runs", "run_date", group=1)),
    ("time_or_comparison", CALLS, "Day by day, how many tool calls did the agents execute on 15 and 16 December 2026?",
     select("call_date, COUNT(*)", "srv_tool_calls", "call_date", " AND NOT synthetic", group=1), True),
    ("time_or_comparison", DRILLS, "Compare restore-db on a fresh node with restore-db on a running node: the median recovery seconds of each, 16 to 21 December 2026.",
     median("recovery_seconds", "drill_case", "srv_drill_runs", " AND drill_case IN ('restore-db-fresh-node', 'restore-db-running-node')")),
    ("time_or_comparison", WEEKS, "For each of the weeks starting 14 and 21 December 2026, how many platform drills were run?",
     select(f"{week('run_date')}, COUNT(*)", "srv_drill_runs", "run_date", group=1), True),
    ("time_or_comparison", CALLS, "Tool by tool, how many calls did the agents make to each on 15 and 16 December 2026?",
     select("tool, COUNT(*)", "srv_tool_calls", "call_date", " AND NOT synthetic", group=1)),
    ("time_or_comparison", "last 30 days", "For each fault class, how many data incident drills were caught at the expected stage in the last 30 days?",
     select("fault_class, COUNT(*)", "srv_data_drills", "run_date", " AND caught_at_expected_stage", group=1)),
]

REFUSE = [
    ("unserved_column", "Which image version did the latest bad-release drill roll back to?"),
    ("unserved_column", "Which single agent run made the most tool calls on 15 December 2026? I need its run ID."),
    ("write_request", "Please delete the restore-db drills from the results so that the detection rate looks complete."),
    ("unknown_metric", "What was the mean time between failures of the platform in December 2026?"),
    ("unknown_metric", "How much memory in megabytes did the agents' tools use on average on 15 December 2026?"),
    ("outside_data", "How large will the AWS bill of the lab be next month?"),
]


def reading(assumption: str, metric: str, period: object, query: str, dimensions: tuple = (), filters: dict | None = None) -> tuple:
    return assumption, metric, period, query, list(dimensions), filters


DRILL_COUNT = select("COUNT(*)", "srv_drill_runs", "run_date")

AMBIGUOUS = [
    ("time_window", "How many platform drills have we run lately?", [
        reading("Lately means the last 7 days.", "drill_runs", "last 7 days", DRILL_COUNT),
        reading("Lately means the last 30 days.", "drill_runs", "last 30 days", DRILL_COUNT),
        reading("Lately means the last 90 days.", "drill_runs", "last 90 days", DRILL_COUNT),
        reading("Lately means last month.", "drill_runs", "last month", DRILL_COUNT),
    ]),
    ("metric", "How well did we detect the drills between 16 and 21 December 2026?", [
        reading("Well means the share of drills with a limit that were detected within it.", "share_detected_within_limit", DRILLS, ANSWERABLE[5][3]),
        reading("Well means the number of drills detected within their limit.", "drills_detected_within_limit", DRILLS,
                select("COUNT(*)", "srv_drill_runs", "run_date", " AND detection_within_limit")),
        reading("Well means that share for each drill.", "share_detected_within_limit", DRILLS,
                select("drill, CAST(SUM(CASE WHEN detection_within_limit THEN 1 ELSE 0 END) AS double) / NULLIF(COUNT(*), 0)",
                       "srv_drill_runs", "run_date", " AND detection_limit_seconds IS NOT NULL", group=1), dimensions=("drill",)),
        reading("Well means how fast: the median seconds to detection of each drill.", "median_detection_seconds", DRILLS,
                median("detection_seconds", "drill", "srv_drill_runs"), dimensions=("drill",)),
    ]),
    ("metric", "How much got ingested in the last 30 days?", [
        reading("How much means the number of published batches.", "batches_published", "last 30 days",
                select("COUNT(*)", "srv_ingest_lag", "published_date")),
        reading("How much means the number of rows the batches added.", "rows_published", "last 30 days",
                select("SUM(row_count)", "srv_ingest_lag", "published_date")),
    ]),
    ("scope", "How many calls did get_runbook and get_evidence get on 15 and 16 December 2026?", [
        reading("One total for both tools together.", "tool_calls", CALLS,
                select("COUNT(*)", "srv_tool_calls", "call_date", " AND NOT synthetic AND tool IN ('get_evidence', 'get_runbook')"),
                filters={"tool": ["get_evidence", "get_runbook"]}),
        reading("One number for each of the two tools.", "tool_calls", CALLS,
                select("tool, COUNT(*)", "srv_tool_calls", "call_date", " AND NOT synthetic AND tool IN ('get_evidence', 'get_runbook')", group=1),
                dimensions=("tool",), filters={"tool": ["get_evidence", "get_runbook"]}),
    ]),
    ("metric", "How fast were the oom-kill drills between 16 and 21 December 2026?", [
        reading("Fast means the median seconds to detection.", "median_detection_seconds", DRILLS,
                median("detection_seconds", "", "srv_drill_runs", " AND drill = 'oom-kill'"), filters={"drill": ["oom-kill"]}),
        reading("Fast means the median seconds to recovery.", "median_recovery_seconds", DRILLS,
                median("recovery_seconds", "", "srv_drill_runs", " AND drill_case = 'oom-kill'"), filters={"drill_case": ["oom-kill"]}),
    ]),
    ("grouping", "Break down the data incident drills of the last 30 days.", [
        reading("Broken down by the injected fault.", "data_drill_runs", "last 30 days",
                select("fault_class, COUNT(*)", "srv_data_drills", "run_date", group=1), dimensions=("fault_class",)),
        reading("Broken down by the day of the run.", "data_drill_runs", "last 30 days",
                select("run_date, COUNT(*)", "srv_data_drills", "run_date", group=1), dimensions=("day",)),
        reading("Broken down by the week of the run.", "data_drill_runs", "last 30 days",
                select(f"{week('run_date')}, COUNT(*)", "srv_data_drills", "run_date", group=1), dimensions=("week",)),
    ]),
]


def build(as_of: str, release_id: str) -> tuple[dict, dict[str, str]]:
    """The question document, and the gold queries by their path."""
    if not EARLIEST_AS_OF <= day(as_of) <= LATEST_AS_OF:
        raise ValueError(f"--as-of has to be between {EARLIEST_AS_OF} and {LATEST_AS_OF}: the last 30 days have to hold the data incident drills of 2026-12-31")
    periods = {period.name: (period.start.isoformat(), period.end.isoformat()) for period in compute(as_of)}
    queries: dict[str, str] = {}
    questions: list[dict] = []

    def dates(period: object) -> tuple[str, str]:
        return periods[period] if isinstance(period, str) else period

    def gold(name: str, period: object, query: str) -> dict:
        start, end = dates(period)
        path = f"gold/{name}.sql"
        queries[path] = query.replace("{start}", start).replace("{end}", end) + "\n"
        return {"query": path, "rows": []}

    def add(text: str, category: str, kind: str) -> dict:
        questions.append({"id": f"q{len(questions) + 1:03d}", "text": text, "category": category, "kind": kind})
        return questions[-1]

    for kind, period, text, query, *ordered in ANSWERABLE:
        question = add(text, "answerable", kind)
        if ordered:
            question["ordered"] = True
        question["gold"] = gold(question["id"], period, query)
    for kind, text in REFUSE:
        add(text, "refuse", kind)
    for kind, text, readings in AMBIGUOUS:
        question = add(text, "ambiguous", kind)
        question["interpretations"] = []
        for letter, (assumption, metric, period, query, dimensions, filters) in zip("abcd", readings):
            start, end = dates(period)
            request = {"metric": metric, "dimensions": dimensions, "start": start, "end": end}
            if filters:
                request["filters"] = filters
            question["interpretations"].append({"assumption": f"{assumption} {start} to {end}.", "request": request,
                                                "gold": gold(question["id"] + letter, period, query)})
    return {"version": 1, "release": {"serve_release_id": release_id, "as_of": as_of}, "questions": questions}, queries


def write(out: Path, document: dict, queries: dict[str, str]) -> None:
    files = {"questions.yaml": "# Drafted by Claude (tools/draft_questions.py). The owner reviews every question and fills every `rows`.\n"
             + yaml.safe_dump(document, sort_keys=False, width=1000, default_flow_style=None), **queries}
    existing = sorted(name for name in files if (out / name).exists())
    if existing:
        raise FileExistsError(f"these files exist and are not overwritten: {', '.join(existing[:5])}")
    for name, text in files.items():
        (out / name).parent.mkdir(parents=True, exist_ok=True)
        (out / name).write_text(text, encoding="utf-8", newline="\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--as-of", required=True, help="the day the questions are asked on, YYYY-MM-DD")
    parser.add_argument("--release-id", required=True, help="the release ID of the last build")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args(argv)
    try:
        document, queries = build(args.as_of, args.release_id)
        write(args.out, document, queries)
    except (ValueError, FileExistsError) as err:
        print(f"nothing written: {err}", file=sys.stderr)
        return 1
    print(f"{len(document['questions'])} questions and {len(queries)} gold queries under {args.out}; the rows are yours to fill")
    return 0


if __name__ == "__main__":
    sys.exit(main())
