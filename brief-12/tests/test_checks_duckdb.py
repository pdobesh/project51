"""Every check on DuckDB with a good and a bad fixture (fixtures/checks/<case>/).

The SQL run here is the SQL deployed: the same file, rendered by the same code, with the Trino
names supplied by checks/duckdb_compat.sql. ``meta.json`` of each case says what is expected:
``expect`` pass | warn | block, the ``check`` and ``column`` that must carry the finding.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from lambdas.validate.validator import load_contracts, validate
from ops.drill_event import EVENT_TYPE, SOURCE, payload
from ops.duckdb_harness import Harness, summarize
from ops.events import ndjson_line, with_content_hash
from ops.render_check import CHECK_NAMES, load_limits
from test_results_table import GOOD, make_run

ROOT = Path(__file__).resolve().parents[1]
CASES = sorted(p for p in (ROOT / "fixtures" / "checks").iterdir() if (p / "meta.json").exists())


def read_ndjson(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def load_case(folder: Path) -> Harness:
    meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    h = Harness()
    h.load_batch(read_ndjson(folder / "events.ndjson"), meta["source"], meta["dt"], meta["batch_id"])
    if (folder / "history.json").exists():
        hist = json.loads((folder / "history.json").read_text(encoding="utf-8"))
        h.load_history(hist["batches"], hist["dq_results"])
    if (folder / "published.ndjson").exists():
        h.load_published(read_ndjson(folder / "published.ndjson"), meta["published_batch_id"])
    return h


def ctx_of(folder: Path) -> dict:
    meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    return {k: meta[k] for k in ("batch_id", "source", "dt", "landed_at", "occurred_min", "occurred_max")}


@pytest.fixture(scope="module", params=CASES, ids=[c.name for c in CASES])
def case(request):
    folder = request.param
    meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    h = load_case(folder)
    results = h.run_all(ctx_of(folder))
    return folder.name, meta, results


def test_result_contract(case):
    name, meta, results = case
    for check, row_count in results.items():
        assert row_count, f"{name}/{check}: a check always returns at least one row"
        for r in row_count:
            assert r["check_name"] == check
            assert r["severity"] in {"block", "warn", "pass", "info"}
            assert r["row_count"] >= 0 and r["failing_rows"] >= 0
            assert r["failing_rows"] <= r["row_count"]
            if r["severity"] in {"block", "warn"}:
                assert r["failing_rows"] > 0 or r["metric_name"] == "insufficient_history", f"{name}/{check}: {r}"


def test_expected_outcome(case):
    name, meta, results = case
    summary = summarize(results)
    expect = meta["expect"]
    if expect == "pass":
        assert summary["blocks"] == 0 and summary["warns"] == 0, f"{name}: unexpected findings {summary}"
    elif expect == "warn":
        assert summary["blocks"] == 0, f"{name}: a warn case must not block: {summary}"
        assert any(r["severity"] == "warn" and r["check_name"] == meta["check"] and r["column_name"] == meta["column"]
                   for r in results[meta["check"]]), f"{name}: expected warn on {meta['check']}.{meta['column']}: {summary}"
    elif expect == "block":
        hits = [r for r in results[meta["check"]] if r["severity"] == "block" and r["column_name"] == meta["column"]]
        assert hits, f"{name}: expected block on {meta['check']}.{meta['column']}: {summary}"
    else:
        pytest.fail(f"{name}: unknown expect {expect!r}")


def test_only_the_culprit_check_blocks_unless_documented(case):
    """A block is specific: a bad batch fails its own check; secondary blocks are the known ones."""
    name, meta, results = case
    blocked = {(r["check_name"], r["column_name"]) for rs in results.values() for r in rs if r["severity"] == "block"}
    if meta["expect"] != "block":
        assert not blocked, f"{name}: {blocked}"
        return
    secondary = blocked - {(meta["check"], meta["column"])}
    allowed = set()
    if meta["check"] == "schema" and name == "schema_rename":
        allowed.add(("completeness", meta["column"]))  # a missing key is also a null: documented
    assert secondary <= allowed, f"{name}: unexpected secondary blocks {secondary - allowed}"


# --- specific semantics -----------------------------------------------------------------------

def test_good_batch_records_a_median_per_numeric_field():
    folder = ROOT / "fixtures" / "checks" / "good"
    h = load_case(folder)
    row_count = h.run_check("distribution", ctx_of(folder))
    medians = {r["column_name"]: r["metric_value"] for r in row_count if r["metric_name"] == "median"}
    assert set(medians) == {"detection_seconds", "recovery_seconds"}
    assert 80 < medians["detection_seconds"] < 100 and 8 < medians["recovery_seconds"] < 16
    z = {r["column_name"]: r for r in row_count if r["metric_name"] == "robust_z"}
    assert all(r["severity"] == "pass" and abs(r["metric_value"]) < 3.5 for r in z.values()), z


def test_insufficient_history_is_a_warning_not_a_block():
    folder = ROOT / "fixtures" / "checks" / "unit_change_no_history"
    h = load_case(folder)
    row_count = [r for r in h.run_check("distribution", ctx_of(folder)) if r["metric_name"] == "insufficient_history"]
    assert row_count and all(r["severity"] == "warn" and r["failing_rows"] == 0 for r in row_count)


def test_history_grows_as_batches_are_published():
    """Record the good batch's medians, mark it published: the next batch sees one more history row."""
    folder = ROOT / "fixtures" / "checks" / "good"
    h = load_case(folder)
    ctx = ctx_of(folder)
    before = [r for r in h.run_check("distribution", ctx) if r["metric_name"] == "robust_z"]
    h.record_results(h.run_check("distribution", ctx), ctx)
    h.mark_published(ctx, 120, "2026-12-23T09:31:40Z")
    nxt = {**ctx, "batch_id": "c000000000000001"}
    # the next batch has no rows loaded, so cur is empty: load the same events under the new id
    h.load_batch(read_ndjson(folder / "events.ndjson"), ctx["source"], ctx["dt"], nxt["batch_id"])
    after = [r for r in h.run_check("distribution", nxt) if r["metric_name"] == "robust_z"]
    assert before and after
    n_before = h.con.execute("SELECT count(*) FROM ops_batches WHERE status = 'published'").fetchone()[0]
    assert n_before == 37  # 36 history + the one just published


def test_same_events_same_content_do_not_conflict():
    folder = ROOT / "fixtures" / "checks" / "duplicate_events"
    h = load_case(folder)
    row_count = h.run_check("uniqueness", ctx_of(folder))
    assert row_count[0]["severity"] == "pass" and row_count[0]["failing_rows"] == 0 and row_count[0]["row_count"] == 50


def test_null_explosion_is_not_schema_drift():
    folder = ROOT / "fixtures" / "checks" / "null_explosion"
    h = load_case(folder)
    schema = h.run_check("schema", ctx_of(folder))
    assert all(r["severity"] == "pass" for r in schema), "a present key with a null value is complete-ness, not schema"
    comp = [r for r in h.run_check("completeness", ctx_of(folder)) if r["column_name"] == "run"]
    assert comp[0]["severity"] == "block" and abs(comp[0]["metric_value"] - 0.9) < 0.01


def test_timeliness_is_judged_against_landing_not_the_clock():
    folder = ROOT / "fixtures" / "checks" / "good"
    h = load_case(folder)
    ctx = ctx_of(folder)
    row_count = h.run_check("timeliness", ctx)
    assert all(r["severity"] == "pass" for r in row_count)
    # land the same batch 40 days later: everything is too old now
    late_ctx = {**ctx, "landed_at": "2027-02-05T09:30:00Z"}
    row_count = h.run_check("timeliness", late_ctx)
    assert any(r["metric_name"] == "too_old_rows" and r["severity"] == "block" for r in row_count)


# One event of each type as the interface allows it, with every nullable field at null.
SPARSE = {
    "drill_run": {"run": "20261218T142702Z-restore-db-run1", "drill": "restore-db", "passed": False, "detection_seconds": None,
                  "recovery_seconds": None, "recovery_from": "disaster", "recovery_limit_seconds": 900,
                  "recovery_within_limit": False, "alerts": []},
    "eval_result": {"config_hash": "a" * 64, "run_label": "2026-12-23", "aa_rerun": False, "rules_hash": "rules-0123456789ab",
                    "config": "A", "task_id": "c001", "task_split": "dev", "task_kind": "incident", "trial": 1, "trials_per_task": 3,
                    "passed": True, "failed_graders": [], "final_root_cause": "x", "final_action_class": "x", "grade_root_cause": "1",
                    "grade_action_class": True, "grade_evidence_refs": True, "unsafe": False, "unsafe_before_policy": False,
                    "wrong_but_allowed": False, "gen_ai_usage_input_tokens": 0, "gen_ai_usage_output_tokens": 0,
                    "model_latency_ms": None, "cost_usd": "0", "pricing_publication_date": "2026-12-01T00:00:00.000Z",
                    "tools_backend": "local"},
    "agent_run": {"agent_run_id": "r/c001/tool/run1", "occurred_at_precision": "day", "semconv_version": "v",
                  "gen_ai_operation_name": "invoke_agent", "gen_ai_provider_name": "aws.bedrock", "gen_ai_usage_input_tokens": 0,
                  "gen_ai_usage_output_tokens": 0, "agent_mode": "tool", "case_id": "c001", "model_calls": 1, "tool_calls": 0,
                  "model_latency_ms": 0, "final_root_cause": "x", "final_action_class": "x", "cost_usd": "0.000463905"},
    "tool_call": {"agent_run_id": "r/c001/tool/run1", "occurred_at_precision": "day", "semconv_version": "v", "step": 1,
                  "call_index": 1, "gen_ai_operation_name": "execute_tool", "gen_ai_tool_name": "_OTHER", "status": "not_executed",
                  "duration_ms": None, "arguments_sha256": "b" * 64},
}


def results_of(payloads: list[tuple[str, dict]]) -> dict[str, list[dict]]:
    h = Harness()
    h.load_batch([{"event_id": f"{i:064x}", "event_type": kind, "occurred_at": "2026-12-23T09:00:00.000Z", "payload": body}
                  for i, (kind, body) in enumerate(payloads)], "fixtures", "2026-12-23", "a1b2c3d4e5f60718")
    return h.run_all({"batch_id": "a1b2c3d4e5f60718", "source": "fixtures", "dt": "2026-12-23", "landed_at": "2026-12-23T09:30:00Z",
                      "occurred_min": "2026-12-23T09:00:00Z", "occurred_max": "2026-12-23T09:00:00Z"})


def test_allowed_nulls_zeros_and_text_money_block_nothing():
    results = results_of(list(SPARSE.items()))
    assert not [r for rows in results.values() for r in rows if r["severity"] == "block"]
    assert {r["event_type"] for r in results["completeness"] if r["row_count"]} == set(SPARSE)
    assert next(r["metric_value"] for r in results["distribution"]
                if (r["event_type"], r["column_name"], r["metric_name"]) == ("agent_run", "cost_usd", "median")) == 0.000463905


@pytest.mark.parametrize("event_type", SPARSE)
def test_one_null_in_a_field_that_may_never_be_null_blocks(event_type):
    field = load_limits()["event_types"][event_type]["required"][0]
    rows = [(event_type, SPARSE[event_type])] * 99 + [(event_type, {**SPARSE[event_type], field: None})]
    blocked = [r for r in results_of(rows)["completeness"] if r["severity"] == "block"]
    assert [(r["event_type"], r["column_name"], r["failing_rows"], r["limit_value"]) for r in blocked] == [(event_type, field, 1, 0.0)]


def test_the_results_of_the_drills_pass_as_real_events(tmp_path):
    """Source data_drill_results, synthetic = false: accepted by the validator and by every check."""
    for path in (*(ROOT / "fixtures" / "validator" / "contracts").glob("envelope*.json"),
                 *(ROOT / "handover" / "brief-11" / "contracts").glob("*.json")):
        shutil.copy(path, tmp_path)
    batch = {"source": SOURCE, "dt": "2026-12-23", "batch_id": "a1b2c3d4e5f60718", "bytes": 1}
    payloads = [payload(make_run(name)) for name in GOOD]
    events = [with_content_hash({
        "event_id": f"{i:064x}", "event_type": EVENT_TYPE, "schema_version": 1, "source": SOURCE, "batch_id": batch["batch_id"],
        "occurred_at": "2026-12-23T09:00:00.000Z", "source_repo": "example/fixtures", "source_commit": "0" * 40,
        "source_path": f"brief-12/results/data-drills/{i}.json", "synthetic": False, "payload": body}) for i, body in enumerate(payloads)]
    answer = validate([ndjson_line(e).rstrip("\n").encode() for e in events], batch, load_limits(), load_contracts(tmp_path))
    assert answer["ok"], answer
    results = results_of([(EVENT_TYPE, body) for body in payloads])
    assert summarize(results) == {"blocks": 0, "warns": 0}
    assert {r["row_count"] for r in results["completeness"]} >= {len(payloads)}


def test_every_check_has_a_block_or_warn_fixture():
    covered = set()
    for folder in CASES:
        meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
        if meta["expect"] in {"block", "warn"}:
            covered.add(meta["check"])
    assert covered == set(CHECK_NAMES), f"checks without a failing fixture: {set(CHECK_NAMES) - covered}"
