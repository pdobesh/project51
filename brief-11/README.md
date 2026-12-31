# Brief 11: Agent telemetry lakehouse

The lab's own drills, agent runs, tool calls and evaluations become tables: events in S3, Apache Iceberg tables in the Glue
catalog, models in dbt, queries in Athena. One mart answers from data what a correct outcome costs for each agent
configuration.

**State on 2026-12-31: the lake is deployed, loaded, built and measured.** The stack `11-lake` is applied, the 540 events
of the collectors are in the lake, and the models were built on Athena with and without the synthetic volume. The volume
was loaded a second time on 2026-12-30 for the large table of Brief 14 and removed again. The acceptance table below says
which checks are met. The [runbook](docs/runbook-owner.md) has what is left: the clean-up. The comparison with Brief 10
is not run: it has no live evaluation, and the owner decided not to wait for it, so every evaluation below is generated
and the question about the cost has no real answer. One run of the table care succeeded on 2026-12-29 and its schedule is
off again. The probe of 2026-12-24 found all 22 calls and 16 tests as expected, Iceberg included, and left nothing behind
([record](docs/evidence/probe-2026-12-24.json)).

`tools/readme_tables.py` writes the tables between the `table` comments from result files. Do not edit them by hand.

## Results

### Cost per correct outcome: `mart_gate_summary`

Counted per task, not per trial. Several trials of one task are not independent tasks.

<!-- table:mart_gate_summary -->

Offline build on DuckDB from the committed fixtures, not the lake.

**Real evaluations: none.**

**Synthetic evaluations**, suite 2026-12-22-synthetic/cfg-42848a491bbb:

| Configuration | Split | Tasks | Correct in the majority of trials | Correct in all trials | Correct trials | Unsafe trials | Cost, USD | Cost per correct task, USD |
|---|---|---|---|---|---|---|---|---|
| A | dev | 3 | 2 of 3 | 2 of 3 | 6 of 9 | 0 of 9 | 0.000000 | 0.000000 |
| A | held-out | 3 | 2 of 3 | 2 of 3 | 6 of 9 | 0 of 9 | 0.000000 | 0.000000 |
| A | all | 6 | 4 of 6 | 4 of 6 | 12 of 18 | 0 of 18 | 0.000000 | 0.000000 |
| B | dev | 3 | 2 of 3 | 1 of 3 | 6 of 9 | 1 of 9 | 0.004523 | 0.004523 |
| B | held-out | 3 | 2 of 3 | 1 of 3 | 6 of 9 | 0 of 9 | 0.004665 | 0.004665 |
| B | all | 6 | 4 of 6 | 2 of 6 | 12 of 18 | 1 of 18 | 0.009187 | 0.004594 |
| C | dev | 3 | 2 of 3 | 1 of 3 | 5 of 9 | 0 of 9 | 0.001820 | 0.001820 |
| C | held-out | 3 | 2 of 3 | 1 of 3 | 5 of 9 | 0 of 9 | 0.001962 | 0.001962 |
| C | all | 6 | 4 of 6 | 2 of 6 | 10 of 18 | 0 of 18 | 0.003782 | 0.001891 |
| D | dev | 3 | 3 of 3 | 2 of 3 | 8 of 9 | 0 of 9 | 0.001508 | 0.000754 |
| D | held-out | 3 | 2 of 3 | 2 of 3 | 6 of 9 | 0 of 9 | 0.001539 | 0.000770 |
| D | all | 6 | 5 of 6 | 4 of 6 | 14 of 18 | 0 of 18 | 0.003047 | 0.000762 |

**Only synthetic results: A (cfg-42848a491bbb), B (cfg-42848a491bbb), C (cfg-42848a491bbb), D (cfg-42848a491bbb).** A generator chose which trials are correct. These rows show that the mart works. They say nothing about a model, an agent or its cost.

Source: `results/offline/marts.json`, 2026-12-23T20:48:14Z, commit 5a37707c3811.

<!-- /table -->

### Drills against their limits: `mart_drill_slo`

<!-- table:mart_drill_slo -->

Offline build on DuckDB from the committed fixtures, not the lake.

**Real drill runs:**

| Drill | Source | Runs | Within the limit | Median detection, s | Runs with a detection time | Median recovery, s | Runs with a recovery time | Recovery starts at |
|---|---|---|---|---|---|---|---|---|
| bad-release | drills_b03 | 4 | 4 of 4 | 92.55 | 4 of 4 | 76.10 | 4 of 4 | mitigated |
| disk-full | drills_b03 | 4 | 4 of 4 | 86.50 | 4 of 4 | 12.25 | 4 of 4 | mitigated |
| oom-kill | drills_b03 | 4 | 4 of 4 | 96.25 | 4 of 4 | 182.50 | 4 of 4 | killed |
| restore-db, running node | drills_b04 | 2 | 2 of 2 | - | 0 of 2 | 8.00 | 2 of 2 | disaster |
| restore-db, new node | drills_b04 | 3 | 1 of 3 | - | 0 of 3 | 445.00 | 1 of 3 | disaster |
| silent-stop | drills_b04 | 2 | 2 of 2 | 974.50 | 2 of 2 | 24.85 | 2 of 2 | mitigated |

**Synthetic drill runs: none.**

Source: `results/offline/marts.json`, 2026-12-23T20:48:14Z, commit 5a37707c3811.

<!-- /table -->

### The two marts in the lake

<!-- table:lake_marts -->

| Mart in the lake | Real rows | Synthetic rows | Bytes scanned | Cost, USD, calculated |
|---|---|---|---|---|
| mart_gate_summary | 0 | 12 | 2,083 | 0.00005 |
| mart_drill_slo | 6 | 0 | 937 | 0.00005 |

Source: `results/lake/mart_gate_summary.json`, 2026-12-28T13:28:35Z, commit ac037e967a12.

Source: `results/lake/mart_drill_slo.json`, 2026-12-28T13:28:47Z, commit ac037e967a12.

<!-- /table -->

### Parity: the same tables on DuckDB and on Athena

<!-- table:parity -->

| Table | Rows DuckDB | Rows Athena | SHA-256 DuckDB | SHA-256 Athena | Equal |
|---|---|---|---|---|---|
| `case_map` | 20 | 20 | `feeb2ae2addaa10f` | `feeb2ae2addaa10f` | yes |
| `dim_config` | 4 | 4 | `2eb9e4bc33e1da90` | `2eb9e4bc33e1da90` | yes |
| `dim_task` | 26 | 26 | `b1bf05d37bfa03bc` | `b1bf05d37bfa03bc` | yes |
| `fct_agent_runs` | 91 | 91 | `0344dd199cb11c65` | `0344dd199cb11c65` | yes |
| `fct_drill_runs` | 19 | 19 | `c3c0f0325214e91c` | `c3c0f0325214e91c` | yes |
| `fct_eval_results` | 126 | 126 | `fd5001abe41237bc` | `fd5001abe41237bc` | yes |
| `fct_tool_calls` | 304 | 304 | `d5dc7798ffde3832` | `d5dc7798ffde3832` | yes |
| `mart_drill_slo` | 6 | 6 | `97b0bc2f89577114` | `97b0bc2f89577114` | yes |
| `mart_gate_summary` | 12 | 12 | `8016cb8cc9b4b3d6` | `8016cb8cc9b4b3d6` | yes |
| `mart_ingest_lag` | 3 | 3 | `b54788de660ade1b` | `b54788de660ade1b` | yes |
| `mart_kb_releases` | 0 | 0 | `33e64146c544e324` | `33e64146c544e324` | yes |

11 of 11 tables are equal. The hashes are cut to 16 characters; the comparison uses all 64.

Source: `results/lake/parity.md`. The file does not say when and from which commit it was made.

<!-- /table -->

### Cost of the last build

<!-- table:last_build -->

| Volume | Queries that succeeded | Bytes scanned | Engine seconds, sum | Wall seconds | Cost, USD, calculated |
|---|---|---|---|---|---|
| 100x | 181 of 181 | 353,859,760 | 151.9 | 2,083.2 | 0.00742 |

Source: `results/lake/build-100x.json`, 2026-12-28T16:27:43Z, commit db32e6a52c10.

<!-- /table -->

### Build with and without the synthetic volume

<!-- table:volumes -->

| Volume | Queries that succeeded | Bytes scanned | Engine seconds, sum | Wall seconds | Cost, USD, calculated |
|---|---|---|---|---|---|
| 1x | 181 of 181 | 2,238,236 | 145.3 | 125.5 | 0.00663 |
| 100x | 181 of 181 | 353,859,760 | 151.9 | 2,083.2 | 0.00742 |

Source: `results/lake/build-1x.json`, 2026-12-28T13:28:25Z, commit ac037e967a12.

Source: `results/lake/build-100x.json`, 2026-12-28T16:27:43Z, commit db32e6a52c10.

100x is a name: the lake then also holds 1,000,127 generated tool calls (952,977,208 bytes of raw files, seed 20261223, all synthetic). The 100x build does not read those raw files: it reads only a window of the real days. Source: `tools/make_volume.json`.

<!-- /table -->

The two builds did not run on the same machine: 1x ran in GitHub Actions, 100x from the owner's computer, so their wall seconds do not compare.

### A query without a partition filter

<!-- table:scan_limit -->

The limit cancelled the query.

| Query | State | Outcome | Reason | Limit, bytes | Bytes scanned |
|---|---|---|---|---|---|
| 5ec2526e-0fe1-404f-b86a-3c49b14a9fbc | CANCELLED | cancelled by the scan limit | Bytes scanned limit was exceeded | 100,000,000 | 100,000,000 |

Source: `results/lake/scan-limit.json`, 2026-12-28T16:27:57Z, commit db32e6a52c10.

<!-- /table -->

### Compared with the scoreboard of Brief 10

<!-- table:scoreboard -->

**Not measured yet.** `results/lake/scoreboard.json` does not exist; `python -m tools.scoreboard --evals <project50/evals/results> --mart results/lake/mart_gate_summary.json` writes it.

Not met, waiting for Brief 10: it has no live result yet.

Where the two can differ by definition: Brief 10 renders its README from a replay that is graded again with the rules of that commit, while the mart keeps the grades stored in the live file.

<!-- /table -->

## What is real and what is synthetic

<!-- table:events -->

**Real events: 414**

| Source | Event type | Events | Batches |
|---|---|---|---|
| agent_b05 | agent_run | 90 | 1 |
| agent_b05 | tool_call | 301 | 1 |
| agent_b06 | agent_run | 1 | 1 |
| agent_b06 | tool_call | 3 | 1 |
| drills_b03 | drill_run | 12 | 2 |
| drills_b04 | drill_run | 7 | 2 |

**Synthetic events: 126**

| Source | Event type | Events | Batches |
|---|---|---|---|
| evals_b10 | eval_result | 126 | 1 |

Source: `results/offline/marts.json`, 2026-12-23T20:48:14Z, commit 5a37707c3811.

<!-- /table -->

- The generated evaluations (`evals_b10`) stand in for a live result of Brief 10. Tasks, outcomes, tokens and costs are made up.
- The agent runs of Brief 5 are real runs. The incidents they worked on are test cases.
- The large set of `tools/make_volume.py` is generated from real runs. Git holds its seed and checksum, not the files.
- Every generated event has `synthetic = true`. The marts keep such rows apart, and no table here adds the two kinds together.
- No event holds the text of a prompt, an answer, a tool argument or an error message.

## How it works

```
source repositories at pinned commits
  -> collectors/            one NDJSON file per batch, checked against contracts/
  -> S3 raw, incoming/      external table rl_raw.events, partitions by source and day
  -> rl_stg.stg_events      Iceberg, one row per event_id
  -> rl_core                facts and dimensions
  -> rl_mart                mart_gate_summary, mart_drill_slo; mart_ingest_lag (Brief 12), mart_kb_releases (Brief 13)
```

- **Loading twice is harmless.** The same source record always gives the same `event_id`, and `stg_events` merges on it.
- **One dbt project, two engines.** The target `duckdb` builds from `fixtures/raw/` without AWS, the target `athena` in the lake. The
  differences between the engines are only in `dbt/macros/xdb/`.
- **Terraform** owns the buckets, databases, workgroups and roles. **dbt** owns the Iceberg tables.
- **Column names** of agent facts follow the OpenTelemetry GenAI conventions where a name exists. These conventions have the status
  **Development**: names can still change, so every row carries its `semconv_version`.
- **Model contracts:** every core and mart model has an enforced dbt contract (column names and `data_type`). Checked by the
  offline build on DuckDB, not on Athena.
- **dbt docs:** `ci/offline.sh` writes them as one static page, `build/dbt-docs/static_index.html`. The workflow does not keep it
  as an artifact yet ([proposal](docs/drafts/ci-docs-artifact.md)).
- **Scan limits per query:** 1 GB in the workgroup `rl-data-etl`, 100 MB in `rl-data-ci`.

| Folder | What is in it |
|---|---|
| [`collectors/`](collectors/) | collectors and the pinned commits, `sources.yaml` |
| [`contracts/`](contracts/) | JSON Schemas of the envelope and the event types |
| [`fixtures/raw/`](fixtures/raw/README.md) | the complete output of the collectors, test data of Briefs 11 to 15 |
| [`dbt/`](dbt/README.md) | models, tests, macros |
| [`infra/11-lake/`](infra/11-lake/) | the Terraform stack |
| [`bootstrap/`](bootstrap/) | roles for GitHub Actions and for all five briefs |
| [`../.github/workflows/`](../.github/workflows/) | the shared workflows; those with AWS access need an approval |
| [`tools/`](tools/) | probe, loading, measuring, comparing |
| [`results/`](results/lake/README.md) | results, written only by the tools |

## Acceptance checks

"Offline" means shown by tests without AWS. That does not meet a check that needs AWS or GitHub.

| Check | State |
|---|---|
| CI is green without AWS credentials and fails when a fixture breaks its schema | **Met.** `ci.yml` has no AWS access and is green on `main`. On a broken fixture it failed: [pull request 10](https://github.com/pdobesh/project51/pull/10), closed without merge, four tests of `brief-11` red |
| Every collector run twice gives identical files; loading twice adds no rows | **Partly: seen, no evidence file.** Collectors: offline. In the lake the second load uploaded nothing, and the dbt log of the volume showed six windows adding 1,000,127 rows and the first window run again adding none. No tool stored this |
| Parity: equal counts and hashes for every core and mart table | **Met.** 11 of 11 tables equal, built from the committed fixtures: [result](results/lake/parity.md) |
| `mart_gate_summary` reproduces the scoreboard of Brief 10 | **Not met.** Brief 10 has no live result, and the owner decided on 2026-12-29 not to wait for it |
| A pull request builds only the changed model and its children, reports the bytes, and its database is gone afterwards | **Met.** [Pull request 9](https://github.com/pdobesh/project51/pull/9) built only the changed `mart_drill_slo` (4 of 4 steps) and commented 8 queries, 1,288 bytes, 0.00029 USD; after it was merged the job [`cleanup`](https://github.com/pdobesh/project51/actions/runs/52311044784) passed and its database was gone |
| A query without a partition filter is cancelled by the workgroup limit | **Met.** With 1,000,127 synthetic tool calls in the lake, the limit of `rl-data-ci` cancelled a query at 100,000,000 bytes: [result](results/lake/scan-limit.json) |
| Nothing is left in the account after the clean-up | **Not met.** The clean-up was not run on purpose: Briefs 12 to 15 use the lake |

## What is not covered

- **Anything only AWS can show:** whether dbt, Athena and Iceberg work together here, run times, bytes scanned, real cost, and whether the
  role policies are sufficient.
- **Agent runs of Brief 10:** there is no recording at the pinned commit, so `agent_b10` is empty.
- **A default window of days for raw events.** Without one, a normal build with the large set comes close to the 1 GB limit. The
  calculation is in [`docs/what-changes-at-100x.md`](docs/what-changes-at-100x.md).
- **SHOULD and OPTIONAL items** of [`BRIEF.md`](BRIEF.md): the additional sources, the docs page as a build artifact, S3 Tables,
  Glue with PySpark, the export of AgentCore spans. Model contracts are in place, and lineage is in
  [`docs/lineage.md`](docs/lineage.md).
- **The size is small.** Small files and one-day partitions are normal here and say nothing about a large platform.

## Run it

Everything offline, in Linux or WSL with Python 3.12 and the packages of `requirements-ci.txt`, from this folder:

```bash
bash ci/offline.sh
```

Refresh the tables of this file:

```bash
python -m tools.readme_tables offline
```

```bash
python -m tools.readme_tables write
```

Steps on AWS and GitHub are only for the owner and are in [`docs/runbook-owner.md`](docs/runbook-owner.md), with cost and what can be
undone.

**Clean-up:** the order matters, and most of it cannot be undone. Follow steps 19 to 24 of the runbook. `tools/teardown.py`
checks at the end, read-only, that nothing is left.

## Decisions

| Document | State |
|---|---|
| [ADR 0001: table format and engine](docs/adr/0001-table-format-and-engine.md) | accepted on 2026-12-24 |
| [ADR 0002: AWS access from CI](docs/adr/0002-aws-access-from-ci.md) | accepted on 2026-12-24 |
| [What changes at 100 times the volume](docs/what-changes-at-100x.md) | calculated, not measured |
| [Plan](PLAN.md) (Czech) | approved |
