# dbt handover from Brief 14 (destination `brief-11/dbt/`)

Brief 11 owns the one dbt project. These files build the database `rl_serve`: five small tables, the only data
the metric tool of Brief 14 can read. A serving table holds only what an agent may see: no free text, no hash,
no path.

The files follow Brief 11's conventions: SQL that differs between the engines only under `macros/xdb/`, driven
by `var('xdb_engine', target.type)`, and the macro `stg_events()` instead of `ref('stg_events')`.

**Taken over on 2026-12-23.** The copy in `brief-11/dbt/` is the one that counts; the files here are only the record
of the handover, and the tests of Brief 14 read Brief 11's copy. One difference is intended: `serve_partitions` lies in `macros/xdb/`. `srv_gate_summary` leaves out synthetic
evaluations in both copies, so it is empty until Brief 10 has a live result.

Short names used below, all in the root of the repository:

| Name | File |
|---|---|
| interfaces | `data-interfaces-v1.md` |
| stack reference | `reference-data-stack.md` |
| semantic file | `brief-14/semantic/rl_semantic.yaml` |

## 1. Files

| File | Destination | Note |
|---|---|---|
| `macros/xdb/xdb_json_text.sql` | `brief-11/dbt/macros/xdb/` | one field of a JSON text as text. If Brief 11 has such a macro already, use that one in `stg_data_drill_runs` and drop this file. |
| `macros/serve_partitions.sql` | `brief-11/dbt/macros/` | **Do not copy again:** Brief 11 has it in `macros/xdb/xdb_partitions.sql`, and a second copy would define the macro twice. It returns the partitions on the target `athena` and nothing elsewhere. It is a config value, not SQL, and reads `target.type`, not `xdb_engine`: dbt-duckdb warns about the setting. |
| `macros/test_exactly_these_columns.sql` | `brief-11/dbt/macros/` | generic data test: the built table has the listed columns and no other |
| `models/staging/stg_data_drill_runs.sql`, `.yml` | `brief-11/dbt/models/staging/` | the events `data_drill_run` of Brief 12, typed; tests and a unit test. No materialization is set, so it takes the default of the folder. |
| `models/serve/srv_drill_runs.sql` | `brief-11/dbt/models/serve/` | one row per real run of a platform drill |
| `models/serve/srv_gate_summary.sql` | `brief-11/dbt/models/serve/` | one row per evaluation, configuration and split |
| `models/serve/srv_ingest_lag.sql` | `brief-11/dbt/models/serve/` | one row per published batch |
| `models/serve/srv_data_drills.sql` | `brief-11/dbt/models/serve/` | one row per run of a data drill |
| `models/serve/srv_tool_calls.sql` | `brief-11/dbt/models/serve/` | one row per executed tool call; the one large table, tag `volume` |
| `models/serve/serve.yml` | `brief-11/dbt/models/serve/` | the tests of the five tables and one unit test for each |
| `macros/test_a_plain_name.sql` | `brief-11/dbt/macros/` | data test: a value of an open list is a plain name, not text |
| `tests/mart_gate_summary_cost_is_per_split.sql` | the `test-paths` folder | data test on Brief 11's mart: the costs of `dev` and `held-out` add up to the cost of `all`. With the total on every row, a metric would count it twice. |
| `README.md` | not moved | this page |

dbt cannot parse a project in which a `ref` or a `source` points to nothing. So a model moves only when
everything in section 2 that it reads is in the project, together with its entries in `serve.yml`. The sources
of `rl_ops` come with Brief 12's `rl_ops.yml` (`brief-12/handover/brief-11/dbt/`), which goes first.

## 2. What the models expect from others

| Model | Reads | Columns |
|---|---|---|
| `stg_data_drill_runs` | `stg_events()` | `event_id`, `schema_version`, `event_type`, `occurred_at`, `synthetic`, `payload` |
| | fields of `payload` | `drill_class`, `final_status`, `stage_as_expected`, `detection_seconds`, `bad_rows_published`, `label_correct` |
| `srv_data_drills` | `ref('stg_data_drill_runs')` | `synthetic`, `occurred_at`, `drill_class`, `final_status`, `stage_as_expected`, `detection_seconds`, `bad_rows_published`, `label_correct` |
| `srv_drill_runs` | `ref('fct_drill_runs')` | `occurred_at`, `drill`, `fresh_node`, `detection_seconds`, `recovery_seconds`, `detection_limit_seconds`, `detection_within_limit`, `synthetic` |
| `srv_gate_summary` | `ref('mart_gate_summary')` | `run_label`, `config_hash`, `config`, `task_split`, `tasks`, `tasks_correct_majority`, `tasks_correct_all`, `cost_usd` |
| | `ref('fct_eval_results')` | `run_label`, `config_hash`, `aa_rerun`, `synthetic`, `occurred_at` |
| `srv_ingest_lag` | `source('rl_ops', 'ops_batches')` | `batch_id`, `source`, `status`, `rows_inserted`, `landed_at`, `published_at`, `recorded_at` |
| | `source('rl_ops', 'ops_dq_results')` | `batch_id`, `check_name`, `metric_name`, `severity` |
| `srv_tool_calls` | `ref('fct_tool_calls')` | `occurred_at`, `gen_ai_tool_name`, `status`, `duration_ms`, `synthetic` |

Where each one is promised, and what was only assumed at the handover (section 3 says what became of it):

| Input | Promised in | Only assumed |
|---|---|---|
| `stg_events` | interfaces, section 7: all columns of `rl_raw.events`, with `occurred_at` as a UTC timestamp | nothing in the interfaces; see point 1 of section 3 |
| payload of `data_drill_run` | `brief-12/handover/brief-11/contracts/data_drill_run-v1.schema.json`, a proposal | that it goes to `contracts/` as version 1. Any other `schema_version` stops the build. |
| `fct_drill_runs` | interfaces, section 4: the fields of the event `drill_run` | that the table uses the same names, and has `occurred_at` and `synthetic` of the envelope |
| `fct_eval_results` | interfaces, section 5: the fields of `eval_result`; A/A reruns stay in this table (8.1) | the same |
| `fct_tool_calls` | interfaces, section 6.2: the fields of `tool_call` | the same |
| `mart_gate_summary` | interfaces, section 8.1: one row per suite, `config` and `task_split`; the terms `tasks`, `tasks_correct_all`, `tasks_correct_majority`, `cost_usd` | that the terms are the column names, and that `run_label` and `config_hash` are columns. 8.1 says only that the two identify a suite. Also that `cost_usd` is the cost of that split, not of the whole suite; the test in `tests/` checks it. |
| `ops_batches`, `ops_dq_results` | `brief-12/ops/migrations/0001_ops_tables.sql`; the values `timeliness`, `late_rows` and `warn` in `brief-12/checks/timeliness.sql` | nothing |

If a name turns out different, change it in the model and in the `given` part of its unit test. The output
columns stay: the semantic file and the contracts in `brief-14/contracts/serve/` depend on them.

`mart_gate_summary` has no date. `srv_gate_summary` therefore joins the trials in `fct_eval_results`, which all
carry the time of their results file, and takes the day from there. If the mart carried that time itself, the
join and the second input could go.

**Lists of values.** `serve.yml` has the lists of the semantic file.

- `config`, `split` and `fault_class` are closed in the interfaces too. Another value stops the build.
- `drill`, `source` and `tool` are open there, and new values are planned: the drills `disk-full-visible` and
  `health-check-fail`, the source `kb_index` of Brief 13. Such a value only warns, as long as it is a plain name (`a_plain_name`:
  up to 64 of a-z, 0-9, `_`, `-`); a sentence or a path stops the build. It is counted and shows up in an
  answer, but nobody can filter by it until Brief 14 adds it to the semantic file and to `serve.yml`.

## 3. Settled on 2026-12-24

| # | Point | How it was settled |
|---|---|---|
| 1 | `stg_events` has to carry `synthetic` and `schema_version`. | Brief 11's model has both, as the pipeline of Brief 12 does. |
| 2 | The pull request role has to read `rl_ops`. | `rl-data-ci-pr` reads `ops_batches` and `ops_dq_results`. A first pull request without a manifest still leaves the serving models out (`brief-11/ci/dbt_pr.sh`). |
| 3 | The contract of `data_drill_run`. | Brief 11 took it over unchanged as version 1. |
| 4 | The column names in section 2 that were only assumed. | `brief-14/handover/tests/test_real_project.py` builds the models on the real ones. |

Not settled by an offline build: that all this also holds on Athena.

## 4. Additions to `dbt_project.yml`

```yaml
models:
  <project name>:
    serve:
      # production only, see below for pull requests
      +schema: rl_serve
      +s3_data_dir: "s3://<lake bucket>/serve/"
```

- **Location.** The other models are written under `tables/` of the lake bucket. These must go under `serve/`:
  the policies of Brief 14 cover only that prefix. `rl-data-ci-dbt` gets its write rights for `rl_serve` there,
  and the metric tool can read nothing else. With the project's naming `schema_table_unique` a table is at
  `serve/rl_serve/<table>/<uuid>/`.
- **Bucket name.** It holds the account ID, so it must not be written in this file. Take it from where the
  project takes it for `tables/`.
- **Schema.** `rl_serve` has to be the exact database name, as for the other databases of the project.
- **Table type.** `table_type: iceberg` comes from the project default (stack reference, 2.3) and is not
  repeated in the models.
- **Pull requests.** There both settings must follow the rules for `rl_pr_<n>`: the database `rl_pr_<n>` and the
  prefix `pr/<n>/`. The role `rl-data-ci-pr` may write nothing else, so a fixed `serve/` would fail.
- **Never set `s3_tmp_table_dir`** for these models. dbt-athena would write helper tables outside `serve/`, where
  the role may not write.
- **Time zone.** On DuckDB the profile needs the setting `TimeZone: UTC`. Otherwise a time with a `Z` in a fixture
  becomes a local time, and an event shortly before midnight moves to the next day.
- **Tag `volume`.** `srv_tool_calls` has it and stays out of pull request builds: `--exclude tag:volume` in
  `dbt-pr.yml`. The tag is new, and `brief-11/PLAN.md` has no rule for it yet.

## 5. Steps in `dbt-deploy.yml`

The stack `14-serve` has to be applied before the first build: it creates the database `rl_serve` and the
parameter with the release. Then, in this order, all with the role `rl-data-ci-dbt`:

| # | Step | Runs in |
|---|---|---|
| 1 | `python -m tools.serve_release begin` | `brief-14/` |
| 2 | `dbt build`, its tests included | the dbt project |
| 3 | `python -m tools.serve_release finish --release-id <release_id of rl_ops.ops_releases>` | `brief-14/` |

- `begin` closes the metric tool and `finish` opens it again. dbt replaces the tables one after the other;
  without the two steps an answer could carry a release that does not match its rows.
- After a failed build, do not run `finish`. The tool stays closed until the next good build.
- `begin` waits 70 seconds before it returns: the function of the tool caches the release for 10 seconds, and a
  call that is already running can take 60 (`run_sql`).
- The steps need boto3, PyYAML, jsonschema and sqlglot in the Python that runs them.
- Unit tests stay out of the deployment (`--exclude-resource-type unit_test`): they are written for DuckDB. With
  `stg_events_external: true` dbt cannot even find the input `ref('stg_events')`, so the one unit test that uses it
  switches itself off then.
- `ops_releases` is written by a step of its own after a successful build (stack reference, 4.3). `finish` needs
  its `release_id`, so it comes after that step.
- The metric tool accepts a release ID of 1 to 64 characters: letters, digits and `_ . : -`, the first one a
  letter or a digit.
- Every job that builds models of the folder `serve` needs the same steps. That includes the rebuild after an
  `unpublish`, if it builds them.

## 6. How it was checked (offline)

`brief-14/handover/tests/test_dbt_serve.py` assembles a throwaway dbt project from these files and stand-ins for
Brief 11's models (`handover/tests/dbt_stub/`). Then it runs dbt four times with dbt-duckdb and checks:

1. `dbt build`: all models, data tests and unit tests pass, without a warning.
2. The built tables have exactly the columns and types of the semantic file, and every metric of that file runs
   on them.
3. The column lists and accepted values in `serve.yml` are the ones of the semantic file.
4. `dbt compile --vars '{xdb_engine: athena}'`: every compiled model parses in the Athena dialect of sqlglot,
   and the JSON fields are read with `json_extract_scalar`.
5. `dbt build --vars '{stg_events_external: true}'`: the same with `stg_events` as a source.
6. A changed copy does not build: a hash in `srv_drill_runs` fails `exactly_these_columns`, and a null `synthetic`
   fails its `not_null` test. An unknown drill in the same copy only warns.

Run it before the move, in `brief-14/` with `requirements-ci.txt` installed:

```bash
python -m pytest handover/tests
```

What it does not show:

- **Athena itself.** Nothing has run there. A parsed query proves the syntax, not the behaviour.
- **The partitions.** On DuckDB `serve_partitions` returns nothing, so `day(run_date)` and the others are never
  used, not even in the compiled Athena text.
- **The casts of JSON text** to boolean, double and bigint in `stg_data_drill_runs`, on Athena.
- **The exact text of `payload`.** How Athena returns a nested object in a text column is open (interfaces,
  section 11). If it writes a whole number as `0.0`, the cast to bigint is the first place to look.
- **The names in section 2.** The stand-ins use the names the models expect, so a wrong assumption does not
  show.
- **The tests on Athena.** The data tests and unit tests run on DuckDB only.
- **The second build.** Only then does dbt-athena rename the new table and drop the old one. Build twice before the
  first real use; if the rename is refused half way, the table is gone until the next build, and the tool is closed.
- **More than 100 partitions in one build.** dbt-athena then writes in batches. In `srv_tool_calls`, which is
  partitioned by the boolean `synthetic`, that path stops with `Unsupported column type: boolean`; it matters only once
  the table has more than about 95 synthetic days.

## 7. Differences on purpose

| Table | Difference | Why |
|---|---|---|
| `srv_ingest_lag` | `published_date` is the day of publication. `mart_ingest_lag` counts a batch on the day it landed. | The table answers what was published on a day. A batch that lands before midnight can have another day in the mart. |
| `srv_ingest_lag` | `lag_seconds` has milliseconds; the mart takes whole seconds. | The two can differ by a fraction of a second. |
| `srv_ingest_lag` | `late` comes from the warning `late_rows` of the timeliness check in `ops_dq_results`, not from `ops_batches.label`. | The label is set for quarantined batches only. A late batch that was published has none. |
| `srv_ingest_lag` | `row_count` is `rows_inserted`, the rows the batch added, not the size of the batch. | The same events arrive in a new batch when a source pin moves. That batch is published with 0 new rows, and a sum of sizes would count the events twice. A batch that ended in `error` after its merge is in neither table, although its rows are public. |
| `srv_data_drills` | The class `bad_publish` is left out. | It publishes bad rows on purpose, to practise the correction. |
| `srv_data_drills` | Aborted runs are left out. | They have no verdict. |
| `srv_tool_calls` | Each synthetic call is there 27 times, with other durations; a real call once. | The owner decided on 2026-12-24 on about 20 million rows, so that one query can pass the scan limit of 100 MB (`brief-14/PLAN.md`, section 12). `fct_tool_calls` keeps one row per event. |
