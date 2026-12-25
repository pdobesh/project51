"""Render a check (checks/<name>.sql) for one batch: placeholders, limits and generated blocks.

Used by the DuckDB tests and, unchanged, by the Lambda ``rl-data-fn-validate`` (action ``render``).
Substitution is Terraform's ``${name}`` syntax, by regex: no Jinja, no eval. Every value is
checked against an allow list before it is placed into the SQL.

    sql = render_check("completeness", ctx, limits, tables)

``ctx``: batch_id, source, dt, landed_at, occurred_min, occurred_max (strings).
``tables``: events_table, stg_table, batches_table, dq_table.
``limits``: the parsed checks/limits.yaml (``load_limits``).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

CHECKS_DIR = Path(__file__).resolve().parents[1] / "checks"
CHECK_NAMES = ("schema", "completeness", "uniqueness", "timeliness", "distribution")
TABLE_KEYS = ("events_table", "stg_table", "batches_table", "dq_table")
CTX_KEYS = ("batch_id", "source", "dt", "landed_at", "occurred_min", "occurred_max")

PLACEHOLDER = re.compile(r"\$\{(\w+)\}")

_IDENT = r"[a-z_][a-z0-9_]*"
PATTERNS = {
    "table": re.compile(rf"^(?:{_IDENT}\.)?{_IDENT}$"),
    "batch_id": re.compile(r"^[0-9a-f]{16}$"),
    "source": re.compile(r"^[a-z][a-z0-9_]{0,63}$"),
    "dt": re.compile(r"^\d{4}-\d{2}-\d{2}$"),
    "timestamp": re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z$"),
    "number": re.compile(r"^-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?$"),
    "field": re.compile(r"^[a-z][a-z0-9_]{0,63}$"),
    "event_type": re.compile(r"^[a-z][a-z0-9_.]{0,63}$"),
}

LIMIT_KEYS = ("null_rate_limit", "future_tolerance_seconds", "late_window_seconds", "max_age_seconds",
              "history_batches", "min_history", "z_limit", "mad_floor")


class RenderError(ValueError):
    pass


def load_limits(path: Path | None = None) -> dict:
    path = path or CHECKS_DIR / "limits.yaml"
    limits = yaml.safe_load(path.read_text(encoding="utf-8"))
    if limits.get("schema") != 1:
        raise RenderError(f"{path}: unknown limits schema")
    for key in LIMIT_KEYS:
        if key not in limits:
            raise RenderError(f"{path}: missing limit {key}")
    for event_type, spec in (limits.get("event_types") or {}).items():
        _check("event_type", event_type)
        for field in spec.get("required") or []:
            _check("field", field)
        for field, override in (spec.get("null_rate_limits") or {}).items():
            _check("field", field)
            _check("number", override)
        for field, meta in (spec.get("numeric") or {}).items():
            _check("field", field)
            if not isinstance(meta, dict) or not meta.get("unit"):
                raise RenderError(f"{path}: numeric field {event_type}.{field} needs a unit")
    jump_sources = limits.get("median_jump_sources", [])
    if not isinstance(jump_sources, list):
        raise RenderError(f"{path}: median_jump_sources must be a list")
    for source in jump_sources:
        _check("source", source)
        if source not in (limits.get("allowed_sources") or []):
            raise RenderError(f"{path}: median_jump_sources names {source!r}, not in allowed_sources")
    if float(_num(limits.get("median_jump_factor", 10))) <= 1:
        raise RenderError(f"{path}: median_jump_factor must be above 1")
    return limits


def _check(kind: str, value: Any) -> str:
    text = str(value)
    if not (text.isascii() and PATTERNS[kind].fullmatch(text)):
        raise RenderError(f"value {text!r} is not a valid {kind}")
    return text


def _num(value: Any) -> str:
    text = repr(float(value)) if isinstance(value, float) else str(value)
    return _check("number", text)


def _sub(template: str, mapping: dict[str, str]) -> str:
    def repl(m: re.Match) -> str:
        name = m.group(1)
        if name not in mapping:
            raise RenderError(f"unknown placeholder ${{{name}}}")
        return mapping[name]
    return PLACEHOLDER.sub(repl, template)


def _field_template(name: str, checks_dir: Path) -> str:
    return (checks_dir / f"{name}.field.sql").read_text(encoding="utf-8").strip()


def _blocks(name: str, limits: dict, checks_dir: Path) -> str:
    """One VALUES row per (event type, field), from the check's sub-template."""
    template = _field_template(name, checks_dir)
    parts: list[str] = []
    for event_type, spec in sorted((limits.get("event_types") or {}).items()):
        if name in ("schema", "completeness"):
            fields = list(spec.get("required") or [])
            numeric = set((spec.get("numeric") or {}).keys())
            if name == "schema":
                # every numeric field is also type-checked, required or not
                fields = sorted(set(fields) | numeric)
            overrides = spec.get("null_rate_limits") or {}
            for field in fields:
                mapping = {
                    "event_type": _check("event_type", event_type),
                    "field": _check("field", field),
                    "is_numeric": "TRUE" if field in numeric else "FALSE",
                    "null_rate_limit": _num(overrides.get(field, limits["null_rate_limit"])),
                }
                parts.append(_sub(template, mapping))
        elif name == "distribution":
            for field, meta in sorted((spec.get("numeric") or {}).items()):
                mapping = {
                    "event_type": _check("event_type", event_type),
                    "field": _check("field", field),
                    "unit": re.sub(r"[^A-Za-z0-9_/%]", "", str(meta.get("unit"))),
                }
                parts.append(_sub(template, mapping))
    if not parts:
        raise RenderError(f"{name}: no event types with fields in limits.yaml")
    return ",\n    ".join(parts)


def base_mapping(ctx: dict, limits: dict, tables: dict) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for key in TABLE_KEYS:
        mapping[key] = _check("table", tables[key])
    mapping["batch_id"] = _check("batch_id", ctx["batch_id"])
    mapping["source"] = _check("source", ctx["source"])
    mapping["dt"] = _check("dt", ctx["dt"])
    for key in ("landed_at", "occurred_min", "occurred_max"):
        mapping[key] = _check("timestamp", ctx[key])
    for key in LIMIT_KEYS:
        mapping[key] = _num(limits[key])
    return mapping


def render_check(name: str, ctx: dict, limits: dict, tables: dict, checks_dir: Path | None = None) -> str:
    if name not in CHECK_NAMES:
        raise RenderError(f"unknown check {name!r}")
    checks_dir = checks_dir or CHECKS_DIR
    template = (checks_dir / f"{name}.sql").read_text(encoding="utf-8")
    mapping = base_mapping(ctx, limits, tables)
    if name in ("schema", "completeness", "distribution"):
        if name == "distribution":
            # Opt-in per source (median_jump_sources); without it the SQL is the plain robust z-score.
            opted_in = mapping["source"] in limits.get("median_jump_sources", [])
            mapping["jump_column"] = mapping["jump_condition"] = ""
            mapping["median_input"] = "v"
            if opted_in:
                mapping["median_input"] = "NULLIF(v, CAST(0 AS DOUBLE))"
                factor = _num(limits.get("median_jump_factor", 10))
                mapping["jump_column"] = (f",\n           (abs(c.bmed) >= {factor} * abs(h.hmed)"
                                          f" OR abs(h.hmed) >= {factor} * abs(c.bmed)) AS jumped")
                mapping["jump_condition"] = " AND jumped"
        mapping[f"{name}_blocks"] = _blocks(name, limits, checks_dir)
    return _sub(template, mapping).strip() + "\n"


def render_all(ctx: dict, limits: dict, tables: dict, checks_dir: Path | None = None) -> dict[str, str]:
    return {name: render_check(name, ctx, limits, tables, checks_dir) for name in CHECK_NAMES}
