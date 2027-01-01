# Changelog of the data contracts of Brief 12

## 1.0.0 (deployed on 2026-12-31)

- **`rl_stg.stg_events` changes its writer.** After step 4 of the [owner's runbook](../docs/runbooks/owner.md) the state machine
  `rl-data-ingest` writes the table with `MERGE`, and dbt declares it as a source (`stg_events_external: true`). The DuckDB target
  keeps the model. Columns do not change.
- A batch that dbt loaded before that step has no row in `rl_ops.ops_batches` and cannot be removed by `rl-data-unpublish`.
- First contracts of the published tables under `odcs/`.
