# Handover: files Brief 12 needs in Brief 11's dbt project

Brief 11 owns the shared files of the repository (owner's decision, 2026-12-23; `brief-11/PLAN.md`,
10.3 and 10.4). Most of what Brief 12 hands in stays in its own folder and is read from there:

| What | Where |
|---|---|
| Roles and role extensions | `bootstrap/roles.yaml`, `bootstrap/policies/` |
| The CI job `brief-12` | `ci/offline.sh`, `requirements-ci.txt` |
| Calls for the shared probe | `probe.yaml` |
| The stack `12-ingest` | `infra/12-ingest/` |
| Tables and views in `rl_ops` | `ops/migrations/`, run by `tools/migrate.py` |

Only the dbt files and two contracts have to move, because Brief 11's tools read its own folders. They wait here under
their destination path, and Brief 11 takes them over when `brief-11/dbt/` exists.

| Here | Destination | What it is |
|---|---|---|
| `brief-11/dbt/` | `brief-11/dbt/` | taken over on 2026-12-23; Brief 11's copy, with its changes, is the valid one: the macro `stg_events()` with the switch `stg_events_external`, `mart_ingest_lag`, the `rl_ops` sources, the percentile macro. Details in its `README.md`. |
| `brief-11/contracts/*.schema.json` | `brief-11/contracts/` | proposed payload contracts: `data_drill_run` (results of the drills) and `synthetic_note` (free text, only in the source `synthetic_drills`). Brief 11 decides on the form and adds the envelope. |
| `brief-11/fixtures/ops/ops_batches.ndjson` | `brief-11/fixtures/ops/` | a status log of seven batches for the DuckDB target |
| `brief-11/fixtures/ops/ops_dq_results.ndjson` | `brief-11/fixtures/ops/` | check results of the same batches; one of them is late (warning `late_rows`) |
| `brief-11/change-feed/` | Brief 11 decides | proposal: a dimension `dim_drill` delivered as changes (change data capture, micro-batch) with a dbt snapshot. No producer exists. Its `README.md` lists the open decisions. |

`tests/test_change_feed.py` does the same for the change feed. `tests/test_dbt_handover.py` builds these copies in a throwaway dbt project, so they are checked before
they move.
