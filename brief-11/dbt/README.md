# The dbt project of Briefs 11 to 15

Raw events become typed staging views, core tables, marts and the serving tables of Brief 14. The project has two
targets: `duckdb` (fixtures, no AWS) and `athena` (the lake; only the owner and the pipeline run it).

| Folder | Database | What |
|---|---|---|
| `models/staging` | `rl_stg` | `stg_events` (Iceberg table, every event once) and one view per event type, except `synthetic_note`; on Athena `stg_agent_runs`, `stg_drill_runs` and `stg_eval_results` are tables, because a view there cannot have a computed time |
| `models/core` | `rl_core` | `fct_*`, `dim_task`, `dim_config`; the seed `case_map` |
| `models/marts` | `rl_mart` | `mart_gate_summary`, `mart_drill_slo`, `mart_ingest_lag` (Brief 12), `mart_kb_releases` (Brief 13) |
| `models/serve` | `rl_serve` | the tables of the metric tool (Brief 14) |
| `models/ops` | `rl_ops` | `ops_releases`; the other tables there belong to Briefs 12 and 15 |

## Rules

- SQL that differs between DuckDB and Athena is only in `macros/xdb/`. `tests/test_dbt_project.py` checks it.
- Models read events through the macro `stg_events()`, never through `ref('stg_events')`.
- A loaded event is final. A second load of the same file, or the same event in a new batch, changes nothing.
- A raw row without `event_id` (a broken line) is left out. The test `raw_row_without_event_id` warns with the number.
- Core tables have a closed list of columns in `core.yml` and hold no text of a prompt or an answer.
- Every core and mart model has an enforced contract (`data_type` only).
- `synthetic` is a column of both marts of Brief 11. Generated and real rows are never in one row; filter on it.
  Only `srv_tool_calls` passes synthetic rows on to the metric tool, marked.

## Run it offline

Linux, `requirements-ci.txt` installed, from `brief-11/dbt/`:

```bash
export DBT_PROFILES_DIR=. DBT_TARGET_PATH=../build/dbt-target DBT_LOG_PATH=../build/dbt-logs
dbt build --target duckdb                 # models, data tests, unit tests over ../fixtures/raw
python ../tools/check_athena_sql.py       # the same models parse as Athena SQL
```

The database is `build/dbt.duckdb`; another path goes into `RL_DUCKDB_PATH`. The DuckDB paths are relative, so run
dbt from this folder.

`../ci/offline.sh` also writes the dbt docs as one static page, `build/dbt-docs/static_index.html`.

## Run it on Athena

Environment: `RL_LAKE_BUCKET`, `RL_RESULTS_BUCKET`, and for a pull request `RL_RESULTS_PREFIX=ci` and
`RL_ATHENA_WORKGROUP=rl-data-ci` (defaults: `etl` and `rl-data-etl`). Compiled SQL holds bucket names with the account
ID: never publish `target/` or `logs/`.

| Case | Arguments after `dbt build --target athena` |
|---|---|
| Production | `--exclude-resource-type unit_test` |
| Production before Briefs 12 and 14 are there | the same and `--exclude source:rl_ops+ path:models/serve tag:release` |
| Pull request with a manifest | `--exclude-resource-type unit_test --select state:modified+ --exclude tag:volume tag:release --defer --favor-state --state <folder>` and `scratch_schema` only; also `source:rl_ops+` while `rl_ops.ops_batches` does not exist |
| First pull request, no manifest | `--exclude-resource-type unit_test --exclude source:rl_ops+ path:models/serve tag:release` and the variables below |

Variables of a first pull request build: `{scratch_schema: rl_pr_<n>, raw_schema: rl_pr_<n>, raw_table: events,
stg_events_external: false}`; the raw events are then the committed fixtures. With `scratch_schema`, every model that is built
goes to `rl_pr_<n>` and below `pr/<n>/` of the lake bucket. The commands are in `../ci/dbt_pr.sh`.

**Any `--select` or `--exclude` switches off the default selector, so add `tag:release` to the exclusions.** A build that
forgets it stops at `ops_releases` with a message; it never writes a wrong row.

## The release record

After a successful production build, as a step of its own:

```bash
dbt build --target athena --select ops_releases --vars '{release_id: "<id>", release_invocation_id: "<uuid>",
  release_commit: "<40 hex>", release_started_at: "2026-12-23T10:00:00.000Z", release_finished_at: "2026-12-23T10:04:30.500Z"}'
```

- `release_id` comes from the workflow and holds the number of the attempt. Brief 14's `serve_release finish` gets the
  same value. The model never computes it; a missing variable stops the run.
- `release_invocation_id` is `metadata.invocation_id` in `run_results.json` of the build, not of this run.
- The two times are the start and the end of `dbt build`, UTC, with milliseconds.

## A corrected batch

A higher `revision` in `collectors/sources.yaml` gives a corrected file a new batch ID. The old object stays under
`incoming/`, and nothing in it says that it was replaced. So the replaced batches are listed by hand, in the variable
`replaced_batches` of `dbt_project.yml`:

1. Raise `revision`, run the collector, note the old batch IDs (the folders `batch=` of the revision before).
2. If the correction only adds missing events, load the new files and build. Nothing else is needed.
3. If it changes an event that is loaded, the test `raw_event_has_one_content` fails after the load. Add the old batch IDs to the
   list in a pull request. The owner approves it, because loaded events are final (`data-interfaces-v1.md`, I3).
4. Rebuild: `dbt build --target athena --full-refresh --select stg_events+ --exclude tag:release`.

The list takes effect only in step 4: a normal build never removes a row. Keep the entries for ever, or the next full
rebuild brings the old rows back. Once Brief 12's pipeline writes `stg_events` (`stg_events_external: true`), dbt cannot
rebuild it: then `rl-data-unpublish` removes the old batch.

After that switch (agreed with Brief 12):

1. Remove the old batch with `rl-data-unpublish` first, then upload the corrected one. The other way round its
   uniqueness check stops the corrected batch, because the same `event_id` is there with another `content_sha256`.
2. `rl-data-unpublish` removes only batches that Brief 12's pipeline published. It refuses one that dbt loaded before
   the switch (`NotRemovable`). So finish all corrections of those batches with `replaced_batches` **before** the
   switch. For a later one there is no procedure yet.

## Changed against the hand-over of Briefs 12 and 14

| File | Change | Why |
|---|---|---|
| `mart_ingest_lag.sql` | the two times go through `xdb_timestamp()` | `cast(... as timestamp)` has 3 decimals on Athena, and Iceberg takes only 6 |
| `xdb_percentile.sql` | exact on Athena too | `approx_percentile` would make the parity test fail |
| `srv_gate_summary.sql`, its unit test | `and not s.synthetic` | the mart has rows of generated evaluations, marked |
| `rl_ops.yml` | fixtures in `dbt/fixtures/ops/`; schema from the variable `ops_schema` | parity test |
| `serve_partitions` | moved into `macros/xdb/` | it depends on the engine |
