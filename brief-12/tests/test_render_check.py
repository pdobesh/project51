"""The renderer: allow lists, placeholders, generated blocks, and a Trino parse of every check."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import sqlglot

from ops.render_check import CHECK_NAMES, RenderError, load_limits, render_all, render_check

ROOT = Path(__file__).resolve().parents[1]
INTERFACE = ROOT.parent / "data-interfaces-v1.md"
SECTIONS = {"drill_run": "## 4. ", "eval_result": "## 5. ", "agent_run": "### 6.1 ", "tool_call": "### 6.2 "}
# Units the distribution check judges, and the fields it leaves out although they have one (checks/limits.yaml).
MEASURED = {"s", "ms", "tokens", "USD"}
NOT_JUDGED = {"drill_run": {"held_seconds", "approval_wait_seconds", "rpo_seconds"}, "agent_run": {"gen_ai_request_max_tokens"},
              "tool_call": {"duration_ms"}}

TABLES = {"events_table": "rl_raw.events", "stg_table": "rl_stg.stg_events",
          "batches_table": "rl_ops.ops_batches", "dq_table": "rl_ops.ops_dq_results"}
CTX = {"batch_id": "a1b2c3d4e5f60718", "source": "drill_results", "dt": "2026-12-23",
       "landed_at": "2026-12-23T09:30:00Z", "occurred_min": "2026-12-22T23:31:00Z", "occurred_max": "2026-12-23T09:25:00Z"}


@pytest.fixture(scope="module")
def limits():
    return load_limits()


def test_every_check_renders_and_parses_as_trino(limits):
    for name, sql in render_all(CTX, limits, TABLES).items():
        assert "${" not in sql, f"{name}: unrendered placeholder"
        sqlglot.parse_one(sql, read="trino")


def test_every_check_reads_the_batch_in_place(limits):
    for name, sql in render_all(CTX, limits, TABLES).items():
        assert "FROM rl_raw.events" in sql
        assert "source = 'drill_results' AND dt = '2026-12-23'" in sql, f"{name}: partition filter"
        assert "\"$path\" LIKE '%/batch=a1b2c3d4e5f60718/%'" in sql, f"{name}: batch path filter"
        # never a scan of the raw table without the partition filter
        for m in re.finditer(r"FROM rl_raw\.events", sql):
            tail = sql[m.end(): m.end() + 200]
            assert "source =" in tail, f"{name}: raw table read without a source filter"


def test_published_table_reads_carry_the_partition_predicate(limits):
    sql = render_check("uniqueness", CTX, limits, TABLES)
    assert "s.occurred_at BETWEEN" in sql and "2026-12-22T23:31:00Z" in sql and "2026-12-23T09:25:00Z" in sql


def test_blocks_are_generated_per_event_type_and_field(limits):
    sql = render_check("completeness", CTX, limits, TABLES)
    for event_type, spec in limits["event_types"].items():
        for field in spec["required"]:
            assert f"('{event_type}', '{field}', CAST(" in sql
    assert "CAST(0.0 AS DOUBLE)" in sql   # the per-field overrides
    assert "CAST(0.02 AS DOUBLE)" in sql  # the default, for synthetic_note
    dist = render_check("distribution", CTX, limits, TABLES)
    for event_type, spec in limits["event_types"].items():
        for field in spec.get("numeric", {}):
            assert f"('{event_type}', '{field}')" in dist


@pytest.mark.parametrize("name", ["schema", "completeness", "distribution"])
def test_the_batch_is_read_once_and_medians_are_not_approximated(limits, name):
    """Athena inlines a WITH clause at every reference: a block per field would be far over its stage limit.
    distribution reads its scored rows twice, so two scans are the most."""
    sql = render_check(name, CTX, limits, TABLES)
    assert sql.count("FROM batch") == 1 and "approx_percentile(" not in sql.replace("approx_percentile returns", "")


@pytest.mark.parametrize("key, bad", [
    ("batch_id", "abc'; DROP TABLE x; --"),
    ("batch_id", "ABCDEF0123456789"),
    ("source", "drill results"),
    ("dt", "2026-12-23T00:00:00Z"),
    ("landed_at", "yesterday"),
    ("occurred_min", "2026-12-23 09:00:00"),
])
def test_values_are_checked_before_they_enter_the_sql(limits, key, bad):
    with pytest.raises(RenderError):
        render_check("schema", {**CTX, key: bad}, limits, TABLES)


def test_table_names_are_identifiers(limits):
    with pytest.raises(RenderError):
        render_check("schema", CTX, limits, {**TABLES, "events_table": "rl_raw.events; --"})


def test_unknown_check_and_placeholder(limits, tmp_path):
    with pytest.raises(RenderError):
        render_check("nope", CTX, limits, TABLES)
    (tmp_path / "schema.sql").write_text("SELECT ${mystery}", encoding="utf-8")
    (tmp_path / "schema.field.sql").write_text("x", encoding="utf-8")
    with pytest.raises(RenderError, match="mystery"):
        render_check("schema", CTX, limits, TABLES, checks_dir=tmp_path)


def interface_fields(event_type: str) -> dict[str, tuple[str, str, str]]:
    """field -> (type, unit, null) from the payload table of the approved interface."""
    text = INTERFACE.read_text(encoding="utf-8")
    table = text[text.index("\n" + SECTIONS[event_type]):]
    table = table[table.index("\n| Field | Type | Unit | Null |") + 1:].split("\n\n")[0]
    rows = [[cell.strip() for cell in line.split("|")[1:5]] for line in table.splitlines()[2:]]
    return {name.strip("`"): (kind, unit, null) for name, kind, unit, null in rows}


@pytest.mark.parametrize("event_type", SECTIONS)
def test_the_fields_are_those_of_the_interface(limits, event_type):
    """Required: never null and no list (json_extract_scalar of a list is NULL in Athena, not in DuckDB)."""
    fields, spec = interface_fields(event_type), limits["event_types"][event_type]
    assert {null for _, _, null in fields.values()} == {"yes", "no"}
    assert spec["required"] == [f for f, (kind, _, null) in fields.items() if null == "no" and not kind.startswith("array")]
    assert spec["null_rate_limits"] == dict.fromkeys(spec["required"], 0.0)
    measured = {f: {"unit": unit} for f, (_, unit, _) in fields.items()
                if unit in MEASURED and not f.endswith("_limit_seconds") and f != "observation_window_seconds"}
    left_out = NOT_JUDGED.get(event_type, set())
    assert left_out <= set(measured)
    assert spec.get("numeric", {}) == {f: unit for f, unit in measured.items() if f not in left_out}


def test_the_fields_of_a_drill_result_are_those_of_its_contract(limits):
    schema = json.loads((ROOT / "handover" / "brief-11" / "contracts" / "data_drill_run-v1.schema.json").read_text(encoding="utf-8"))

    def fits(spec: dict) -> bool:
        return None not in spec.get("enum", []) and "null" not in spec.get("type", []) and spec.get("type") != "array"
    spec = limits["event_types"]["data_drill_run"]
    assert spec["required"] == [f for f in schema["required"] if fits(schema["properties"][f])]
    assert spec["null_rate_limits"] == dict.fromkeys(spec["required"], 0.0)
    assert "only_source" not in spec, "the validator would demand synthetic = true, and these runs are real"


def test_limits_file_is_complete(limits):
    assert limits["min_history"] <= limits["history_batches"]
    assert limits["late_window_seconds"] < limits["max_age_seconds"]
    assert 0 < limits["z_limit"] and 0 < limits["mad_floor"] < 1e-3
    assert set(CHECK_NAMES) == {"schema", "completeness", "uniqueness", "timeliness", "distribution"}


@pytest.mark.parametrize("dt", ["2026-12-23\n", "\u0662\u0660\u0662\u0666-12-23"])
def test_allow_lists_cover_the_whole_value_in_ascii(dt):
    from ops.render_check import RenderError, _check
    with pytest.raises(RenderError):
        _check("dt", dt)


def test_median_jump_changes_only_the_listed_sources(limits):
    plain = {k: v for k, v in limits.items() if not k.startswith("median_jump")}
    today = render_check("distribution", CTX, plain, TABLES)
    assert render_check("distribution", CTX, limits, TABLES) == today
    assert render_check("distribution", CTX, {**limits, "median_jump_sources": ["agent_b05"]}, TABLES) == today
    on = {**limits, "median_jump_sources": [CTX["source"]]}
    sql = render_check("distribution", CTX, on, TABLES)
    assert "AS jumped" in sql and "NULLIF(" in sql and "${" not in sql
    sqlglot.parse_one(sql, read="trino")
    for name in set(CHECK_NAMES) - {"distribution"}:
        assert render_check(name, CTX, on, TABLES) == render_check(name, CTX, limits, TABLES)


@pytest.mark.parametrize("extra", ["median_jump_sources: agent_b05", "median_jump_sources: [agent_b99]",
                                   "median_jump_factor: 1"])
def test_median_jump_settings_are_checked(tmp_path, extra):
    text = (ROOT / "checks" / "limits.yaml").read_text(encoding="utf-8")
    key = extra.split(":")[0]
    text = re.sub(rf"(?m)^{key}:.*$", extra, text)
    (tmp_path / "limits.yaml").write_text(text, encoding="utf-8")
    with pytest.raises(RenderError):
        load_limits(tmp_path / "limits.yaml")
