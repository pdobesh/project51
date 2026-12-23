# Plan: Brief 12 — Reliable ingestion and data incident drills

A batch of events lands as one object in the raw bucket. An event-driven state machine registers
it, validates it in a Lambda, audits it in place with SQL checks on Athena, and publishes it with
one `MERGE INTO rl_stg.stg_events` under a DynamoDB lock. A failed block check sends the object to
`quarantine/`, writes the failed checks, and a rule diagnoser names the cause. Data faults are
injected by a seeded generator, rehearsed from a catalogue, and measured like the platform drills
of Brief 3: caught at the expected stage, seconds to detection, bad rows published, label correct.

Status (2026-12-23): plan written from the brief text pasted on 2026-12-23 and **approved by the
owner the same day**, with the proposals of section 13 (Q1: develop under `brief-12/` with
repository-relative paths, pull requests once Brief 11's repository exists; Q2: `unpublish.yml`
with approval in the environment `data`; Q3: ask the Brief 11 session for the two columns and the
macro now). **Brief 11 is not done** (section 1): nothing of its tree exists on disk, on GitHub or
in the account, and the two reference documents the brief asks to read first
(`data-interfaces-v1.md`, `reference-data-stack.md`) are not on this machine. Everything that
names a Brief 11 artefact (bucket names, `rl_raw.events`, the dbt project, `contracts/`,
`fixtures/raw/`, the roles under `/rl/data/`, the probe, `ci.yml`) is a dependency to confirm in
Phase 0, not a fact. Names that Brief 12 gives itself are exact. Working folder:
`C:\pokusy\project51\brief-12\` (section 5, "Where the code lives"). Implementation starts with
the parts of Phase 2 that need nothing from Brief 11 (state machine definition and graph test,
diagnoser, checks on DuckDB); the validator, the generator and the policies wait for the contracts,
the fixtures and the template format of Brief 11.

Facts marked *(checked 2026-12-23)* were read on that day from the account with the read-only
user `claude-ro`, from the sibling folders, from `gh`, or from the pages listed at the end.

---

## 0. Target picture

```
Owner laptop (role rl-data-operator)                 AWS eu-north-1
┌────────────────────────────────────────┐           ┌──────────────────────────────────────────────────────┐
│ tools/make_batch.py --fault --variant  │  PutObject│ raw bucket (versioned, EventBridge on)                │
│   --seed  → bytes identical every time │──────────►│   incoming/source=<s>/dt=<d>/batch=<id>/events.ndjson│
│ tools/send_batch.py  (If-None-Match: *)│           │   quarantine/…  (copy, never a move)                 │
│ tools/data_drill.py --class --runs     │           └───────────┬──────────────────────────────────────────┘
│   waits, reads ops tables + history,   │                       │ Object Created → EventBridge rule
│   writes results/data-drills/*.json    │                       ▼ (role rl-data-events-ingest)
│   AFTER the final status (no class     │           ┌──────────────────────────────────────────────────────┐
│   leaks into the batch or the alert)   │           │ Step Functions rl-data-ingest (Standard,             │
└────────────────────────────────────────┘           │ role rl-data-sfn-ingest)                             │
                                                     │ Register ─► Validate ─► Audit ─► Lock ─► Publish ─►  │
GitHub (Brief 11 repository)                         │  (λ validate) (λ validate) (Athena  (DynamoDB (MERGE,│
┌────────────────────────────────────────┐           │  sha, rows     schemas,     checks/  rl-data-  count,│
│ ci.yml  offline: validator, checks on  │           │  dup object    dup ids      *.sql)   locks)   snap) │
│   DuckDB, diagnoser, state-machine     │           │      │             │           │               │     │
│   graph test, sqlglot, terraform test  │           │  duplicate_   Quarantine ◄── block  ──► ReleaseLock │
│ terraform.yml  plan / apply 12-ingest  │           │  object       copy, ops_quarantine,                  │
│ dbt-deploy.yml  migration step (ops    │           │               λ diagnose → label                     │
│   tables), then dbt build              │           └──────────────────────────────────────────────────────┘
└────────────────────────────────────────┘           Glue: rl_ops.ops_batches / ops_dq_results / ops_quarantine
                                                     (Iceberg, migration), rl_stg.stg_events (pipeline-only
                                                     writer from now on), workgroup rl-data-ingest (200 MB)
                                                     rl-data-freshness (scheduled, off by default)
```

The owner's role can put objects and read; it cannot start an execution or delete anything. The
only writer of `stg_events` on Athena is the state machine. Rows never travel through the state
machine: it passes keys, counts, hashes and query IDs.

---

## 1. Where things stand *(checked 2026-12-23)*

| Fact | Consequence for this plan |
|---|---|
| `C:\pokusy\project51` is not a git repository. `brief-11/` holds only `BRIEF.md`; the Brief 11 session is working. The shared notes folder has one note, from Brief 15 (its plan is approved; implementation "in the lab repository, not in project51"; it needs `ops/diagnose_rules.py` and the drill catalogue from this brief, and the no-leak rule). | Phase 0 waits for Brief 11's tree. Until then the offline parts are written in `brief-12/` with the repository-relative paths of section 5 (open question Q1). |
| `data-interfaces-v1.md` and `reference-data-stack.md` exist nowhere under `C:\pokusy` (depth 4). Brief 11 names them too, so they are part of its material. | The field list of the envelope, the event types, the numeric fields with units, the "Probes" section and the owner-role pattern are placeholders here until Phase 0 reads them. |
| GitHub: `pdobesh` has `projekt41` to `project50`; no repository for Brief 11 yet. | The permissions pull request and the stack need that repository. |
| Account, read-only: IAM roles `rl-*` of Briefs 5 to 10 exist (`rl-operator`, `rl-ci-plan`, `rl-ci-apply`, `rl-approval-fn`, …), **none** under `/rl/data/`. Buckets: `rl-artifacts`, `rl-audit`, `rl-evidence`, the tfstate buckets; no raw, lake or results bucket. Glue: **no databases**. Athena: only `primary`. Step Functions: `rl-approval` only. | Brief 11's bootstrap and `infra/11-lake/` are not applied. Nothing this brief builds on is live. The `claude-ro` user can keep checking. |
| Step Functions, Lambda and DynamoDB already work in this account (`rl-approval` with its Lambdas, Brief 8). | No service probe risk for them; the probe adds list calls only. |
| Brief 3 (`project43`): `results/<date>-<drill>-<n>.json` (schema 1, `t_inject`, `t_mitigated`, per-alert seconds, `expected`, `within_max`, `evidence`), `postmortems/TEMPLATE.md`, `tools/results_table.py` rewriting the README table between markers with `--check` in CI. | Section 7 mirrors these: result files, the postmortem format, a `--check`ed results table. |
| Brief 10 (`project50`): `docs/adr/` format (Date, Status, Context, Decision, Consequences), `tools/package_lambda.py`, `tools/redact.py` (Brief 3), golden-file policy tests, `CLAUDE.md` rules (English, `eu-north-1`, tags, owner-only applies, never an account ID). | Reused as patterns. |
| Local tools: Python 3.12.10, Terraform 1.17.0, `aws.exe`, `gh`. WSL has Python 3 but **no `duckdb` and no `dbt`**. | Brief 11 installs them in WSL; this brief's offline tests need `duckdb`, `jsonschema`, `pyyaml`, `sqlglot` (pinned with hashes in Brief 11's `requirements-ci`). |
| Docs *(web, 2026-12-23)*: Athena engine v3 has `MERGE INTO`, `DELETE`, `UPDATE` on Iceberg (merge-on-read, positional deletes); `FOR VERSION AS OF <snapshot_id>` and `FOR TIMESTAMP AS OF`; metadata tables `"db"."table$snapshots"`, `$history`, `$files`; Step Functions `arn:aws:states:::athena:startQueryExecution.sync`, `getQueryResults`, DynamoDB `putItem`/`deleteItem` optimized integrations, error prefix `DynamoDB.`; task input/output limit 256 KiB; Lambda `python3.13` on arm64 is supported; the S3 "Object Created" event carries `time`, `bucket.name`, `object.key`, `object.size`, `object.etag`, `object.version-id`, `object.sequencer`, `reason`. | The design below uses only these. Not confirmed from the docs and checked in Phase 0 with one query or one event each: the `"$path"` pseudo-column on the external table (Brief 11 relies on it too), the exact column names of `$snapshots`, the error name a failed `.sync` Athena query raises, and the EventBridge → Step Functions target (role with `states:StartExecution`, whole event as input). |
| Pricing *(US East pages, 2026-12-23; Stockholm is a little higher)*: Step Functions Standard 0.000025 USD per transition (4,000 free per month); Athena 5 USD per TB, 10 MB minimum per query, DDL and failed queries free; DynamoDB on-demand 0.625 USD per million writes; Lambda cents. | Section 9: the whole brief's pipeline traffic costs well under 1 USD. |

---

## 2. Interfaces: what Brief 12 takes and what it gives

Confirm each row against Brief 11's tree in Phase 0. Where a name differs, change the name here,
not the idea.

| From / to | Interface | Today |
|---|---|---|
| Brief 11 → 12 | raw bucket (versioned, EventBridge notifications on), key layout `incoming/source=<name>/dt=<date>/batch=<batch_id>/events.ndjson`; external table `rl_raw.events` with partition projection on `source`, `dt`, batch read by `"$path"` | plan only |
| Brief 11 → 12 | `contracts/envelope-v1.schema.json`, one schema per event type, `contracts/CHANGELOG.md`; the field list in `data-interfaces-v1.md` | missing |
| Brief 11 → 12 | `fixtures/raw/` (the test data of every later brief); deterministic `event_id` | missing |
| Brief 11 → 12 | dbt project with targets `duckdb` and `athena`; `stg_events` incremental merge on `event_id`, Iceberg, partitioned by day of `occurred_at`; macros `dbt/macros/xdb/`; marts | missing |
| Brief 11 → 12 | roles `/rl/data/`: `rl-data-ci-plan`, `-ci-apply`, `-ci-pr`, `-ci-dbt`; policy templates with golden-file tests; `tools/probe_data.py`; `tools/oidc_env.sh`; workflows `ci.yml`, `terraform.yml`, `dbt-pr.yml`, `dbt-deploy.yml` | missing |
| Brief 11 → 12 | Glue databases `rl_raw`, `rl_stg`, `rl_core`, `rl_mart`, `rl_ops`; workgroups `rl-data-etl`, `rl-data-ci`; results bucket | missing |
| Brief 12 → 14 | `mart_ingest_lag` and the drill results become `srv_ingest_lag`, `srv_data_drills` in Brief 14's serving layer | this plan |
| Brief 12 → 15 | `ops/diagnose_rules.py` (labels `schema_drift`, `duplicate_batch`, `late_data`, `null_explosion`, `unit_change`, `upstream_outage`, `nothing_wrong`, plus table and column), the drill catalogue, `ops_batches` / `ops_dq_results` / `ops_quarantine` as the evidence Brief 15's tools read, and the rule that neither the batch, the alert nor anything written before the diagnoser ran names the fault class | this plan |
| Brief 13 → 12 (SHOULD, later) | `kb.chunk_indexed` envelope events can land through this pipeline | not this brief |

---

## 3. Decisions fixed up front

| # | Topic | Decision | Why |
|---|---|---|---|
| D1 | Batch identity | `batch_id` is 16 hex characters from a seeded generator, opaque: no source, class, date or run number in it. The S3 key carries `source` and `dt` only. `content_sha256` is the SHA-256 of the object bytes. The same bytes under a new key are `duplicate_object`. | The brief: the alert and the batch must not reveal the fault class before the diagnoser ran (Brief 15's leak test). The byte hash is what "same object" means. |
| D2 | Duplicate object vs duplicate events | `duplicate_object`: Register finds the SHA-256 in `ops_batches`; the execution ends there, no quarantine, no copy. `duplicate_batch` (same events, new bytes): passes Validate and Audit, `MERGE` inserts 0 rows, status `published` with `rows_inserted = 0`, `rows_existing = n`; the diagnoser labels it `duplicate_batch` from those numbers. The uniqueness check blocks only an `event_id` that is already published **with a different `content_sha256`**. | The brief tests both cases and records them differently. A repeated event with the same content is harmless; the same ID with other content is corruption. |
| D3 | Per-event hash | Every published row carries `content_sha256` (SHA-256 of the canonical JSON of the event without the envelope's transport fields) and `batch_id`. Both are new columns of `rl_stg.stg_events`, added by this brief's handover and recorded in `contracts/CHANGELOG.md`. | D2 needs the hash; the recovery drill needs `DELETE … WHERE batch_id = ?`. Coordinate with Brief 11 now so the model has the columns from the start (Q3). |
| D4 | Handover of `stg_events` in dbt | The model `stg_events` stays for `duckdb` (`enabled` when `target.name == 'duckdb'`); for `athena` a source `rl_stg.stg_events` is declared, and a macro `stg_events()` returns `ref` or `source` by target. Downstream models call the macro. | Offline CI still builds from the fixtures; on Athena dbt never writes the table again. One line per model changes. |
| D5 | Ops tables | `rl_ops.ops_batches` is an **append-only status log**: one row per transition (`received`, `validated`, `audited`, `published`, `quarantined`, `duplicate_object`, `error`, `unpublished`) with `recorded_at`; the current status is the latest row (view `rl_ops.v_batch_status`, created by the migration). `ops_dq_results`: one row per check, event type and column. `ops_quarantine`: one row per quarantined batch. All three Iceberg, created by `ops/migrations/0001_ops_tables.sql` through `tools/migrate.py` (idempotent `CREATE TABLE IF NOT EXISTS`), run as a step of `dbt-deploy.yml` before `dbt build`, and by the owner for the skeleton. | No `UPDATE` on Iceberg for status changes (fewer commit conflicts, full timeline for Brief 15's `get_batch_summary`). The brief: created by a migration, not by dbt. |
| D6 | Lock | DynamoDB `rl-data-locks`, item `pk = "lock#rl_stg.stg_events"`, `holder` = execution name, `acquired_at`, `expires_at` (TTL, 2 hours, the last resort only). Acquire: `PutItem` with `attribute_not_exists(pk) OR expires_at < :now`; on `DynamoDB.ConditionalCheckFailedException` wait 20 s and try again, at most 45 times, then status `error`, reason `lock_timeout` (not quarantine: the data was not judged). Release: `DeleteItem` with condition `holder = :me`. The locked section (Publish, count check, snapshot, `published` row) is one `Parallel` branch whose `Catch` leads to `ReleaseLockOnError` → `error` row → `Fail`. Lock times are written into the `published` row (`lock_acquired_at`, `lock_released_at`): these are the saved lock records of the SHOULD item. | One writer per published table. The graph test proves every path releases. Ops-table inserts are not locked; the retry rule (D8) is their second line, and the SHOULD concurrency test shows whether that is enough. |
| D7 | Two Lambda functions, two actions | `rl-data-fn-validate` is called twice: `action = register` (stream the object, SHA-256, bytes, rows, parse the key, min and max `occurred_at`) and `action = validate` (envelope schema, per-type JSON Schema from the vendored `contracts/`, duplicate `event_id` in the batch, allowed sources, size limits, key parts match the envelope's `source` and the date of `occurred_at`). It returns counts, hashes and at most 5 error samples of 200 characters: never rows. `rl-data-fn-diagnose` wraps `ops/diagnose_rules.py` (the same module the tests run). Python 3.13 on arm64, zip, outside the VPC, logs 7 days. The validator module is also imported by the tests on Python 3.12, so it uses nothing 3.13-only. | The brief names exactly these two functions. Two actions keep Register (cheap, before the duplicate decision) apart from Validate. |
| D8 | Athena from the state machine | Every query is `athena:startQueryExecution.sync` in workgroup `rl-data-ingest`, followed by `athena:getQueryResults` where a value is needed. Writes (`INSERT`, `MERGE`) retry `States.TaskFailed` 3 times with backoff 2.0 from 10 s: that covers Iceberg commit conflicts, and a repeated `MERGE` after a timeout is a no-op by construction. Reads retry twice. Every state has `TimeoutSeconds` (Lambda 300, Athena 900). | The `.sync` pattern fails the state with `States.TaskFailed` on a failed query (confirm the exact name in Phase 0); a retry cannot read the message, so it retries every failure, and a real SQL error simply fails again. |
| D9 | Checks as single SQL files | `checks/<name>.sql` is one `SELECT` that returns rows of `(check_name, event_type, column_name, severity, failing_rows, rows, metric_name, metric_value, limit_value)`. Placeholders `{{ batch_id }}`, `{{ source }}`, `{{ dt }}`, `{{ batch_path }}`, `{{ events_table }}`, `{{ stg_table }}`, `{{ dq_table }}` and the limits from `checks/limits.yaml` are filled by `ops/render_check.py` (plain substitution, no Jinja). Audit runs, per check, `INSERT INTO rl_ops.ops_dq_results SELECT … FROM (<rendered check>)`: compute and record in one query. The DuckDB harness creates compatibility macros (`json_extract_scalar`, `approx_percentile`, `date_add`, …) from `checks/duckdb_compat.sql`, so the file is byte-identical for both engines; CI parses every rendered check in the Trino dialect with `sqlglot`. | The brief: the same file for DuckDB tests and Athena. Writing from the check query saves a round trip through the state. |
| D10 | Reading the batch in place | Every check and the `MERGE` source select `FROM rl_raw.events WHERE source = '{{ source }}' AND dt = '{{ dt }}' AND "$path" LIKE '%/batch={{ batch_id }}/%'`. No DDL per batch; no check scans `rl_raw.events` without `source` and `dt`. | The brief's pitfall. Partition projection prunes to one day of one source. |
| D11 | Distribution check and history | Audit always writes the batch's per-field `median` (and count) to `ops_dq_results` as metric rows. The distribution check compares the batch median of each numeric field with a declared unit against the median and the MAD of the medians of the last `history_batches` (5) published batches of the same source **read from `ops_dq_results`**, not recomputed from `stg_events`. Robust z = 0.6745 × (x − median) / MAD, with `mad_floor` when MAD is 0; `z_limit` 3.5 (Iglewicz and Hoaglin). Fewer than `min_history` (5) published batches → severity `warn` with `metric_name = 'insufficient_history'`. The README says for which runs this applied. Numeric fields with units are listed per event type in `checks/limits.yaml`, from `data-interfaces-v1.md`. | The brief's pitfall: the check needs history; the first batches warn, not block. History from the ops table costs 10 MB per query instead of a scan. |
| D12 | Publish | `MERGE INTO rl_stg.stg_events t USING (<batch select>) s ON t.event_id = s.event_id AND t.occurred_at BETWEEN TIMESTAMP '{{ occurred_min }}' AND TIMESTAMP '{{ occurred_max }}' WHEN NOT MATCHED THEN INSERT (…)`. Before the merge: `existing = count(event_id of the batch already in stg_events within that range)`; after: `after = count(stg rows of these event_ids)`; the check is `after = rows` and `rows_inserted = after − existing`. Then the newest `snapshot_id` from `"rl_stg"."stg_events$snapshots"` (and the one before it) go into the `published` row with `landed_at`, `published_at` (the merge query's completion time), `occurred_min`, `occurred_max`. | The partition predicate on the target (pitfall: `MERGE` without it scans the table). Counts come from queries, not from the DML's return value. The snapshot IDs are the recovery drill's time-travel proof. |
| D13 | Quarantine | `aws-sdk:s3:copyObject` of the exact version to `quarantine/<same suffix>`; `INSERT` into `ops_quarantine` with the failed checks and the stage (`validate` or `audit`); `rl-data-fn-diagnose` with the failed checks and their numbers; `quarantined` row in `ops_batches` with `label`, `label_table`, `label_column`. The execution **succeeds**: quarantine is a handled outcome; `Fail` is for errors. A second external table `rl_raw.quarantine_events` over `quarantine/` (same projection) lets Brief 15's `get_column_stats` read a quarantined batch. | The brief: copy, write, diagnose, set the status. Nothing before the diagnoser names the class. |
| D14 | Freshness (`upstream_outage`) | A second, tiny state machine `rl-data-freshness` (Standard): one Athena query for the newest `landed_at` per source from `ops_batches`, a `Choice` against `freshness_window_seconds` (session value, minutes, from `checks/limits.yaml` rendered into the definition), then `rl-data-fn-diagnose` and an `ops_dq_results` row (`check_name = 'freshness'`, `batch_id` null, `column_name = source`). EventBridge Scheduler `rate(5 minutes)`, **disabled by default**, switched on for a session by a variable, like Brief 11's table care. SHOULD: publish to the lab's alert topic. | The brief: detected by the scheduled freshness check; a target in hours is meaningless for a session-only pipeline. No third Lambda. |
| D15 | Batch generator | `tools/make_batch.py --fault <class> --variant <n> --seed <s> [--source <name>]` builds from `fixtures/raw/` with `random.Random(seed)`, canonical JSON (`sort_keys`, fixed separators, `ensure_ascii`), LF, and prints the SHA-256. Event IDs of a drill batch are derived from `(seed, variant, index)` so they never collide with the fixtures' published events — except `duplicate_batch`, which re-sends the events of a batch the runner published first in the same run. `control` draws a valid but unusual shape (few rows, one event type, values shifted below `z_limit`). `bad_publish` shifts one numeric field inside the allowed range. Each class has at least 3 variants (`schema_drift`: rename, retype, missing field; `null_explosion`: field and rate; `unit_change`: field). | The same arguments give the same bytes on Windows and Linux. Variants give Brief 15 its 5 tasks per class. |
| D16 | Drill runner | `tools/data_drill.py --class <c> --runs <n> [--seed-base]` with `rl-data-operator`: sends the batch (`send_batch.py`), records `t_sent`, finds the execution by its input key (`ListExecutions` + `DescribeExecution`, free calls), polls `v_batch_status` through workgroup `rl-data-ingest` every 15 s (10 MB minimum each), and writes `results/data-drills/<utc>-<class>-<run>.json` only when the final status is in. Detection time: the `recorded_at` of the first `quarantined` or warning row, or the freshness finding. `upstream_outage` runs send nothing and wait for the freshness row. It never deletes anything; an aborted run is written with `final_status = 'aborted'`. | The brief. The result file may name the class because it is written after the diagnoser's label exists; the batch and the ops rows never do. |
| D17 | Recovery drill `bad_publish` | A GitHub workflow `unpublish.yml` (`workflow_dispatch`, inputs `batch_id` and `reason`, environment `data`, role `rl-data-ci-dbt`): `DELETE FROM rl_stg.stg_events WHERE batch_id = ? AND occurred_at BETWEEN …` (range from the `published` row), an `unpublished` row with the new snapshot ID, then `dbt build --target athena --select <marts downstream>`. The owner's approval click is `t_decision`. The runner's `recover` subcommand records the time-travel proof (`SELECT count(*), sum(...) FROM rl_stg.stg_events FOR VERSION AS OF <snapshot_before>` against the current table), waits for the corrected batch's `published` row, and writes `seconds_decision_to_correct_data`. | `rl-data-operator` cannot delete anything and `rl-data-ci-dbt` already writes `stg_events`'s prefix; the approval in GitHub is the lab's pattern for a change to data. Open question Q2 offers the alternative. |
| D18 | Diagnoser | `ops/diagnose_rules.py`: pure function `(batch summary, check results, validation result) → {label, table, column, rule}`. Order of rules: `duplicate_batch` (published, 0 inserted, all existing), `schema_drift` (validation schema failures or the schema check), `null_explosion` (completeness block), `unit_change` (distribution block with |z| above the limit on one field), `late_data` (timeliness warn or block, `occurred_max` older than the window), `upstream_outage` (freshness finding), else `nothing_wrong`. Tests on recorded check results in `fixtures/dq/`. The Lambda imports the same module. | Brief 15 measures an agent against exactly this. Labels are the brief's seven. |
| D19 | Roles | New runtime roles under `/rl/data/`: `rl-data-sfn-ingest` (Athena on workgroup `rl-data-ingest`, Glue read on `rl_raw`/`rl_stg`/`rl_ops` and `UpdateTable` on `rl_stg.stg_events` and the `rl_ops` tables, S3 read `incoming/`, write `quarantine/`, read and write the lake prefixes of `stg_events` and `rl_ops`, the results bucket, DynamoDB `PutItem`/`DeleteItem` on `rl-data-locks`, `lambda:InvokeFunction` on the two functions), `rl-data-fn-validate` (`GetObject`, `GetObjectVersion` on `incoming/`, logs), `rl-data-fn-diagnose` (logs), `rl-data-events-ingest` (`states:StartExecution` on the two machines), `rl-data-operator` (owner; `PutObject` on `incoming/`, `GetObject` on `incoming/` and `quarantine/`, Athena on workgroup `rl-data-ingest`, Glue and S3 read for `rl_ops` and `rl_stg`, `states:ListExecutions`, `DescribeExecution`, `GetExecutionHistory` on `rl-data-ingest`; explicit `Deny` on `s3:DeleteObject*`, `s3:PutObject` outside `incoming/`, `states:StartExecution`). `rl-data-ci-apply` and `-ci-plan` gain the exact actions for Step Functions, Lambda, EventBridge, Scheduler, DynamoDB, the workgroup and `logs`, on resources named `rl-data-*`, and `iam:PassRole` on `role/rl/data/*` with `iam:PassedToService` in `states`, `lambda`, `events`, `scheduler`. Each policy is a template with a golden-file test. | The brief. `rl_stg` read for the operator goes beyond "the `rl_ops` tables": the acceptance check "row count unchanged" needs it (noted as a deviation). |
| D20 | Landing | `tools/send_batch.py` puts with `IfNoneMatch = '*'`, so an existing key is never overwritten (confirm boto3 support in Phase 0; otherwise `head_object` first). The bucket is versioned; the pipeline reads the exact `version-id` from the event. | The brief: objects under `incoming/` are never changed. |
| D21 | Lag | `published` rows hold `landed_at` (event `time`), `published_at`, `occurred_min`, `occurred_max`. dbt model `mart_ingest_lag` over the source `rl_ops.ops_batches` (fixture `fixtures/ops/ops_batches.ndjson` for DuckDB): per source and overall, median and p95 of `published_at − landed_at` in seconds, `batches`. | The brief: the mart states the number of batches next to the percentiles. |
| D22 | Results table and postmortem | `tools/data_results_table.py` rewrites the README table between markers from `results/data-drills/*.json` with `--check` in CI (Brief 3's pattern), columns exactly as the brief; a blocked control is a row "false alarm", never removed. Postmortem `postmortems/data-0001-<class>.md` in Brief 3's template, with the sections renamed for data (Detection → "Which check caught it", Diagnosis with the runbook → "Diagnosis with the diagnoser and the ops tables"). ADR `docs/adr/0002-audit-before-publish.md`. | The brief. |

---

## 4. Prerequisites and owner-only tasks

### Before session A (owner)

- Brief 11 applied: bootstrap roles, `infra/11-lake/`, first live build; `fixtures/raw/`, `contracts/`
  and the dbt project merged on `main`.
- The repository of Brief 11 named (Q1), so the permissions pull request and the stack have a home.
- `data-interfaces-v1.md` and `reference-data-stack.md` available in that tree.
- Owner profile for `rl-data-operator`, in the pattern Brief 11 uses for owner roles.

### During the brief (the brief's "Steps for the owner")

- Merge and apply the permissions pull request (`bootstrap/`), run the probe again.
- Approve the apply of `infra/12-ingest/` and the first `dbt-deploy` with the migration step.
- Run the skeleton demo (one good, one renamed-field batch).
- Switch on the freshness schedule for session B; switch it off at the end.
- Run the drills: every class at least five times, the control ten, the recovery drill three times
  (approve three `unpublish.yml` runs). Read every result file once.

Claude: everything else, with `claude-ro` for checks and `terraform plan -lock=false`. Claude never
applies, never assumes `rl-data-operator`, never runs a drill.

---

## 5. Repository layout (new or changed for Brief 12)

Where the code lives: until Brief 11's repository exists, files are written under
`C:\pokusy\project51\brief-12\` with these repository-relative paths; then they move into that
repository on a branch and arrive through pull requests (Q1).

```
bootstrap/policies/rl-data-sfn-ingest.json.tpl        new runtime roles and their golden files
bootstrap/policies/rl-data-fn-validate.json.tpl
bootstrap/policies/rl-data-fn-diagnose.json.tpl
bootstrap/policies/rl-data-events-ingest.json.tpl
bootstrap/policies/rl-data-operator.json.tpl
bootstrap/policies/rl-data-ci-apply.json.tpl          extended: exact actions on rl-data-*, PassRole
bootstrap/tests/golden/…                              one golden file per policy
tools/probe_data.py                                   + Step Functions, Lambda, EventBridge, DynamoDB list calls
contracts/CHANGELOG.md                                handover of stg_events; columns batch_id, content_sha256
contracts/odcs/stg_events.odcs.yaml                   SHOULD: one data contract per published table
checks/schema.sql  completeness.sql  uniqueness.sql  timeliness.sql  distribution.sql
checks/limits.yaml                                    null-rate limits, late window, z limit, history, fields with units
checks/duckdb_compat.sql                              macros that make the files run on DuckDB
checks/README.md                                      the check contract (D9)
ops/render_check.py                                   placeholder substitution
ops/diagnose_rules.py                                 the rule diagnoser (D18)
ops/migrations/0001_ops_tables.sql                    three Iceberg tables + v_batch_status
ops/duckdb_harness.py                                 loads fixtures, runs a check, returns rows
lambdas/validate/handler.py  lambdas/validate/validator.py   (vendors contracts/ at package time)
lambdas/diagnose/handler.py                           imports ops/diagnose_rules.py
infra/12-ingest/{main,iam,lambda,dynamodb,events,athena,glue,outputs,variables}.tf
infra/12-ingest/statemachine.asl.json                 templatefile; the graph test reads the same file
infra/12-ingest/freshness.asl.json
infra/12-ingest/tests/*.tftest.hcl                    mocked provider: names, tags, retention, workgroup limit, schedule off
dbt/models/staging/stg_events.sql                     enabled on duckdb only (D4)
dbt/models/sources/rl_stg.yml  rl_ops.yml             sources for athena
dbt/macros/stg_events.sql                             ref or source by target
dbt/models/marts/mart_ingest_lag.sql  + schema.yml
dbt/snapshots/…                                       SHOULD: change feed snapshot
fixtures/ops/ops_batches.ndjson  fixtures/dq/*.json   lag fixture; recorded check results for the diagnoser
tools/make_batch.py  tools/send_batch.py  tools/data_drill.py  tools/migrate.py  tools/data_results_table.py
drills/data/catalogue.yaml                            one entry per class (section 7)
drills/data/README.md
results/data-drills/<utc>-<class>-<run>.json          written by the owner's runs
results/data-drills/recovery/<utc>-bad_publish-<run>.json
postmortems/data-0001-<class>.md
docs/adr/0002-audit-before-publish.md
docs/runbooks/data-quarantine.md                      what to do when a batch is quarantined
tests/test_validator.py  test_checks_duckdb.py  test_statemachine_graph.py  test_diagnoser.py
tests/test_make_batch.py  test_render_check.py  test_results_table.py  test_catalogue.py
.github/workflows/ci.yml                              + the tests above, sqlglot parse of rendered checks, terraform test 12-ingest, datacontract lint
.github/workflows/dbt-deploy.yml                      + migration step before dbt build
.github/workflows/unpublish.yml                       recovery (D17)
README.md                                             results first (section 7)
```

---

## 6. Phases

Session A ≈ Phases 1 to 4, session B ≈ Phases 5 to 8. Phase 2 does not need AWS or Brief 11's
deployment, only its contracts and fixtures; it can start as soon as those are on `main`.

### Phase 0 — Prerequisites and mapping (as soon as Brief 11's tree exists)

- Read `CLAUDE.md`, `data-interfaces-v1.md`, `reference-data-stack.md` of that tree. Map every
  placeholder of sections 2 and 5 to the real names; fix this plan where a name differs.
- Confirm with one query each, run by the owner or read from Brief 11's evidence: `"$path"` on
  `rl_raw.events`; the columns of `stg_events$snapshots`; the error name of a failed `.sync` query;
  the EventBridge event's `version-id` on the versioned bucket.
- Agree with the Brief 11 session on `batch_id` and `content_sha256` in `stg_events` (D3, Q3) and on
  the `stg_events()` macro (D4).
- Checkpoint: section 2 has no "missing" row left that Phase 1 needs.

### Phase 1 — Permissions pull request and roles (session A)

- Policy templates and golden files for the five new roles and the two extended CI roles (D19).
  Probe extended with the list calls. Pull request; the owner merges, applies and runs the probe.
- Checkpoint: the probe's JSON shows the new services answering; `rl-data-operator` can put under
  `incoming/` and cannot `StartExecution` (a denied dry call recorded in `docs/evidence/`).

### Phase 2 — Offline core (session A, no AWS)

- `checks/*.sql`, `limits.yaml`, `duckdb_compat.sql`, `render_check.py`, the DuckDB harness; a good
  and a bad fixture per check (the bad ones made by `make_batch.py`, so the generator comes first).
- `lambdas/validate/validator.py` on the fixtures: every validation rule has a failing fixture.
- `ops/diagnose_rules.py` on `fixtures/dq/`.
- `statemachine.asl.json` and the graph test: every path from `AcquireLock` passes a release state;
  the "block failed" and "validation failed" edges never reach `Publish`; every `Task` has
  `TimeoutSeconds` and `Retry`; every `Next` exists; Lambda `ResultSelector`s pick named scalar
  fields only.
- `sqlglot` parse of every rendered check in the Trino dialect; `ci.yml` extended.
- Checkpoint: CI green without AWS; the bad fixture of every check is blocked on DuckDB, the good
  one passes; one fixture event with a renamed field fails the validator.

### Phase 3 — Stack, migration and handover (session A)

- `infra/12-ingest/` with `terraform test` on mocks; `tools/package_lambda.py` builds the two zips;
  `plan -lock=false` with `claude-ro`, summary and monthly cost for the owner.
- `ops/migrations/0001_ops_tables.sql`, `tools/migrate.py`, the step in `dbt-deploy.yml`.
- dbt handover (D4), `mart_ingest_lag`, the changelog entry.
- Owner approves the apply and the deploy.
- Checkpoint: `rl_ops` has the three tables and the view; `dbt build --target athena` no longer
  writes `stg_events`; `terraform plan` is clean.

### Phase 4 — Skeleton demo (session A, owner at the keyboard)

- `make_batch.py --fault none` → `send_batch.py`; the execution publishes; the batch is queryable
  in `stg_events`; `v_batch_status` shows `published` with lag.
- `make_batch.py --fault schema_drift --variant 1` → quarantined; object under `quarantine/`,
  `ops_quarantine` row, label `schema_drift`, `stg_events` count unchanged.
- The same object sent again under a new key → `duplicate_object`. The same events in new bytes →
  `published`, 0 inserted.
- Save the four execution histories (names only, no ARNs) and the queries under
  `results/data-drills/skeleton/`.
- Checkpoint: the brief's skeleton demo, plus the two duplicate cases recorded differently.

### Between the sessions (owner)

- Read `docs/runbooks/data-quarantine.md`; try the one-command view of a quarantined batch.
- Leave the freshness schedule off.

### Phase 5 — Catalogue, variants, runner (session B)

- `drills/data/catalogue.yaml` (section 7), `test_catalogue.py` (every class has a generator
  variant, an expected stage, a label and a limit; no class name appears in any generator output:
  the leak test scans the bytes of every variant for the class names and the word `fault`).
- All generator variants; `data_drill.py` with `--dry-run` that only builds and prints hashes.
- `data_results_table.py` with `--check`; README markers.
- Checkpoint: `python -m pytest`; `make_batch.py` gives identical SHA-256 on Windows and in WSL.

### Phase 6 — Runs (session B, owner)

- Freshness schedule on. The owner runs each class five times, the control ten times, with seeds
  from the catalogue; `upstream_outage` waits for the freshness finding.
- Claude reads the result files, fills the README table, lists every control that was blocked as a
  false alarm, and marks the runs where the distribution check had insufficient history.
- Checkpoint: at least 5 runs per class and 10 controls in `results/data-drills/`.

### Phase 7 — Recovery drill (session B)

- `unpublish.yml` (D17); `data_drill.py recover`. Three runs: send `bad_publish`, the owner decides
  and dispatches, the proof query, the corrected batch, the seconds.
- Checkpoint: three recovery result files with `snapshot_before`, the time-travel count, and
  `seconds_decision_to_correct_data`.

### Phase 8 — Results first (session B)

- README: the results table, the footer sentence, the lag mart as a table with `batches`, the
  skeleton evidence, what the insufficient-history rows mean, what is not covered.
- Postmortem of the most instructive run; ADR 0002; the understanding-check answers in the README's
  "Questions" section.
- Checkpoint: the acceptance checks of section 8, each with its proof.

### SHOULD and OPTIONAL items

Only after every acceptance check holds, in this order: ODCS contract for `stg_events` with
`datacontract-cli` lint (and the breaking check on pull requests); freshness alarm to the lab's
alert topic; concurrency test (two batches for the same table at the same second, the lock times
from the `published` rows as the record); change feed with a dbt snapshot ("change data capture,
micro-batch"); OpenLineage files of the dbt build to S3 and an external table. OPTIONAL items are
written up as "not done, what it would take" unless time remains.

---

## 7. Formats and rules

### `drills/data/catalogue.yaml`

```yaml
schema: 1
classes:
  schema_drift:
    injection: rename or retype one payload field
    variants: [1, 2, 3]            # 1 rename, 2 retype, 3 field missing
    expected_stage: blocked_before_publish
    expected_label: schema_drift
    culprit_column: "<per variant, from the generator>"
    caught_by: [validate, schema]
    limit_seconds: 180
  duplicate_batch:   {expected_stage: accepted, expected_label: duplicate_batch, expected_rows_inserted: 0, limit_seconds: 180}
  null_explosion:    {expected_stage: blocked_before_publish, expected_label: null_explosion, caught_by: [completeness], limit_seconds: 180}
  unit_change:       {expected_stage: blocked_before_publish, expected_label: unit_change, caught_by: [distribution], limit_seconds: 180,
                      note: "warn, not block, while fewer than 5 published batches of the source exist"}
  late_data:         {expected_stage: detected_after_publish, expected_label: late_data, caught_by: [timeliness], limit_seconds: 180}
  upstream_outage:   {expected_stage: detected_after_publish, expected_label: upstream_outage, caught_by: [freshness], limit_seconds: 900}
  control:           {expected_stage: accepted, expected_label: nothing_wrong, runs: 10}
  bad_publish:       {recovery: true, expected_stage: accepted, runs: 3}
```

### Result file `results/data-drills/<utc>-<class>-<run>.json` (schema 1)

`run`, `class`, `variant`, `seed`, `batch_id`, `source`, `dt`, `key`, `content_sha256`, `rows`,
`t_sent`, `t_landed` (S3 event time), `t_execution_start`, `t_detected`, `t_final`,
`final_status`, `caught_at_stage` (`validate` | `audit` | `publish` | `freshness` | `none`),
`expected_stage`, `stage_as_expected`, `rows_inserted`, `rows_existing`, `bad_rows_published`,
`checks` (name, severity, failing_rows, metric, limit), `label`, `label_table`, `label_column`,
`expected_label`, `label_correct`, `culprit_correct`, `insufficient_history`, `limit_seconds`,
`seconds_to_detection`, `within_limit`, `execution_name`, `snapshot_before`, `snapshot_after`,
`evidence` (folder with the query IDs and the execution history, passed through `tools/redact.py`).
Recovery runs add `t_decision`, `t_unpublished`, `t_marts_rebuilt`, `t_corrected_published`,
`time_travel_count_before`, `seconds_decision_to_correct_data`.

### Ops tables (Iceberg, `rl_ops`)

- `ops_batches`: `batch_id`, `source`, `dt`, `s3_key`, `version_id`, `content_sha256`, `bytes`,
  `rows`, `status`, `reason`, `stage`, `label`, `label_table`, `label_column`, `execution_name`,
  `landed_at`, `published_at`, `occurred_min`, `occurred_max`, `rows_inserted`, `rows_existing`,
  `snapshot_before`, `snapshot_after`, `lock_acquired_at`, `lock_released_at`, `recorded_at`.
- `ops_dq_results`: `batch_id`, `source`, `dt`, `check_name`, `event_type`, `column_name`,
  `severity`, `failing_rows`, `rows`, `metric_name`, `metric_value`, `limit_value`,
  `query_execution_id`, `recorded_at`.
- `ops_quarantine`: `batch_id`, `source`, `dt`, `incoming_key`, `version_id`, `quarantine_key`,
  `stage`, `failed_checks` (JSON string), `label`, `label_table`, `label_column`, `recorded_at`.
- `v_batch_status`: latest `ops_batches` row per `batch_id`.

### README results table

`| Class | Runs | Caught at the expected stage | Median seconds to detection | Bad rows published | Rule label correct |`,
counts as "k of n", seconds as median (min–max), one extra row per false alarm, the footer sentence
of the brief verbatim, and a line naming the runs with insufficient distribution history.

---

## 8. Acceptance checks (from the brief) and how each is proven

| Check | Proof |
|---|---|
| Same object twice and same events in a new object both leave the row count unchanged, recorded differently | Phase 4 evidence: `duplicate_object` row with no execution past Register; `published` row with `rows_inserted = 0`; `count(*)` of `stg_events` before and after, from the operator's queries |
| No path publishes a batch with a failed block check | `test_statemachine_graph.py` (reachability from the block edge excludes `Publish`); the drills: every blocked class has `bad_rows_published = 0` in all runs |
| ≥ 5 runs per class, 10 controls, no control blocked; a blocked control is a false alarm, not removed | `data_results_table.py --check` in CI counts the files and fails below the minimum; the false-alarm row |
| Recovery drill shows the time-travel proof and the seconds to correct data | three recovery result files; the README table "Recovery" |
| `mart_ingest_lag` states the number of batches next to the percentiles | the model's `batches` column; the README table |
| CI green without AWS credentials | `ci.yml` has no AWS identity; the offline tests, mocks and `sqlglot` parse |

---

## 9. Cost and time estimate

Per batch execution: about 30 state transitions (0.00075 USD), 9 to 12 Athena queries at the 10 MB
minimum (about 0.0005 USD), two Lambda calls (negligible), two DynamoDB writes (negligible):
**about 0.0015 USD per batch**. Session B: roughly 50 drill batches plus 10 controls plus 3
recoveries ≈ 0.1 USD; the freshness schedule every 5 minutes for 5 hours ≈ 60 runs × 5
transitions and one query ≈ 0.04 USD; the runner's status polls ≈ 20 queries per run ≈ 0.06 USD.
Mart rebuilds after `unpublish` cost what Brief 11's build costs. Idle cost: zero (no VPC, no
provisioned capacity, schedule off). Read the Stockholm prices again in Phase 8 and write the date.

Time: Phase 1 ≈ 1.5 h, Phase 2 ≈ 3 h, Phase 3 ≈ 2 h, Phase 4 ≈ 1 h (session A, 7 to 8 h with the
owner's applies); Phases 5 to 8 ≈ 2 + 2 + 1.5 + 2 h (session B). The brief's "two sessions of about
five hours" holds only if Phase 0 finds Brief 11 complete.

---

## 10. Understanding check — drafts

1. **One batch, S3 event to merge.** The producer (`rl-data-operator`) puts the object. S3 emits the
   event (no principal); the EventBridge rule starts the execution as `rl-data-events-ingest`. The
   state machine runs as `rl-data-sfn-ingest`: it invokes `rl-data-fn-validate` (which reads the
   object as `rl-data-fn-validate`), runs the checks and the `MERGE` through Athena in workgroup
   `rl-data-ingest`, takes and releases the lock, copies to `quarantine/`, invokes
   `rl-data-fn-diagnose`. The merge itself is executed by Athena with the state machine role's
   S3 and Glue rights. No human role is on the path.
2. **Audit before merge.** After the merge the rows are visible to every reader and to the next mart
   build; undoing them is a `DELETE`, a rebuild and a message to whoever already read them. Before
   the merge a failed check costs one copied object and one row in a table. Fail-closed is only
   possible before publication; the `bad_publish` drill measures what "after" costs.
3. **Robust z-score.** It compares this batch's median of a field with the median of the medians of
   the last published batches, in units of their median absolute deviation. Median and MAD are not
   moved by a few extreme values, so one outlier row, or one earlier bad batch in the history, does
   not hide a shift of the bulk of the values — which is what a unit change is. A mean and a
   standard deviation would be dragged by exactly the outliers they are supposed to find.
4. **Never blocked before publication.** `upstream_outage` (no batch arrives, so no check runs: the
   scheduled freshness check covers it); `late_data` within the policy (accepted and flagged; the
   next build corrects the marts); `duplicate_batch` (accepted by design, zero rows); a wrong value
   inside the allowed range (`bad_publish`: only a person, the time-travel proof and the recovery
   path cover it). The checks see shape and statistics, not truth.
5. **"Five of five"** lets you say that, with 95 percent confidence, the true catch rate for *these
   injections* is above about 55 percent — nothing about other faults of the class.

---

## 11. Risks and pitfalls

- **Brief 11 schedule.** Everything live waits for its apply. Mitigation: Phase 2 is independent of
  AWS; the plan says which rows of section 2 each phase needs.
- **`stg_events` columns.** If Brief 11 ships `stg_events` without `batch_id` and `content_sha256`,
  the handover must alter the table (Athena `ALTER TABLE ADD COLUMNS` on Iceberg works) and the
  duckdb model must match. Ask now (Q3).
- **`"$path"` filter.** Projection prunes to one source and day; the path filter then reads every
  object of that day. Fine at this size; say so in the README with the bytes scanned.
- **Athena errors and conflicts.** `.sync` failures are one error name; the retry cannot tell a
  conflict from a bad query, so a bad query fails three times (about 1 minute lost). Two concurrent
  inserts into an ops table can conflict; the retry covers it, the SHOULD concurrency test shows it.
- **Lambda 3.13, CI 3.12.** The validator and the diagnoser use the standard library plus
  `jsonschema`; the tests run on 3.12 and the Lambda on 3.13. One CI job on 3.13 would remove the
  gap; decide in Phase 2 by what Brief 11's `ci.yml` already runs.
- **Payload size.** Validation error samples are cut to 5 × 200 characters; Athena results are read
  with `MaxResults` small. The graph test checks `ResultSelector`s.
- **Account ID.** Execution ARNs, Athena error messages and the `requester` field carry it; result
  files store execution *names*, and every evidence file goes through `tools/redact.py`.
- **Windows.** `make_batch.py` writes LF and canonical JSON; the test compares a SHA-256 computed in
  WSL. dbt and the tools run in WSL (Brief 11's pitfall).
- **Leak rule.** Class names must not appear in keys, `batch_id`, event payloads, ops rows written
  before `Diagnose`, or the freshness finding. `test_catalogue.py` and the graph test guard it.
- **Insufficient history.** The first five published batches of a source make `unit_change` warn,
  not block. The runs happen after ten controls are published: the controls come first in session
  B's run order, and the README says which runs still had insufficient history.

---

## 12. Out of scope (from the brief)

A diagnosing agent (Brief 15). Streaming platforms (Kinesis, Firehose, MSK, DMS are unavailable here
anyway). Schema registry products. A data catalog user interface.

---

## 13. Open questions for the owner

- **Q1 Where the code lives.** Proposal: develop under `brief-12/` with the repository-relative
  paths of section 5 now; when Brief 11's repository exists, move the files onto a branch there and
  open pull requests (permissions first, then stack, then tools). Alternative: wait for the
  repository and write there directly.
- **Q2 Who runs the `DELETE` of the recovery drill.** Proposal: `unpublish.yml` with the owner's
  approval in the environment `data` and the role `rl-data-ci-dbt` (D17). Alternative: a script the
  owner runs with an admin profile; then the "decision" time is the script's start.
- **Q3 Coordinate with Brief 11 now?** Proposal: send the Brief 11 session one message asking for
  `batch_id` and `content_sha256` columns in `stg_events` and for a `stg_events()` macro, so the
  handover is a flag flip, not an `ALTER TABLE`.
- **Q4 Language.** This plan and the repository files are in English (the series' convention);
  conversation in Czech.

---

## Sources checked on 2026-12-23

- Athena: Using Apache Iceberg tables; Querying Iceberg table data; MERGE INTO; Updating Iceberg
  table data; Time travel and version travel queries (`docs.aws.amazon.com/athena/latest/ug/`).
- S3: Using EventBridge; Amazon S3 event notification types (`EventBridge.html`, `ev-events.html`).
- Step Functions: Call Athena with Step Functions; Call DynamoDB with Step Functions; Integrating
  services with Step Functions (payload 256 KiB).
- DynamoDB API reference `PutItem` (`ConditionExpression`, `ConditionalCheckFailedException`).
- Lambda runtimes (`python3.13`, arm64).
- Pricing pages of Step Functions, Athena, Lambda, DynamoDB on-demand (US East figures).
- Sibling folders `project43` (Brief 3 formats), `project50` (`CLAUDE.md`, `PLAN.md`, ADR format),
  `project51/brief-11`, `brief-13` to `brief-15` (`BRIEF.md`), the shared note of Brief 15.
- Account, read-only: IAM roles, S3 buckets, Glue databases, Athena workgroups, Step Functions
  state machines in `eu-north-1`.
