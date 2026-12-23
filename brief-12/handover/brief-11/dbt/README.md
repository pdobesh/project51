# dbt handover from Brief 12 (destination `brief-11/dbt/`)

Brief 11 owns the one dbt project. These files are what Brief 12 needs in it, written against
Brief 11's conventions (`brief-11/PLAN.md`, A4): engine-specific SQL only under `macros/xdb/`,
driven by `var('xdb_engine', target.type)`; every model under `stg_events` calls the macro
`stg_events()` instead of `ref('stg_events')`.

| File | Destination | Note |
|---|---|---|
| `macros/stg_events.sql` | `brief-11/dbt/macros/stg_events.sql` | the macro with the `stg_events_external` switch; Brief 11's version without the switch is replaced by this one |
| `macros/xdb/xdb_percentile.sql` | `brief-11/dbt/macros/xdb/` | `approx_percentile` on Athena, `quantile_cont` on DuckDB |
| `models/sources/rl_ops.yml` | `brief-11/dbt/models/sources/` (or where Brief 11 keeps sources) | sources `rl_ops.ops_batches`, `rl_ops.ops_dq_results`, `rl_ops.ops_quarantine` and `rl_stg.stg_events` (the external one), with the DuckDB fixture locations |
| `models/marts/mart_ingest_lag.sql`, `.yml` | `brief-11/dbt/models/marts/` | the lag mart, its tests and a unit test |
| `../fixtures/ops/ops_batches.ndjson` | `brief-11/fixtures/ops/` | a status log of seven batches for the DuckDB target |
| `../fixtures/ops/ops_dq_results.ndjson` | `brief-11/fixtures/ops/` | check results of the same batches; one of them is late (warning `late_rows`) |

## `dbt_project.yml` additions

```yaml
vars:
  # Brief 12 (PLAN.md D4). false: dbt builds stg_events itself (DuckDB, and Athena until the
  # pipeline is the only writer). true: models read rl_stg.stg_events as a source and the
  # stg_events model is disabled. Set only in the Athena deploy invocation:
  #   dbt build --target athena --vars '{stg_events_external: true}'
  stg_events_external: false
```

The `stg_events` model gets, in its config block, `enabled = not var('stg_events_external', false)`
so that with the switch on dbt neither builds nor merges into the table the pipeline writes.

## How it was checked (offline)

`brief-12/tests/test_dbt_handover.py` assembles a throwaway dbt project from these files plus a
stub `stg_events` model, then runs with dbt-duckdb:

1. `dbt build --target duckdb`: the mart builds over the fixture, its tests and the unit test
   pass, and `stg_events()` resolves to the `ref`.
2. `dbt compile --vars '{stg_events_external: true}'`: `stg_events()` resolves to the source and
   the `stg_events` model is disabled.
3. `dbt compile --vars '{xdb_engine: athena}'`: the compiled mart parses as Trino (sqlglot) and
   contains `approx_percentile`.

The Athena side (Glue types, `approx_percentile` precision) is checked in Brief 11's `dbt-pr.yml`
once the files are in place.

## Time zones

`ops_batches` timestamps are UTC without zone (Iceberg `timestamp`). The mart casts them to
`timestamp` so the DuckDB fixture (ISO strings) and Athena agree; `date_diff('second', ...)` has
the same signature and direction on both engines, so it needs no `xdb` macro.
