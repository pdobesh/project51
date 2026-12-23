"""Run a check on DuckDB against a batch and, where needed, published rows and history.

The harness creates the four tables the checks read, with plain names (``events``, ``stg_events``,
``ops_batches``, ``ops_dq_results``), loads the Trino-compatibility macros from
``checks/duckdb_compat.sql``, sets the session to UTC (Athena's zone), and renders the check with
``ops.render_check`` exactly as the Lambda does. Standard library plus duckdb.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

import duckdb

from ops.render_check import CHECKS_DIR, load_limits, render_check

TABLES = {"events_table": "events", "stg_table": "stg_events",
          "batches_table": "ops_batches", "dq_table": "ops_dq_results"}

RESULT_COLUMNS = ("check_name", "event_type", "column_name", "severity", "failing_rows", "row_count",
                  "metric_name", "metric_value", "limit_value")

DDL = """
CREATE TABLE events (
    event_id VARCHAR, event_type VARCHAR, schema_version INTEGER, occurred_at VARCHAR, source_repo VARCHAR,
    source_commit VARCHAR, source_path VARCHAR, synthetic BOOLEAN, payload VARCHAR, content_sha256 VARCHAR,
    source VARCHAR, dt VARCHAR, "$path" VARCHAR
);
CREATE TABLE stg_events (
    event_id VARCHAR, event_type VARCHAR, schema_version INTEGER, occurred_at TIMESTAMP, source_repo VARCHAR,
    source_commit VARCHAR, source_path VARCHAR, synthetic BOOLEAN, payload VARCHAR, content_sha256 VARCHAR,
    source VARCHAR, dt VARCHAR, batch_id VARCHAR
);
CREATE TABLE ops_batches (
    batch_id VARCHAR, source VARCHAR, dt VARCHAR, status VARCHAR, row_count BIGINT,
    landed_at TIMESTAMP, published_at TIMESTAMP, recorded_at TIMESTAMP
);
CREATE TABLE ops_dq_results (
    batch_id VARCHAR, source VARCHAR, dt VARCHAR, check_name VARCHAR, event_type VARCHAR, column_name VARCHAR,
    severity VARCHAR, failing_rows BIGINT, row_count BIGINT, metric_name VARCHAR, metric_value DOUBLE,
    limit_value DOUBLE, recorded_at TIMESTAMP
);
"""


def batch_path(bucket: str, source: str, dt: str, batch_id: str) -> str:
    return f"s3://{bucket}/incoming/source={source}/dt={dt}/batch={batch_id}/events.ndjson"


def _ts(value: str | None) -> datetime | None:
    if value is None:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc).replace(tzinfo=None)


def _envelope(event: dict, occurred_at) -> tuple:
    """The ten columns both event tables start with."""
    return (event.get("event_id"), event.get("event_type"), event.get("schema_version"), occurred_at, event.get("source_repo"),
            event.get("source_commit"), event.get("source_path"), event.get("synthetic"),
            json.dumps(event.get("payload"), sort_keys=True, separators=(",", ":")), event.get("content_sha256"))


class Harness:
    def __init__(self, limits_path: Path | None = None, checks_dir: Path | None = None):
        self.checks_dir = checks_dir or CHECKS_DIR
        self.limits = load_limits(limits_path)
        self.con = duckdb.connect()
        self.con.execute("SET TimeZone = 'UTC'")
        self.con.execute(DDL)
        self.con.execute((self.checks_dir / "duckdb_compat.sql").read_text(encoding="utf-8"))

    # --- loading ---------------------------------------------------------------------------

    def load_batch(self, events: Iterable[dict], source: str, dt: str, batch_id: str, bucket: str = "rl-data-raw") -> int:
        path = batch_path(bucket, source, dt, batch_id)
        rows = [(*_envelope(e, e.get("occurred_at")), source, dt, path) for e in events]
        self.con.executemany(f"INSERT INTO events VALUES ({', '.join('?' * 13)})", rows)
        return len(rows)

    def load_published(self, events: Iterable[dict], batch_id: str) -> int:
        rows = [(*_envelope(e, _ts(e.get("occurred_at"))), e.get("source"), (e.get("occurred_at") or "")[:10], batch_id)
                for e in events]
        self.con.executemany(f"INSERT INTO stg_events VALUES ({', '.join('?' * 13)})", rows)
        return len(rows)

    def load_history(self, batches: Iterable[dict], dq_rows: Iterable[dict]) -> None:
        self.con.executemany(
            "INSERT INTO ops_batches VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [(b["batch_id"], b["source"], b.get("dt"), b.get("status", "published"), b.get("row_count"),
              _ts(b.get("landed_at")), _ts(b.get("published_at")), _ts(b.get("recorded_at"))) for b in batches])
        self.con.executemany(
            "INSERT INTO ops_dq_results VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [(r["batch_id"], r["source"], r.get("dt"), r["check_name"], r.get("event_type"), r.get("column_name"),
              r.get("severity"), r.get("failing_rows"), r.get("row_count"), r.get("metric_name"), r.get("metric_value"),
              r.get("limit_value"), _ts(r.get("recorded_at"))) for r in dq_rows])

    # --- running ---------------------------------------------------------------------------

    def render(self, name: str, ctx: dict) -> str:
        return render_check(name, ctx, self.limits, TABLES, self.checks_dir)

    def run_check(self, name: str, ctx: dict) -> list[dict]:
        sql = self.render(name, ctx)
        cur = self.con.execute(sql)
        names = [d[0] for d in cur.description]
        assert tuple(names) == RESULT_COLUMNS, f"{name}: columns {names}"
        out = []
        for row in cur.fetchall():
            rec = dict(zip(names, row))
            for key in ("failing_rows", "row_count"):
                rec[key] = int(rec[key]) if rec[key] is not None else None
            for key in ("metric_value", "limit_value"):
                rec[key] = float(rec[key]) if rec[key] is not None else None
            out.append(rec)
        return out

    def run_all(self, ctx: dict) -> dict[str, list[dict]]:
        from ops.render_check import CHECK_NAMES
        return {name: self.run_check(name, ctx) for name in CHECK_NAMES}

    def record_results(self, results: Iterable[dict], ctx: dict) -> None:
        """What the Athena INSERT wrapper does: write a batch's check rows into ops_dq_results."""
        self.con.executemany(
            "INSERT INTO ops_dq_results VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [(ctx["batch_id"], ctx["source"], ctx["dt"], r["check_name"], r["event_type"], r["column_name"],
              r["severity"], r["failing_rows"], r["row_count"], r["metric_name"], r["metric_value"], r["limit_value"],
              _ts(ctx["landed_at"])) for r in results])

    def mark_published(self, ctx: dict, row_count: int, published_at: str) -> None:
        self.con.execute("INSERT INTO ops_batches VALUES (?, ?, ?, 'published', ?, ?, ?, ?)",
                         [ctx["batch_id"], ctx["source"], ctx["dt"], row_count, _ts(ctx["landed_at"]),
                          _ts(published_at), _ts(published_at)])


def summarize(results: dict[str, list[dict]]) -> dict:
    """How many rows block and how many warn."""
    severities = [r["severity"] for rows in results.values() for r in rows]
    return {"blocks": severities.count("block"), "warns": severities.count("warn")}
