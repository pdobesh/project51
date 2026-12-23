Brief 11: Agent telemetry lakehouse
Read `CLAUDE.md`, `data-interfaces-v1.md` and `reference-data-stack.md` before you write code.
Goal
The lab's own results become tables. Drill runs, agent runs, tool calls and evaluation results from Briefs 3 to 10 are collected as events, stored as Apache Iceberg tables on S3, and modelled with dbt. One mart answers the lab's main question from data: cost per correct outcome for each agent configuration. Every change is tested without AWS first and is deployed by GitHub Actions.
What it proves
Data modelling on real operational data. Iceberg, AWS Glue Data Catalog, Amazon Athena and dbt under Terraform. Continuous integration for data: an offline tier on DuckDB and an online tier on Athena through GitHub OIDC. Cost control for queries. OpenTelemetry GenAI names as a schema for agent telemetry.
Size
Two sessions of about five hours. Session A is the walking skeleton: two event types go from the source repositories to one mart, offline and on Athena.
Session A: walking skeleton

0. Probe `tools/probe_data.py`, run by the owner. It runs the read-only calls and the small create-and-delete tests from `reference-data-stack.md`, section "Probes", and writes `docs/evidence/probe-<date>.json` without the account ID. If Glue, Athena or the Iceberg test fails, stop and report the exact error. AWS changes the account policy without notice, so the probe runs again at the start of every brief.
1. Bootstrap `bootstrap/`, applied by the owner from his machine. It creates the state key for this repository and these roles under the path `/rl/data/`:
   * `rl-data-ci-plan`: GitHub OIDC, pull requests of this repository and `main`. Read-only, plus the state lock objects.
   * `rl-data-ci-apply`: GitHub OIDC, only the environment `data`. It applies the Terraform stacks of this repository. Deny guardrails as in Brief 1.
   * `rl-data-ci-pr`: GitHub OIDC, pull requests of this repository. It may write only Glue databases named `rl_pr_*`, the prefix `pr/` in the lake bucket and the workgroup `rl-data-ci`.
   * `rl-data-ci-dbt`: GitHub OIDC, only the environment `data`. It builds the dbt project in the workgroup `rl-data-etl`.
   * Every trust policy uses `StringEquals` on `aud` and on one exact `sub`. The OIDC provider belongs to Brief 1 and is read with a data source.
   * Each role policy is a template with a golden-file test, as in Brief 6.
2. Contracts in `contracts/`: `envelope-v1.schema.json` and one JSON Schema per event type. The field list is fixed in `data-interfaces-v1.md`. A change needs a new schema version and a note in `contracts/CHANGELOG.md`.
3. Collectors `collectors/<source>.py` for two sources first: drill results (Briefs 3 and 4) and evaluation results (Brief 10).
   * A collector reads files of one source repository at a commit pinned in `collectors/sources.yaml`. It never reads AWS.
   * It writes one NDJSON file of envelope events per batch: `build/raw/source=<name>/dt=<date>/batch=<batch_id>/events.ndjson`. This is the key layout of the raw bucket from now on.
   * `event_id` is deterministic: the same source record always gives the same ID. Running a collector twice gives byte-identical output.
   * A small snapshot of the output is committed under `fixtures/raw/`. These fixtures are the test data of every later brief.
4. dbt project `dbt/` with two targets: `duckdb` (fixtures, no AWS) and `athena`.
   * `stg_events`: incremental `merge` on `event_id`, Iceberg on Athena.
   * Staging models per event type extract typed columns from `payload`.
   * Core: `fct_drill_runs`, `fct_eval_results`, `dim_task`, `dim_config`.
   * Mart: `mart_gate_summary` (per configuration and suite: tasks, correct in the majority of trials, correct in all trials, cost, cost per correct task) and `mart_drill_slo` (per drill: runs, median detection and recovery seconds, share within the limit).
   * Engine differences live only in dispatch macros in `dbt/macros/xdb/` (JSON access, date arithmetic, integer division). No model contains engine-specific SQL.
5. Offline CI tier in `ci.yml`, on GitHub-hosted runners with no AWS access: collector tests, schema validation of the fixtures, `dbt build --target duckdb`, dbt unit tests, a parse of every compiled model in the Athena dialect with `sqlglot`, `terraform fmt`, `validate` and `test` with a mocked provider, the golden policy tests, a scan for account IDs and keys. This is the only required check at this point.
6. Terraform stack `infra/11-lake/`:
   * Buckets `raw` (versioned, EventBridge notifications on), `lake` and `athena-results` (7-day lifecycle). SSE-S3, public access blocked, TLS only.
   * Glue databases `rl_raw`, `rl_stg`, `rl_core`, `rl_mart`, `rl_ops`.
   * External table `rl_raw.events` over the prefix `incoming/` of the raw bucket, with partition projection on `source` and `dt`, so that no crawler and no `MSCK REPAIR` is needed. The batch is read from the object path (`"$path"`).
   * Workgroups `rl-data-etl` and `rl-data-ci`: enforced configuration, Athena engine version 3 selected explicitly, one per-query scan limit each (1 GB and 100 MB), results in the results bucket.
   * Iceberg tables are created by dbt, not by Terraform. Terraform owns the databases, buckets, workgroups and roles.
7. First live build. `tools/load_raw.py` uploads `build/raw/` to the prefix `incoming/` of the raw bucket. It never overwrites an existing key. `dbt build --target athena` runs from the pipeline (step 9) or, for the skeleton only, by the owner. Save the result of one mart query under `results/lake/`.

Session B: more facts and the deployment pipeline

8. Agent facts: collectors for agent runs and tool calls from the recordings of Briefs 5 to 10. Core: `fct_agent_runs`, `fct_tool_calls`.
   * Column names follow the OpenTelemetry GenAI conventions where a name exists (`gen_ai.operation.name` becomes `gen_ai_operation_name`, and so on). Keep a `semconv_version` column. The conventions have the status "Development": write that in the README.
   * Store token counts, model ID, tool name, status, duration, cost and hashes. Do not store prompt or response text in core tables.
9. Workflows:
   * `terraform.yml`: plan on pull request with `rl-data-ci-plan`; the comment shows a masked plan. Apply from `main` after approval in the environment `data` with `rl-data-ci-apply`, from the saved plan.
   * `dbt-pr.yml`: slim build of changed models and their children into the database `rl_pr_<number>` with `rl-data-ci-pr`. The pull-request comment shows queries, bytes scanned and the cost in USD. A closing job drops the database and the `pr/` prefix.
   * `dbt-deploy.yml`: `dbt build --target athena` from `main` after approval in the environment `data` with `rl-data-ci-dbt`. It uploads the manifest for the next slim build and writes a release record (`release_id`, dbt invocation ID, commit).
   * Roles are assumed with the lab's own script (`tools/oidc_env.sh`), not with a third-party action. Actions are pinned by commit SHA.
10. Parity test `tools/parity.py`: load the committed fixtures into a scratch database on Athena, build both targets, and compare row counts and an order-independent hash of every core and mart table. The README shows the table.
11. Synthetic volume `tools/make_volume.py`: a seeded generator that uses real runs as templates and writes at least 1,000,000 tool-call events. Every synthetic event has `synthetic = true`, and marts keep real and synthetic rows apart. Commit the seed and the output checksum, not the output. Record bytes scanned and run time of the mart build at 1 times and at 100 times the real volume.
12. Table care: one scheduled state machine runs `OPTIMIZE` and `VACUUM` on the core tables weekly. The schedule is disabled by default and is switched on for a session.
13. Docs: `docs/adr/0001-table-format-and-engine.md` (plain Iceberg version 2 in S3 with the Glue catalog; why not S3 Tables as the main path; why Athena engine version 3; why dbt version 1 with dbt-athena) and `docs/what-changes-at-100x.md` (partitioning, compaction, costs, what the small size hides).
14. README, results first: the two marts as tables with counts, the parity table, the cost of the last build, what is synthetic, what is not covered.

SHOULD

* More sources: policy decisions (Brief 6), approvals (Brief 8), GitHub Actions runs (GitHub API), daily cost (one Cost Explorer call per day, 0.01 USD per call; never in a loop).
* Model contracts in dbt for every core and mart model (`data_type` only; Athena has no constraints).
* A static dbt docs site as a build artifact, and `docs/lineage.md` generated from the dbt manifest.
* The lab's own AWS CloudTrail management events as a second, larger source. Raw events stay in a private bucket and are never committed. Staging drops IP addresses and user agents. Only aggregates and a synthetic fixture enter Git.

OPTIONAL

* One table in an S3 table bucket, written with the `PutRows` API, and a short comparison with the plain Iceberg path (cost, maintenance, what Athena cannot do there).
* One small PySpark job on AWS Glue that recomputes one mart, labelled "small scale".
* A scheduled export of AgentCore Runtime spans from CloudWatch Logs into the raw bucket.

Known pitfalls

* Athena engine version 3 works with Iceberg version 2 tables only. The new DuckDB-based Athena engine is a preview in other Regions and is not used.
* Table and column names are lowercase with underscores. Capital letters break Glue and Athena.
* dbt on Athena: Iceberg incremental models support `append`, `merge` and `microbatch`; `merge` needs `unique_key`. Conditions need the prefixes `src.` and `target.`. Seeds are limited to 262,144 bytes. A write is limited to 100 partitions.
* dbt version 2 has no Athena adapter. Use dbt version 1.12 with `dbt-athena` and `dbt-duckdb`, and pin all three.
* DuckDB is not Athena: `7/2` is 3.5 in DuckDB, `CAST(x AS VARCHAR(3))` does not truncate, and many Trino functions do not exist. Unit tests run on the DuckDB target; the parity test catches the rest.
* A query that hits the scan limit is cancelled and is still billed. Every query costs at least 10 MB. DDL is free.
* An Athena view is not a security boundary. The caller still needs access to the base tables.
* Partition by day of `occurred_at`, not by a high-cardinality column. Small files are normal at this size; say so.
* The plan output and Athena errors contain the account ID. Mask them before they reach a public log or comment.
* Windows: run dbt, the collectors and the tools in WSL. Line endings must be LF, or hashes differ.

Steps for the owner

* Run the probe. Apply `bootstrap/` with `tools/apply.py`. Create the environment `data` with himself as required reviewer and `main` as the only branch.
* Approve the first Terraform apply and the first dbt deployment.
* Pin the source commits in `collectors/sources.yaml`.

Acceptance checks

* CI is green without AWS credentials, and it fails when one fixture event breaks its schema.
* Running every collector twice gives identical files. Loading the same raw files twice adds no rows to `stg_events`.
* The parity table shows equal counts and hashes for every core and mart table.
* `mart_gate_summary` reproduces the scoreboard of Brief 10 for the pinned commit. Any difference is explained in the README.
* A pull request that changes one model builds only that model and its children in `rl_pr_<number>`, comments the bytes scanned, and the database is gone after the pull request closes.
* A query without a partition filter on the 100-times volume is cancelled by the workgroup limit. The cancelled query ID is saved.
* `terraform destroy` of `infra/11-lake/` leaves nothing behind after the documented `DROP TABLE` step.

Out of scope
Event-driven ingestion, quarantine and data drills (Brief 12). The vector index (Brief 13). Agent access to the data (Brief 14). Dashboards.
Understanding check

1. What makes loading the same file twice harmless? Name the key and the statement.
2. Why are the Iceberg tables created by dbt and not by Terraform? What would drift?
3. What exactly does the offline tier prove, and what does only the Athena build prove?
4. Why is a row of `mart_gate_summary` counted per task and not per trial?
5. What would you change first if the real volume grew by a factor of 100?
