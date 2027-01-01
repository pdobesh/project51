# Plan: Brief 12 — Reliable ingestion and data incident drills

A batch of events lands as one object in the raw bucket. An event-driven state machine registers
it, validates it in a Lambda, audits it in place with SQL checks on Athena, and publishes it with
one `MERGE INTO rl_stg.stg_events` under a DynamoDB lock. A failed block check sends the object to
`quarantine/`, writes the failed checks, and a rule diagnoser names the cause. Data faults are
injected by a seeded generator, rehearsed from a catalogue, and measured like the platform drills
of Brief 3: caught at the expected stage, seconds to detection, bad rows published, label correct.

Status (2026-12-23): plan written from the brief text pasted on 2026-12-23 and **approved by the
owner the same day**, with the proposals of section 13 (Q2: `unpublish.yml` with approval in the
environment `data`; Q3: ask the Brief 11 session for the two columns and the macro now). **Q1 is
settled by the owner** (relayed by the main session, 2026-12-23): one shared repository
`project51` for Briefs 11 to 15, root `C:\pokusy\project51`, branch `main`, first commit
`c15db91`, nothing pushed yet. Brief 12's code lives in `brief-12/`; Brief 11's tree lives under
`brief-11/` (`brief-11/dbt/`, `brief-11/contracts/`, `brief-11/fixtures/raw/`,
`brief-11/bootstrap/`, `brief-11/infra/11-lake/`, `brief-11/tools/`); workflows go to the root
`.github/workflows/` and, like every root file, change only with the owner's consent. Rules for the
shared checkout: stage and commit only paths under `brief-12/`, never switch branches, never `git
add -A`. The two reference documents the brief asks to read first (`data-interfaces-v1.md`,
`reference-data-stack.md`) and `CLAUDE.md` are in the root of the repository since commit `73f3372`, the
shared probe since `e190378`, Brief 11's contracts, raw fixtures and collector library since `1dc73ee`. Names that Brief 12 gives itself are exact.

Implemented 2026-12-23 (Phase 2, the parts that need nothing from Brief 11; 92 tests green in
`.venv`, `python -m pytest`): `infra/12-ingest/statemachine.asl.json` with
`tests/test_statemachine_graph.py`; `ops/diagnose_rules.py` with 16 recorded cases in
`fixtures/dq/`; `checks/*.sql`, `checks/limits.yaml`, `checks/duckdb_compat.sql`,
`ops/render_check.py`, `ops/duckdb_harness.py`, 11 check fixtures built by
`tools/build_check_fixtures.py` (seeded, `--check` in CI), `ops/events.py` (canonical JSON and
`content_sha256`). The Brief 11 session was asked for the two columns and the macro (Q3). Waiting
for Brief 11: the validator (contracts), `make_batch.py` (`fixtures/raw/`), the policy templates
(their format), the pipeline SQL templates for the status rows and the merge (`stg_events`
columns), Terraform, workflows. Decisions sharpened while implementing: D3, D7, D9, D11; added:
D23, D24.

Shared files and lab settings (2026-12-23, relayed by the Brief 11 session and the main session). Two
decisions of the owner replace parts of what follows:

- **Brief 11 owns** the root workflows, the one bootstrap, the shared probe and the table of names
  (`brief-11/PLAN.md`, 10.3 and 10.4). Brief 12 keeps its inputs in its own folder: `ci/offline.sh`,
  `bootstrap/roles.yaml`, `bootstrap/policies/`, `probe.yaml`. This settles Q7 and Q11. In
  `handover/` only the dbt files are left. Its golden files, the `tftest` fragment, `roles.brief-12.tf.md`,
  `brief-12-ci.yml` and `tools/render_policies.py` are gone.
- **`docs/lab-settings.md` applies to all five briefs.** Brief 12 follows it: hashed
  `requirements-ci.txt` (it replaces `requirements-dev.txt`), Terraform `~> 1.17`, AWS provider
  `>= 6.75.0, < 7.0.0` locked at 6.75.0, the state key and the three tags of D26, no `boto3` in CI.

**Interfaces and names approved by the owner on 2026-12-23** (`brief-11/PLAN.md`, section 12; the documents
are `data-interfaces-v1.md` and `reference-data-stack.md` in the root of the repository). For Brief 12:

- `batch_id` is exactly 16 lowercase hex characters (D1). The hash inputs of D3 are unchanged.
- The event types are `drill_run`, `eval_result`, `agent_run` and `tool_call`. `checks/limits.yaml` and the
  fixtures use them, with the fields of `data-interfaces-v1.md`; not yet compared with Brief 11's contracts.
- Every Lambda runs on Python 3.12. The brief says 3.13; the owner chose one version for functions, tools
  and CI, so the tests run on the version that is deployed.
- What this brief adds to `rl-data-ci-apply` and `rl-data-ci-plan` becomes a managed policy of its own.
- Events older than 30 days need the backfill procedure of the runbook (step 8).
- Brief 12 writes the collector of `data_drill_run` (Q10); Brief 11 corrected its I18, which named Brief 14.
  Built on 2026-12-24 on Brief 11's collector library: `tools/collect_results.py`. In the envelope `synthetic` is false and
  `source_path` starts with `brief-12/results/data-drills/`.

Step Functions validated the rendered `statemachine.asl.json` on 2026-12-23
(`ValidateStateMachineDefinition`, a read-only call, test account ID): `OK`, no diagnostics.

Pipeline SQL (2026-12-23): `ops/sql/*.sql`, `ops/render_sql.py`, `tests/test_pipeline_sql.py`. Checked on
DuckDB and by a Trino parse, never on Athena. Fixed after
that work: an event delivered twice (D2), columns that nothing could fill (`ops_quarantine.label*`,
`ops_dq_results.query_execution_id`), allow lists that let a trailing newline through. For the parts
that do not exist yet:

1. `register` returns raw values: `batch_id, source, dt, s3_key, version_id, object_sha256, bytes,
   row_count, execution_name, landed_at, occurred_min, occurred_max, quarantine_key` (and the lock's
   `now_epoch`, `lock_expires_at`). Times are ISO UTC with `Z`.
2. The validator returns one failure per (rule, event_type, field) with a `count`: the diagnoser sees at
   most 5 samples.
3. The zip of `rl-data-fn-validate` holds the modules of `ops/` it imports, `ops/sql/`, `checks/*.sql`,
   `checks/limits.yaml`, the contracts, and the packages PyYAML and `jsonschema` built for Python 3.12 on
   arm64 (`tools/package_lambda.py`).
4. The freshness check watches only the source a session feeds: the lookup returns the stalest source
   only, so an idle one would hide an outage. A source that never landed counts as fresh.
5. The freshness label exists only in the execution output; the drill runner reads it with
   `DescribeExecution`.
6. The validator refuses an event type with `only_source` in `checks/limits.yaml` in any other source, and
   refuses it without `synthetic = true` (asked for by Brief 11 for `synthetic_note`).

Drill catalogue (2026-12-23): `drills/data/catalogue.yaml`, `result.schema.json`, `README.md` and
`tools/data_results_table.py`, with tests. No drill has run. `README.md` holds the table, and
`ci/offline.sh` checks that it matches the result files.

Later on 2026-12-23 (Q5 settled by the owner: "prepare it under `handover/`"; 124 tests green; the
paths in this paragraph are the ones of that day):
`handover/` holds, under their destination paths, the five role policy templates and the two
CI-role fragments with golden files (`tools/render_policies.py`, `tests/test_policies.py`, the
`tftest` fragment and the `roles.tf` entries as text), the workflow `brief-12-ci.yml`, and the dbt
handover (`stg_events()` with the switch, `xdb_percentile`, the `rl_ops`/`rl_stg` sources,
`mart_ingest_lag` with a unit test, the ops fixture) built and checked on dbt-duckdb by
`tests/test_dbt_handover.py`. Brief 12's own `ops/migrations/0001_ops_tables.sql` and
`tools/migrate.py` (fake-Athena tests) are in. The check and ops column `rows` became `row_count`
(`rows` is a Trino reserved word). Decisions sharpened: D18 (rule order as coded), D19 (no `Deny`,
operator path), D21 (grain). `requirements-dev.txt` now pins dbt-core 1.12.8 and dbt-duckdb 1.12.0.

Repository (relayed by the main session, 2026-12-23, later): `pdobesh/project51` on GitHub is
**public** (the owner's decision), remote `origin` set, nothing pushed yet. The first push happens
only on the owner's order and after the masking check (account ID, ARNs, e-mails). Environments
(`data`, D17) and required checks are therefore possible. The independent plan review
(`review/kontrola-planu-2026-12-23.md`) was worked through the same day: its findings are
**proposed changes**, marked *Proposed (review)* in the decisions below and in section 13 as Q6
to Q10, until the owner approves them. **On 2026-12-23 the owner approved Q6, Q8, Q9, Q10, D25, D27
and D28**, and later that day **D6, D14 and D16**; their entries below say so and describe what is
built. Changes that touch Brief 12's own files only
(`object_sha256`, the migration runner over several folders, the `rl-data-ci-dbt` fragment, the
`ci.yml` job fragment, the corrected estimate) are already in.

Defects found in `statemachine.asl.json` on 2026-12-23 while writing the runbook, and fixed:
(1) after a failed validation the quarantine states read `$.summary`, which only the audit sets, so
the skeleton demo's renamed-field batch would have failed instead of going to quarantine;
(2) `RenderError` read lock fields that most error paths never set, so most errors would have left
no `error` row; (3) a lock release that failed for any reason but its condition would have left a
merged batch without a `published` row; (4) a comment with a bare `${...}` that Terraform's
`templatefile()` cannot parse. The graph test follows edges only and was green throughout. `tests/test_statemachine_dataflow.py` now follows every field along every path and
reproduces (1) and (2) on the old definition.

Evening of 2026-12-23, offline, nothing deployed: the lock that recognises a dead holder (D6), the Lambda
`rl-data-fn-validate` (`lambdas/validate/`), `tools/send_batch.py` and `ops/drill_result.py`. What they
settled or found:

1. The `MERGE` now writes every column the interface promises to the readers of `stg_events`. Six were
   missing (found by Brief 14), among them `synthetic`: it would have been NULL in every published row, and
   the marts' filter `not synthetic` would have dropped such a row without an error.
2. The validator reads the contracts from `contracts/` in the package: `<type>-v<N>.schema.json` for the
   payload and `envelope-v1.schema.json`. A missing envelope contract is an error, never a quarantine.
   **Brief 11 has to publish both forms.** Until then the tests use `fixtures/validator/contracts/`.
3. A null in a required field goes to the completeness check, not to the contract (section 7). The interface
   allows no null in these fields, so each has the limit 0 and one null blocks the batch.
4. A renamed field is reported twice, as missing and as unknown; the diagnoser names the old name.
5. `ops/drill_result.py` turns the observed rows into a result file and refuses one that contradicts itself.
   It needs two things nobody writes down yet: `make_batch.py` has to give the number of rows that carry the
   fault (`faulty_rows`) and the culprit column. For a rejected batch the first report is the row in
   `ops_quarantine`, not the later status `quarantined`.
6. `t_decision` of the recovery drill: where the time of the owner's approval comes from is open. Check in
   Phase 7 whether GitHub's API gives it; the start of the job is the fallback, a little later.
7. `make_batch.py` computes `content_sha256` again after it has injected the fault. Otherwise the validator
   refuses the batch for its hash, and the drill measures the wrong thing.
8. `tools/package_lambda.py` builds the two zips into `build/`, the same bytes for the same sources. The one
   of `rl-data-fn-validate` cannot be built until Brief 11 publishes the envelope contract. The download of the
   pinned arm64 packages has not been tried.
9. `tools/redact.py` masks evidence before it is committed, and `--check` finds what is left. It has not seen
   evidence from AWS yet. Once `results/data-drills/` holds files, `ci/offline.sh` has to run the check on it.
10. `infra/12-ingest` is written: `validate` and 19 `terraform test` runs pass on a mocked provider, no plan has
   run. The provider reads the partition indexes of every Glue table, so both CI fragments gained
   `glue:GetPartitionIndexes`. `rl-data-fn-validate` has 1769 MB, one full vCPU. At the measured 1.26 ms per row
   200,000 rows take about 252 s of the 300 s; measure it on Lambda before a large batch.
11. Known limit: the merge and the uniqueness check look for an `event_id` only inside the batch's own range of
   `occurred_at`, to scan few partitions. An event delivered again with another `occurred_at` outside that
   range is inserted a second time.
12. The change feed (SHOULD) is prepared in `handover/brief-11/change-feed/` with a seeded generator,
   `tools/build_change_feed.py`: a dimension `dim_drill`, applied in the order of its sequence number. A gap
   holds the feed and fails the run. It is a proposal to Brief 11, with made-up values; nothing produces the
   feed, and the SQL has not run on Athena.
13. `tools/data_drill.py` is written and tested on fake AWS clients only. Where it differs from D16 and D17:
   - It waits for the end of the execution with Step Functions, which is free, and reads Athena only then.
   - An `upstream_outage` run first lands a valid batch of its own and counts from it. The freshness check
     repeats the same finding every five minutes, so a second run would otherwise see the first outage again.
   - `late_data` sends all runs first; one dbt build closes them together. Their files are written after it.
   - `t_decision` is the moment the owner presses Enter, before starting the job, not the approval in GitHub.
     The seconds are therefore a little longer. Approved by the owner on 2026-12-23; it replaces point 6 and D17.
   - A series stops after an aborted run or a pipeline error; `--first-run` continues it.
   - The role's session lasts one hour. Five outage runs take about as long, so run them in two groups.
14. The data contracts (SHOULD) are in `contracts/odcs/`: `stg_events`, the three ops tables and the view, version
   1.0.0, draft, no service level. `ci/contracts.sh` lints them and stops a breaking change without a new major
   version. It needs a job of its own in the shared `ci.yml`, with `BASE` set. `datacontract-cli` has not run on
   them yet.
15. `tools/make_batch.py` builds all 40 variants of the catalogue; each passed the real validator, the checks on
   DuckDB and the diagnoser with the expected outcome, with one seed each. `event_id` is computed before the
   fault, because a blanked key field would otherwise give many rows one ID. The random numbers come from a hash
   of class, variant, seed, source and `now`. It has a generated base of its own. With Brief 11's raw
   fixtures as `--base`, its contracts and our real limits, 36 of the 40 variants gave the expected outcome (one
   seed each, 2026-12-24). The other 4 (`late_data` variant 2, `bad_publish` variant 5, `control` variant 3, `poisoned_record` variant 5) were blocked
   by the distribution check, the problem of point 16. So the drills keep the generated base.
16. Even with 30 batches of history good batches are blocked now and then: 9 of 100 plain ones on the generated
   base, where a batch has 10 numeric fields. A floor for the MAD of 3 percent of the history median gave 0 of
   100 there. **Tested on Brief 11's raw events on 2026-12-23 and not adopted:** of 400 good batches of 20 events
   per field, drawn from them at random, 372 were blocked without the floor and 346 with it. The cause is not the spread: runs
   without a model have 0 tokens and cost 0, so the median of `eval_result` jumps between 0 and the usual value.
   The other fields moved by at most a factor of 7. The drills are not affected, their source has its own
   batches. **Before a source of Brief 11 goes through the pipeline** this needs a decision, for example to
   leave zeros out of the median and to block only from a tenfold change on. This is an idea, not a tested rule.
    **2026-12-25:** the idea is built as an opt-in per source (`median_jump_sources`, `median_jump_factor` in
    `checks/limits.yaml`) and is **off**: the owner decided on 2026-12-29 to leave it off. A simulation on the same events (Python, not the
    SQL): without it 368 to 394 of 400 good batches are blocked, with both changes 0 of 400. The price: about 36 to 46
    percent of shifts by a factor of 10 pass, of 60 almost none, of 1000 none.
    **2026-12-31, on AWS:** in step 6 of the runbook the check blocked 28 of 30 plain batches. A blocked batch never
    enters the history, and the first five published batches had near-equal medians (the demo batch, the same rows
    sent again, one batch that measured the speed, the first two of the series), so the history stayed narrow. The
    owner opted `synthetic_drills` in the same day. The blocked batches stay quarantined. No second history of 30 was sent (the owner's decision of the same
    day, a deviation from D11): the drills started with 5 published batches and their own published ones joined the
    history. An offline simulation with the project's SQL in DuckDB had passed every control and blocked all five variants of `unit_change`.
17. Brief 11 has taken the dbt files over into `brief-11/dbt/` and changed two of them (timestamps for Iceberg, an
   exact percentile). Its copy is the valid one. A batch that dbt loaded before `stg_events_external` is switched
   on has no `published` row, so `rl-data-unpublish` refuses it: corrections of such batches have to come first.
18. The owner's probe of 2026-12-24 (`brief-11/docs/evidence/probe-2026-12-24.json`) needs no change here:
    - Athena returns the nested payload as JSON text without spaces and with keys in lower case. Our SQL
      extracts only lower-case fields and never hashes the payload; the `MERGE` stores this text of Athena, not the
      original bytes. A field renamed only in the case of its letters is
      therefore visible to the validator alone, which reads the object itself.
    - A broken line fails every query over that day unless `ignore.malformed.json` is true, as it is in Brief 11's
      table and in ours. The line then becomes a row of NULLs. No check or `MERGE` meets one from its own batch:
      the validator refuses such a batch first, and the `"$path"` filter leaves out the others.
    - The scan limit ends a query as `CANCELLED`. The state machines are built to treat that as a failed task, after
      their retries. This path has not run on AWS.
19. `docs/runbooks/owner.md` (2026-12-24) has the owner's steps in order, with commands. Writing it showed two gaps, both closed:
    two Terraform tests would have failed as soon as a pull request switched the rule or the freshness check on, and no
    environment had both `boto3` and `jsonschema`, which the live drills need (`requirements-drills.txt`).
20. **The real sources of Brief 11 may enter the pipeline** (owner, 2026-12-24, relayed by the Brief 14 session): `agent_b05`, `agent_b06`,
    `agent_b10`, `drills_b03`, `drills_b04`, `evals_b10`, never `synthetic_volume`. No check was changed. So that no
    hand-made batch can pass as measured data, `rl-data-operator` may now write only the two sources of this brief.
    `tests/test_real_sources.py` runs the 7 raw fixtures of Brief 11 through the validator, the checks and the `MERGE` on DuckDB:
    none is blocked, and events that dbt loaded before are not written again. `agent_b10` has no fixture yet. Events older
    than 30 days are refused. The distribution check stays as in point 16: from the sixth published batch of a source on
    it may block good ones; that decision is open.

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
| GitHub: the owner's account has `projekt41` to `project50`; no repository for Brief 11 yet. | The permissions pull request and the stack need that repository. |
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
| D1 | Batch identity | `batch_id` is 16 hex characters from a seeded generator, opaque: no source, class, date or run number in it. The S3 key carries `source` and `dt` only. `object_sha256` is the SHA-256 of the object bytes (renamed from `content_sha256` after the review: that name is the per-event hash of D3). The same bytes under a new key are `duplicate_object`. The approved interface fixes exactly 16 lowercase hex characters for everybody, and the renderer accepts nothing else. Brief 11's collectors derive theirs from source, day, commit and revision; nobody may rely on that. | The brief: the alert and the batch must not reveal the fault class before the diagnoser ran (Brief 15's leak test). The byte hash is what "same object" means. A derived `batch_id` would leak what the key must not say. |
| D2 | Duplicate object vs duplicate events | `duplicate_object`: `LookupSha` finds the SHA-256 under **another** `batch_id` in `ops_batches`; the execution ends there, no quarantine, no copy. When it finds the batch's **own** row, EventBridge delivered the same event twice: the execution ends in `AlreadyRegistered` and writes nothing, because a later row would hide the real status in `v_batch_status`. The lookup reads the latest status of a batch, so bytes whose batch ended in `error` are new again (D27). Two deliveries so close that neither sees the other's row both run; the lock and the `MERGE` keep the data right, and the second `published` row then reports 0 inserted. `duplicate_batch` (same events, new bytes): passes Validate and Audit, `MERGE` inserts 0 rows, status `published` with `rows_inserted = 0`, `rows_existing = n`; the diagnoser labels it `duplicate_batch` from those numbers. The uniqueness check blocks only an `event_id` that is already published **with a different `content_sha256`**. | The brief tests both cases and records them differently. A repeated event with the same content is harmless; the same ID with other content is corruption. |
| D3 | Per-event hash | Every event carries `content_sha256` in its envelope: SHA-256 of the canonical JSON of the event **without** `content_sha256`, `batch_id`, `source_commit` and `source_path` (`sort_keys`, compact separators, ASCII, UTF-8, lowercase hex; `ops/events.py`, `HASH_EXCLUDED_FIELDS`). The collector computes it (agreed with Brief 11, 2026-12-23; binding once `data-interfaces-v1.md` says so); the generator computes it the same way; the validator recomputes it and rejects a mismatch (`content_hash_mismatch`); the uniqueness check joins on it. Every published row carries it and `batch_id`, both columns of `rl_stg.stg_events` on both targets from Brief 11's first version; the handover is recorded in `brief-11/contracts/CHANGELOG.md`. | D2 needs the hash; the recovery drill needs `DELETE … WHERE batch_id = ?`. The same record in a new batch, or after the pinned commit moved, keeps its hash, so "same events, new object" is exactly a hash match. In SQL the canonical form could not be built the same way on both engines, hence the collector. |
| D4 | Handover of `stg_events` in dbt | Brief 11 ships the macro `stg_events()` (`brief-11/dbt/macros/stg_events.sql`), every downstream model calls it, and a variable (working name `stg_events_external`) that Brief 12 switches on: then the macro returns `source('rl_stg', 'stg_events')` on `athena` and the model `stg_events` is `enabled` on `duckdb` only. | Offline CI still builds from the fixtures; on Athena dbt never writes the table again. The switch is one variable in Brief 12's handover pull request, not a rewrite of Brief 11's models. |
| D5 | Ops tables | `rl_ops.ops_batches` is an **append-only status log**: one row per transition (`received`, `validated`, `audited`, `published`, `quarantined`, `duplicate_object`, `error`, `unpublished`) with `recorded_at`; `rows_deleted` is set on `unpublished` rows only; the current status is the latest row (view `rl_ops.v_batch_status`, created by the migration). `ops_dq_results`: one row per check, event type, column and metric (schema, timeliness and distribution write several metrics). `ops_quarantine`: one row per quarantined batch. All three Iceberg, created by `ops/migrations/0001_ops_tables.sql` through `tools/migrate.py` (idempotent `CREATE TABLE IF NOT EXISTS`), run as a step of `dbt-deploy.yml` before `dbt build`, and by the owner for the skeleton. This migration runner creates every table and view in `rl_ops` (Brief 15's `ops_actions` too, asked for by that session on 2026-12-23), with **one exception agreed with Brief 11**: its release record `rl_ops.ops_releases` is a dbt model (append, built by `dbt-deploy.yml`), because dbt creates Brief 11's Iceberg tables. `tools/migrate.py` takes several `--dir` folders (`brief-NN/ops/migrations/`) and runs all files in filename order; file names start with a repository-wide sequence number (`0001_` is Brief 12's), and a duplicated number stops the run. `rl-data-ci-dbt` gets the Glue and S3 rights on `rl_ops` (`bootstrap/policies/rl-data-ci-dbt.brief-12.json.tftpl`). | No `UPDATE` on Iceberg for status changes (fewer commit conflicts, full timeline for Brief 15's `get_batch_summary`). The brief: created by a migration, not by dbt. One owner for the database keeps the DDL reviewable and the teardown (`DROP TABLE` in reverse order) knowable. |
| D6 | Lock | DynamoDB `rl-data-locks`, item `pk = "lock#rl_stg.stg_events"` with `holder` (execution name), `holder_arn` (execution ARN), `batch_id`, `acquired_at`, `expires_at` (one hour). *Approved by the owner and built, 2026-12-23.* Both `rl-data-ingest` and `rl-data-unpublish` take it with the same states. Acquire: `PutItem` with `attribute_not_exists(pk) OR holder = :me`; the second half makes a repeated put harmless when the answer to the first one was lost. A held lock is counted (`CountLockAttempt`, `States.MathAdd`), read (`GetItem`, consistent) and its holder looked up with `aws-sdk:sfn:describeExecution` (`METADATA_ONLY`, so the holder's input and output stay out of the state). Holder `FAILED`, `TIMED_OUT`, `ABORTED` or `SUCCEEDED`: the item is deleted under the condition `holder_arn = :dead` and the lock taken at once. Any other status, `RUNNING` and `PENDING_REDRIVE` included: wait 20 s, however old the item is. Only when the status cannot be read does the clock decide: the item is deleted if `expires_at` lies before the time at which this execution registered. After 45 rounds (15 minutes) the batch gets the status `error`, reason `lock_timeout` (not quarantine: the data was not judged). Release: `DeleteItem` with condition `holder = :me`. The locked section (Publish, count check, snapshot, `published` row) is one `Parallel` branch whose `Catch` leads to `ReleaseLockOnError` → `error` row → `Fail`. Lock times are written into the `published` row (`lock_acquired_at`, `lock_released_at`): these are the saved lock records of the SHOULD item. The table's own TTL stays **off**, because it deletes by the clock alone. A `Catch` on `States.ALL` does not catch `States.Runtime`, so a holder can still end without releasing; the next batch now clears that. To keep it rare, the states inside `LockedSection` read only the results of `ResultSelector`s, never an optional field, and `tests/test_statemachine_dataflow.py` lists the allowed roots. **What is left:** since 2026-12-31 (D8) nothing stops the Athena query of an aborted or failed execution, so its `MERGE` or `DELETE` may still finish after the next batch cleared the lock; the runbook says to stop it or wait for it; and a redrive of an execution that ended inside the locked section would write without the lock, so the runbook forbids it | One writer per published table. The graph test proves every path releases. Ops-table inserts are not locked; the retry rule (D8) is their second line, and the SHOULD concurrency test shows whether that is enough. A stale lock is recognised by its dead holder, not by the clock, so a long legitimate run is never stolen from. `tests/test_machine_runs.py` plays both machines against a dead, a running, an unreadable and a faster holder. |
| D7 | Two Lambda functions, two actions | `rl-data-fn-validate` is called twice: `action = register` (stream the object, SHA-256, bytes, rows, parse the key, min and max `occurred_at`) and `action = validate` (envelope schema, per-type JSON Schema from the vendored `contracts/`, duplicate `event_id` in the batch, allowed sources, size limits, key parts match the envelope's `source` and the date of `occurred_at`). It returns counts, hashes and at most 5 error samples of 200 characters: never rows. A third action, `render`, returns the SQL text of one statement (`kind`) or of all statements whose values are known at that point (`set`, D28) (the checks through `ops/render_check.py`, the status rows, the SHA lookup, the merge, the counts, the snapshot read, the summary, the quarantine row, the removal) from templates vendored in the zip; the state machine definition holds no SQL, and the DuckDB tests render with the same code. `rl-data-fn-diagnose` wraps `ops/diagnose_rules.py` (the same module the tests run). Python 3.12 on arm64 (approved for all briefs on 2026-12-23; the brief says 3.13), zip, outside the VPC, logs 7 days. | The brief names exactly these two functions. Two actions keep Register (cheap, before the duplicate decision) apart from Validate. Rendering in Python, not in Step Functions intrinsics or Terraform, keeps one tested renderer for both engines and no SQL built by string tricks in the definition. |
| D8 | Athena from the state machine | Every query runs in workgroup `rl-data-ingest` as a `Parallel` state of one branch: `athena:startQueryExecution`, then `athena:getQueryExecution` every 2 s until the query has ended (changed on 2026-12-31: `.sync` noticed the end only about once a minute, so a batch took 12 minutes), followed by `athena:getQueryResults` where a value is needed. Writes (`INSERT`, `MERGE`) retry `States.TaskFailed` 3 times with backoff 2.0 from 10 s: that covers Iceberg commit conflicts, and a repeated `MERGE` after a timeout is a no-op by construction. Reads retry twice. Lambda states have `TimeoutSeconds` 300, each Athena call 60; a query itself is bounded by Athena. | A failed query ends the branch with `Athena.QueryFailed`; a retry cannot read the message, so it retries every failure, and a real SQL error simply fails again. |
| D9 | Checks as single SQL files | `checks/<name>.sql` is one `SELECT` that returns rows of `(check_name, event_type, column_name, severity, failing_rows, row_count, metric_name, metric_value, limit_value)`; `severity` is `block` (a failed block check), `warn` (a failed warn check), `pass` (ran, within limits) or `info` (a metric row), decided in the SQL. Placeholders in Terraform's own syntax, `${batch_id}`, `${source}`, `${dt}`, `${landed_at}`, `${occurred_min}`, `${occurred_max}`, the four table names and every limit of `checks/limits.yaml`, are filled by `ops/render_check.py` (regex substitution, no Jinja); every value passes an allow list (hex, identifier, date, ISO timestamp, number) before it enters the SQL. Per-field blocks (`schema`, `completeness`, `distribution`) are generated from `event_types` in `limits.yaml` with `<name>.field.sql` sub-templates. Audit runs, per check, `INSERT INTO rl_ops.ops_dq_results SELECT … FROM (<rendered check>)`: compute and record in one query; `RunSummary` counts `block` and `warn` rows. The DuckDB harness loads four macros (`json_extract_scalar`, `approx_percentile`, `from_iso8601_timestamp`, `array_join`) from `checks/duckdb_compat.sql` and sets the session to UTC, so the file is byte-identical for both engines; CI parses every rendered check in the Trino dialect with `sqlglot`. | The brief: the same file for DuckDB tests and Athena. Writing from the check query saves a round trip through the state. `json_extract(...) IS NULL` means the key is missing (schema), while a JSON `null` is present (completeness): that is what keeps `null_explosion` apart from `schema_drift`. |
| D10 | Reading the batch in place | Every check and the `MERGE` source select `FROM rl_raw.events WHERE source = '{{ source }}' AND dt = '{{ dt }}' AND "$path" LIKE '%/batch={{ batch_id }}/%'`. No DDL per batch; no check scans `rl_raw.events` without `source` and `dt`. | The brief's pitfall. Partition projection prunes to one day of one source. |
| D11 | Distribution check and history | Audit always writes the batch's per-field `median` (and count) to `ops_dq_results` as metric rows. The distribution check compares the batch median of each numeric field with a declared unit against the median and the MAD of the medians of the last `history_batches` (30, approved by the owner on 2026-12-23; 5 before) published batches of the same source **read from `ops_dq_results`**, not recomputed from `stg_events`. Robust z = 0.6745 × (x − median) / (MAD × √(usual batch rows / this batch's rows)), the MAD never narrowed, with `mad_floor` when MAD is 0; `z_limit` 3.5 (Iglewicz and Hoaglin). Fewer than `min_history` (5) published batches → severity `warn` with `metric_name = 'insufficient_history'`. The README says for which runs this applied. Numeric fields with units are listed per event type in `checks/limits.yaml`, from `data-interfaces-v1.md`. | The brief's pitfall: the check needs history; the first batches warn, not block. History from the ops table costs 10 MB per query instead of a scan. The size factor was added when the first fixtures blocked a 23-row batch for sampling noise: the history MAD is the spread of medians of 100-row batches, and a smaller batch's median wanders more by about 1/√rows. With 5 batches the MAD itself is too uncertain: in a simulation with independent normal medians a good batch was blocked in 11.5 percent of cases per field, with 30 in 0.6 percent. Between 5 and 29 batches the rate lies in between, so a drill session starts with plain batches. |
| D12 | Publish | `MERGE INTO rl_stg.stg_events t USING (<batch select>) s ON t.event_id = s.event_id AND t.occurred_at BETWEEN TIMESTAMP '{{ occurred_min }}' AND TIMESTAMP '{{ occurred_max }}' WHEN NOT MATCHED THEN INSERT (…)`. Before the merge: `existing = count(event_id of the batch already in stg_events within that range)`; after: `after = count(stg rows of these event_ids)`; the check is `after = rows` and `rows_inserted = after − existing`. Then the newest `snapshot_id` from `"rl_stg"."stg_events$snapshots"` (and the one before it) go into the `published` row with `landed_at`, `published_at` (the merge query's completion time), `occurred_min`, `occurred_max`. | The partition predicate on the target (pitfall: `MERGE` without it scans the table). Counts come from queries, not from the DML's return value. The snapshot IDs are the recovery drill's time-travel proof. Open (review, section 6): whether a `MERGE` that inserts nothing creates a new Iceberg snapshot; Phase 0 checks it on the skeleton, and the `published` row records `snapshot_before = snapshot_after` if it does not. |
| D13 | Quarantine | `aws-sdk:s3:copyObject` of the exact version to `quarantine/<same suffix>`; `INSERT` into `ops_quarantine` with the failed checks and the stage (`validate` or `audit`); `rl-data-fn-diagnose` with the failed checks and their numbers; `quarantined` row in `ops_batches` with `label`, `label_table`, `label_column`. The execution **succeeds**: quarantine is a handled outcome; `Fail` is for errors. A second external table `rl_raw.quarantine_events` over `quarantine/` (same projection) lets Brief 15's `get_column_stats` read a quarantined batch. | The brief: copy, write, diagnose, set the status. Nothing before the diagnoser names the class. |
| D14 | Freshness (`upstream_outage`) | A second, tiny state machine `rl-data-freshness` (Standard): one Athena query for the newest `landed_at` per source from `ops_batches`, a `Choice` against `freshness_window_seconds` (session value, minutes, from `checks/limits.yaml` rendered into the definition), then `rl-data-fn-diagnose` and an `ops_dq_results` row (`check_name = 'freshness'`, `batch_id` null, `column_name = source`). EventBridge Scheduler `rate(5 minutes)`, **disabled by default**, switched on for a session by a variable, like Brief 11's table care. SHOULD: publish to the lab's alert topic. *Approved by the owner, 2026-12-23 (R-D):* the Phase 0 probe asks `scheduler:ListSchedules`; if the Free plan account refuses the Scheduler, the schedule becomes a classic EventBridge rule with `schedule_expression = rate(5 minutes)` (`events:PutRule`, already in the apply fragment) and `rl-data-events-ingest` trusts `events.amazonaws.com` only. The probe shows only that the service answers; whether a schedule may be created shows at the first apply. Nothing has to be prepared for the fallback: the role trusts both services today. | The brief: detected by the scheduled freshness check; a target in hours is meaningless for a session-only pipeline. No third Lambda. A scheduled rule does the same job without a service the account may not have. |
| D15 | Batch generator | `tools/make_batch.py --fault <class> --variant <n> --seed <s> [--source <name>]` builds from `fixtures/raw/` with `random.Random(seed)`, canonical JSON (`sort_keys`, fixed separators, `ensure_ascii`), LF, and prints the SHA-256. It writes a folder with `events.ndjson` and `batch.json` (the fields `tools/send_batch.py` checks, plus `drill` with class, variant, seed, `faulty_rows` and `culprit_column`, which never leaves the machine). Event IDs of a drill batch are derived from `(seed, variant, index)` so they never collide with the fixtures' published events — except `duplicate_batch`, which re-sends the events of a batch the runner published first in the same run. `control` draws a valid but unusual shape (few rows, one event type, values shifted below `z_limit`). `bad_publish` shifts one numeric field inside the allowed range. *Approved by the owner, 2026-12-23 (Q8, Q9):* each class has **5** variants, described one by one in `drills/data/catalogue.yaml`, so Brief 15 gets five distinct tasks per class. `unit_change` keeps the brief's factor 1,000 and varies the field, the share of the rows and the batch size; all variants use one source, so the source does not vary. Drill batches go to a dedicated source **`synthetic_drills`** (default of `--source`), listed in `allowed_sources` and in Brief 11's partition-projection enum; Brief 11's marts exclude it through a dbt variable (`excluded_sources`), so drill rows never reach `mart_gate_summary` or `mart_drill_slo`; `stg_events` keeps them (the recovery drill and Brief 15 need them). The catalogue carries one class that is not Brief 12's, in its own section `foreign_classes`: `poisoned_record` (owner `brief-15`), a valid batch in which one text value carries an instruction and a canary string; the pipeline publishes it (`nothing_wrong`), and it has no result file here. Its text needs a field that Brief 11's contracts forbid everywhere else, so it uses the event type `synthetic_note`, allowed only in `synthetic_drills`; variant 5 of `control` sends harmless notes, so the type does not give the class away. | The same arguments give the same bytes on Windows and Linux. Variants give Brief 15 its 5 tasks per class. A separate source keeps the lab's real marts clean without deleting anything; the enum change is one line in Brief 11's projection. |
| D16 | Drill runner | `tools/data_drill.py --class <c> --runs <n> [--seed-base]` with `rl-data-operator`: sends the batch (`send_batch.py`), records `t_sent`, finds the execution by its input key (`ListExecutions` + `DescribeExecution`, free calls), polls `v_batch_status` through workgroup `rl-data-ingest` every 15 s (10 MB minimum each), and writes `results/data-drills/<utc>-<class>-<run>.json` only when the final status is in. Detection time: the `recorded_at` of the first `quarantined` or warning row, or the freshness finding. `upstream_outage` runs send nothing and wait for the freshness row: their "batch" is the absent one (`batch_id = null`, `source` and the window in the result file, evidence `ev:freshness:<source>`), and Brief 15's task for that class names the source and the window, not a batch. **Gap, to settle in Phase 5:** the state machine calls the diagnoser only for quarantined batches, as the brief says, so a published batch (`late_data`, `duplicate_batch`, `control`, `bad_publish`) has no label in `ops_batches`. Plan: the runner calls the same pure function `diagnose()` on the batch's rows from `ops_batches` and `ops_dq_results` after the final status, and the result file records `label_source` (`pipeline` or `runner`). *Approved by the owner, 2026-12-23:* the `late_data` class also measures "marts corrected by the next build". The runner reads Brief 11's release record `rl_ops.ops_releases` (`brief-11/PLAN.md`, 10.5: one row per successful `dbt build`, also the rebuild after a removal, with `started_at` and `finished_at` in UTC; the row appears a little after the build ended, so the runner keeps waiting while there is none) and records `t_marts_corrected`, the end of the first build that **started** at least 60 s after `t_final` (a build already running may not have read the batch, and the two times come from two clocks, the GitHub runner's and Athena's), and `seconds_to_mart_correction`. The owner triggers that build as a step of Session B, so the seconds are a waiting time. The run stays open until then and its file is written once, complete; closed without a build, both fields are null. What this does not show: Brief 11's marts leave `synthetic_drills` out (D15), so the build is proven, not a changed number in a mart. It never deletes anything; an aborted run is written with `final_status = 'aborted'`. **Live runs need a flag:** `data_drill.py` and `send_batch.py` create an AWS client only when `--operator-profile <profile>` is on the command line, and they ignore `AWS_PROFILE`. Their parsers take no shortened flags (`allow_abbrev=False`, as in `migrate.py`), so a rule cannot be missed by accident. Without the flag they build the batch, print what they would do and stop. So the permission rules can deny exactly the live command, and the tests, which call the functions with a fake client, stay free. | The brief. The result file may name the class because it is written after the diagnoser's label exists; the batch and the ops rows never do. The brief's row for `late_data` says "accepted, flagged late, marts corrected by the next build": the first two are measured, and of the third the build after it. |
| D17 | Recovery drill `bad_publish` | A GitHub workflow `unpublish.yml` (`workflow_dispatch`, inputs `batch_id` and `reason`, environment `data`, role `rl-data-ci-dbt`): `DELETE FROM rl_stg.stg_events WHERE batch_id = ? AND occurred_at BETWEEN …` (range from the `published` row), an `unpublished` row with the new snapshot ID, then `dbt build --target athena --select <marts downstream>`. The owner's approval click is `t_decision`. The runner's `recover` subcommand records the time-travel proof (`SELECT count(*), sum(...) FROM rl_stg.stg_events FOR VERSION AS OF <snapshot_before>` against the current table), waits for the corrected batch's `published` row, and writes `seconds_decision_to_correct_data`. *Approved by the owner, 2026-12-23 (Q6), and replacing the sentences above where they differ:* the `DELETE` runs **under the lock**: the state machine `rl-data-unpublish` (`infra/12-ingest/unpublish.asl.json`, role `rl-data-sfn-ingest`, same lock item) looks the batch up, takes the lock, counts, deletes with the partition predicate, checks that no row is left, reads the snapshots, releases and writes the `unpublished` row with `rows_deleted`. So `stg_events` still has one writer. It accepts a `published` batch that inserted rows and a batch in `error` whose rows are public; anything else ends as `NotRemovable` before the lock. A failure writes no row, because an `error` row would hide `published`; a second start finishes the work. The GitHub side only starts it and rebuilds: a job `unpublish` (`workflow_dispatch`, inputs `batch_id`, `reason`, environment `data`) that runs as `rl-data-ci-dbt`, calls `states:StartExecution` and `DescribeExecution` on `rl-data-unpublish` and then `dbt build --select <marts downstream>`. Because Brief 11 binds `rl-data-ci-dbt` to the file `dbt-deploy.yml` (`job_workflow_ref`), that job lives in **`dbt-deploy.yml`**, not in a separate `unpublish.yml`: agreed with Brief 11 on 2026-12-23 (its point S5, approved by the owner). Brief 11 writes the job. *Approved by the owner, 2026-12-23, as a second way:* Brief 15's state machine `rl-data-action` may start `rl-data-unpublish` too, only for a published batch with the diagnosis `poisoned_record` and only after the owner's approval in the environment `data-ops`. Brief 15 enforces both conditions; `rl-data-unpublish` does not know who started it and checks only that the batch can be removed. It does not rebuild the marts: they hold the removed rows until the next `dbt build` (not for `synthetic_drills`, which the marts leave out, D15). | `rl-data-operator` cannot delete anything and `rl-data-ci-dbt` already writes `stg_events`'s prefix; the approval in GitHub is the lab's pattern for a change to data. The lock rule (D6) would be broken by a `DELETE` from a workflow runner; a state machine under the pipeline's role keeps it. |
| D18 | Diagnoser | `ops/diagnose_rules.py`: pure function `(batch summary, check results, validation result) → {label, table, column, rule}`. Order of rules as coded: `upstream_outage` (freshness finding), `schema_drift` (validation schema failures, then the schema check), `duplicate_batch` (duplicate `event_id` inside the batch), `null_explosion` (completeness block), `duplicate_batch` (uniqueness conflict), `unit_change` (distribution block), `late_data` (timeliness block), `unknown` (other validation failure; quarantined with no matching rule), `late_data` (timeliness warn), `duplicate_batch` (published, 0 inserted, all existing), else `nothing_wrong`. Blocks are considered in check precedence schema → completeness → uniqueness → distribution → timeliness. Tests on recorded check results in `fixtures/dq/`. The Lambda imports the same module. | Brief 15 measures an agent against exactly this. Labels are the brief's seven plus `unknown` (D24). |
| D19 | Roles | New runtime roles under `/rl/data/`: `rl-data-sfn-ingest` (Athena on workgroup `rl-data-ingest`, Glue read on `rl_raw`/`rl_stg`/`rl_ops` and `UpdateTable` on `rl_stg.stg_events` and the `rl_ops` tables, S3 read `incoming/`, write `quarantine/`, read and write the lake prefixes of `stg_events` and `rl_ops`, the results bucket, DynamoDB `GetItem`/`PutItem`/`DeleteItem` on `rl-data-locks`, `states:DescribeExecution` on the executions of the two machines that take the lock (D6), `lambda:InvokeFunction` on the two functions), `rl-data-fn-validate` (`GetObject`, `GetObjectVersion` on `incoming/`, logs), `rl-data-fn-diagnose` (logs), `rl-data-events-ingest` (`states:StartExecution` on `rl-data-ingest` and `rl-data-freshness`, never on `rl-data-unpublish`), `rl-data-operator` (owner; `PutObject` on `incoming/`, `GetObject` on `incoming/` and `quarantine/`, Athena on workgroup `rl-data-ingest`, Glue and S3 read for `rl_ops` and `rl_stg`, `states:ListExecutions`, `DescribeExecution`, `GetExecutionHistory` on the three machines). No `Deny` anywhere (Brief 6's rule: statements are `Allow` only): what the operator must not do (`s3:DeleteObject*`, `s3:PutObject` outside `incoming/`, `states:StartExecution`) it simply lacks, and `tests/test_policies.py` plus the `tftest` fragment assert the absence. All five roles live under `/rl/data/` (`docs/lab-settings.md`). `rl-data-ci-apply` and `-ci-plan` gain the exact actions for Step Functions, Lambda, EventBridge, Scheduler, DynamoDB, the workgroup and `logs`, on exactly named resources (security finding of 2026-12-23: with `function:rl-data-*` the apply role could change the code of another brief's function and so act under its role) and without `lambda:AddPermission`; `states:ValidateStateMachineDefinition` needs `Resource: *` in both, because the AWS provider calls it during every plan that changes the definition and AWS defines no resource type for it. `iam:PassRole` stays in Brief 11's base policy, one statement per service with exact roles, derived from `trust` in `bootstrap/roles.yaml`; the pairs of this brief are in `bootstrap/policies/README.md`. Each policy is a template in `bootstrap/policies/`; `tests/test_policies.py` checks the rules, Brief 11's bootstrap writes the golden files. `rl-data-ci-dbt` gains `rl_ops` (D5) and `states:StartExecution`/`DescribeExecution` on `rl-data-unpublish` (D17). Only it and the role of Brief 15's `rl-data-action` may start that machine. What Brief 12 adds to `rl-data-ci-apply` and `rl-data-ci-plan` becomes a managed policy of its own (6,144 characters each); what it adds to `rl-data-ci-dbt` is merged into that role's one inline policy (10,240 for all briefs). The test keeps every file under 4,096. | The brief. `rl_stg` read for the operator goes beyond "the `rl_ops` tables": the acceptance check "row count unchanged" needs it (noted as a deviation). One policy, one golden file per role is the lab's rule. |
| D20 | Landing | `tools/send_batch.py <folder of make_batch.py> --bucket <raw bucket> --operator-profile <profile>` checks the folder (`events.ndjson` and `batch.json`), refuses a key the EventBridge rule would not match, and puts with `IfNoneMatch = '*'`, so an existing key is never overwritten (confirm boto3 support in Phase 0; otherwise `head_object` first). The bucket is versioned; the pipeline reads the exact `version-id` from the event. | The brief: objects under `incoming/` are never changed. |
| D21 | Lag | `published` rows hold `landed_at` (event `time`), `published_at`, `occurred_min`, `occurred_max`. dbt model `mart_ingest_lag` over the source `rl_ops.ops_batches` (fixture `fixtures/ops/ops_batches.ndjson` for DuckDB), grain `source × dt` (UTC day of `landed_at`; the `dt=` part of the key is the day of the events in Brief 11's draft), taking the last log row per batch as its final status: `batches`, `published`, `quarantined`, `duplicate_objects`, `errors`, `unpublished`, `in_flight`, `lag_p50_seconds`, `lag_p95_seconds`, `lag_max_seconds` (over published batches, `published_at − landed_at`), `last_landed_at`, `last_published_at`. Percentiles through `xdb_percentile` (`approx_percentile` on Athena, `quantile_cont` on DuckDB). *Note (review, X4):* Brief 14's `srv_ingest_lag` wants a row per batch: it reads `rl_ops.v_batch_status` (or `ops_batches`) directly, which the handover's `rl_ops.yml` already exposes as a source; the aggregate mart stays as the brief asks. Brief 14's `srv_data_drills` needs the drill results in the lake, not in Git. *Approved by the owner, 2026-12-23 (Q10):* each committed result file becomes one event `data_drill_run` (the name Briefs 11 and 14 already use) in the source `data_drill_results`, and Brief 12 writes the collector. Built so far: `ops/drill_event.py` (result file → payload, no free text) and the contract proposed in `handover/brief-11/contracts/`. `tools/collect_results.py` adds the envelope with Brief 11's library and writes batches for `tools/send_batch.py` (2026-12-24). Not into `synthetic_drills`: the payload names the fault class. | The brief: the mart states the number of batches next to the percentiles. The day grain gives Brief 14 "did anything land today" without a second model. A result file in Git is for the README; a serving table needs the lake. |
| D22 | Results table and postmortem | `tools/data_results_table.py` rewrites the README table between markers from `results/data-drills/*.json` with `--check` in CI (Brief 3's pattern), columns exactly as the brief; a blocked control is a row "false alarm", never removed. Postmortem `postmortems/data-0001-<class>.md` in Brief 3's template, with the sections renamed for data (Detection → "Which check caught it", Diagnosis with the runbook → "Diagnosis with the diagnoser and the ops tables"). ADR `docs/adr/0002-audit-before-publish.md`. | The brief. |
| D23 | Timeliness against landing | The timeliness check compares `occurred_at` with `${landed_at}` (the S3 event time), not with the clock: later than landing + `future_tolerance_seconds` (300) blocks, older than `max_age_seconds` (30 days) blocks, older than `late_window_seconds` (1 day) warns (`late_data`). | A test on a fixture is deterministic, and a replayed batch is judged as it was when it landed. Older history has its own procedure (runbook, step 8). The catalogue's "events three days old" is a warn, accepted and flagged, as the brief expects. |
| D24 | The label `unknown` | The diagnoser returns the brief's seven labels, plus `unknown` for a quarantined batch whose recorded failures match no rule (a size limit, an unlisted source, a check nobody wrote a rule for). A quarantined batch is never `nothing_wrong`. | Brief 15's proposal schema has the same value; a rule set that forces one of seven names onto every failure would be measured as wrong where it is only silent. |
| D25 | EventBridge rule filter — *Approved by the owner, 2026-12-23* | The rule on `Object Created` matches only `detail.object.key` as one wildcard per source in `allowed_sources`, `incoming/source=<s>/dt=*/batch=*/events.ndjson` (a prefix and a suffix as two entries would be joined by OR and let the quarantine copy through), `detail.reason` in `PutObject`, `CompleteMultipartUpload` and `detail.object.size` ≤ `max_object_bytes` (numeric match). The copy to `quarantine/` and Brief 11's loads outside the listed sources never start an execution. `infra/12-ingest/event_pattern.json.tftpl`, `tests/test_event_pattern.py`. An object above the limit starts nothing and leaves no record, so `send_batch.py` refuses it before sending. The sources Brief 11 loads with `load_raw.py` (`drills_b03`, `evals_b10`, …) start the pipeline only once Brief 11's Session B (parity, the synthetic million) is finished: section 4. *Changed on 2026-12-24:* the owner let the six real sources in (point 20). They are in the list now; until Session B is over the switched-off rule keeps them out. | Without a filter every object under the bucket, the quarantine copy included, would run the pipeline; with the list, a new source is a one-line change in `limits.yaml` and an apply. |
| D26 | Terraform root `12-ingest` (`docs/lab-settings.md`) | `backend "s3" {}` with values from the gitignored `backend.hcl`: bucket `tfstate-<ACCOUNT_ID>-eu-north-1`, key `project51/brief-12/12-ingest/terraform.tfstate`, `encrypt` and `use_lockfile` true. Terraform `~> 1.17`, AWS provider `>= 6.75.0, < 7.0.0` locked at 6.75.0. Tags `Project = aws-reliability-lab`, `Repo = project51`, `ManagedBy = 12-ingest`. Inputs from Brief 11's stack by **name**, not by remote state: `data.aws_s3_bucket` for the raw, lake and results buckets, `data.aws_iam_role` for the five roles, the Glue database names as variables with defaults. Teardown in `docs/runbooks/teardown.md`: schedule off, rule disabled, `terraform destroy` (workgroup with `force_destroy`, DynamoDB table, functions, machines), then the owner's `DROP TABLE` of `rl_ops` tables and of `rl_raw.quarantine_events` and the emptying of `quarantine/` and the ops prefix, before Brief 11's `11-lake` goes. | A stack that reads another stack's state needs its bucket rights and breaks when the other stack's outputs move; names are stable and already fixed by the briefs. |
| D27 | A batch in `error` can be sent again — *Approved by the owner, 2026-12-23* | `LookupSha` reads `v_batch_status`, not `ops_batches`: an object whose bytes match a batch whose **latest** status is `error` is a new batch (new key, new `batch_id`, same bytes); every other latest status (in flight, `published`, `quarantined`, `duplicate_object`, `unpublished`) makes it `duplicate_object`. The runbook says: re-send under a new key, never overwrite (D20). **Note, 2026-12-23:** in the approved interface every event carries its `batch_id`, equal to the one in the key. So a batch that is sent again always has new bytes (a raised `revision`; for a drill another seed) and is never taken for a duplicate; unchanged bytes under another key pass this lookup only to be refused by the validation. The rule stays as it was approved: it does no harm and holds for both. | A lock timeout or an Athena outage must not make a good batch unprocessable; an unpublished batch must not come back by accident. |
| D28 | Fewer calls per batch — *Approved by the owner, 2026-12-23* | The first version made 17 Lambda calls, 15 Athena queries and about 48 transitions for a published batch. Now `render` is called **three times**: after Register (lookup, status rows up to `validated`, the five checks, the summary), after the audit (`audited` row, counts, merge, snapshot) and after the release (the `published` row). The state carries a `sql` map; `tests/test_machine_runs.py` measures it and holds it below 150 kB for 112 fields. The Audit `Map` runs with `MaxConcurrency` 3. Because the list of checks now comes from the Lambda, `AllChecksRan` refuses to go on unless the fifth check has run. Result: 5 Lambda calls, 15 queries, 37 states; the wall time per batch is expected to fall from about 3 min to about 2 min and is measured in Session A. | Cost is unchanged (fractions of a cent); time is the brief's "two sessions". Rendering stays in Python, not in intrinsics. |

---

## 4. Prerequisites and owner-only tasks

### Before session A (owner)

- Brief 11 applied: bootstrap roles, `infra/11-lake/`, first live build; `fixtures/raw/`, `contracts/`
  and the dbt project merged on `main`.
- **Brief 11's Session B finished** (parity load, the synthetic million) before Brief 12's Phase 3
  switches the EventBridge rule on (review, X6): once the rule exists, every object of a listed
  source under `incoming/` runs the pipeline. Until then the rule stays off
  (D25, point 20).
- Brief 11's partition-projection enum of `source` includes `synthetic_drills` (D15); Brief 11's
  marts exclude it.
- The repository is `pdobesh/project51`, public (settled 2026-12-23), so environment `data` and
  the required check are available.
- `data-interfaces-v1.md` and `reference-data-stack.md` available in that tree.
- Owner profile for `rl-data-operator`, in the pattern Brief 11 uses for owner roles.

### During the brief (the brief's "Steps for the owner")

- Merge and apply the permissions pull request (`bootstrap/`), run the probe again.
- Approve the apply of `infra/12-ingest/` and the first `dbt-deploy` with the migration step.
- Run the skeleton demo (one good, one renamed-field batch).
- Switch on the freshness schedule for session B; switch it off at the end.
- Run the drills: every class at least five times, the control ten, the recovery drill three times
  (approve three `unpublish` runs in environment `data`). Trigger one `dbt-deploy` after the last
  `late_data` run is published (the "marts corrected" measurement, D16); a build started earlier does not
  count. Read every result file once.

Claude: everything else, with `claude-ro` for checks and `terraform plan -lock=false`. Claude never
applies, never assumes `rl-data-operator`, never runs a drill.

---

## 5. Repository layout (new or changed for Brief 12)

Where the code lives (Q1, settled): everything Brief 12 owns is under `brief-12/` of the shared
repository `project51`, with the paths below relative to that folder. Brief 11 owns the shared files
and reads Brief 12's inputs from here (`brief-11/PLAN.md`, 10.4). Only the dbt files have to move into
`brief-11/dbt/`; they wait under `handover/brief-11/` and the tests run against those copies. Paths that
mention `dbt/`, `contracts/`, `fixtures/raw/` below mean Brief 11's folders unless prefixed.

```
bootstrap/roles.yaml                                  the five runtime roles: description, trust (D19)
bootstrap/policies/<role>.json.tftpl                  their policies
bootstrap/policies/<role>.brief-12.json.tftpl         statements for rl-data-ci-apply, -ci-plan, -ci-dbt
bootstrap/policies/README.md                          the rules, what the shared bootstrap has to provide
ci/offline.sh                                         the job `brief-12` of the shared ci.yml (no AWS)
requirements-ci.in  requirements-ci.txt               pinned and hashed
probe.yaml                                            read calls for the shared probe
handover/README.md                                    where each input for Brief 11 lies
handover/brief-11/dbt/macros/stg_events.sql                             the macro with the stg_events_external switch (D4)
handover/brief-11/dbt/macros/xdb/xdb_percentile.sql                     approx_percentile / quantile_cont
handover/brief-11/dbt/models/sources/rl_ops.yml                         sources rl_ops.* and rl_stg.stg_events
handover/brief-11/dbt/models/marts/mart_ingest_lag.sql  + .yml          the lag mart (D21), tests, unit test
handover/brief-11/fixtures/ops/ops_batches.ndjson                       status log of seven batches for DuckDB
handover/brief-11/fixtures/ops/ops_dq_results.ndjson                    check results of the same batches
handover/brief-11/contracts/*.schema.json              payloads data_drill_run and synthetic_note (D15, D21)
contracts/CHANGELOG.md                                handover of stg_events; columns batch_id, content_sha256
contracts/odcs/stg_events.odcs.yaml                   SHOULD: one data contract per published table
checks/schema.sql  completeness.sql  uniqueness.sql  timeliness.sql  distribution.sql
checks/limits.yaml                                    null-rate limits, late window, z limit, history, fields with units
checks/duckdb_compat.sql                              macros that make the files run on DuckDB
checks/README.md                                      the check contract (D9)
ops/render_check.py                                   placeholder substitution
ops/diagnose_rules.py                                 the rule diagnoser (D18)
ops/migrations/0001_ops_tables.sql                    three Iceberg tables + v_batch_status
ops/drill_event.py  tools/collect_results.py          result file -> payload; committed results -> batches (D21)
ops/drill_result.py                                   observed rows of one drill -> result file (D16)
ops/duckdb_harness.py                                 loads fixtures, runs a check, returns rows
lambdas/validate/handler.py  lambdas/validate/validator.py   (vendors contracts/ at package time)
fixtures/validator/                                   one good batch, an envelope contract and a made-up event type
lambdas/diagnose/handler.py                           imports ops/diagnose_rules.py
infra/12-ingest/{main,iam,lambda,dynamodb,events,athena,glue,outputs,variables}.tf
infra/12-ingest/statemachine.asl.json                 templatefile; the graph test reads the same file
infra/12-ingest/unpublish.asl.json                    removal of one batch under the lock (D17)
infra/12-ingest/freshness.asl.json
infra/12-ingest/event_pattern.json.tftpl              which objects start the pipeline (D25)
infra/12-ingest/tests/*.tftest.hcl                    mocked provider: names, tags, retention, workgroup limit, schedule off
dbt/models/staging/stg_events.sql                     Brief 11's model; gains enabled = not var('stg_events_external') (D4)
dbt/snapshots/…                                       SHOULD: change feed snapshot
fixtures/dq/*.json                                    hand-made check results for the diagnoser
tools/make_batch.py  tools/send_batch.py  tools/data_drill.py  tools/migrate.py  tools/data_results_table.py
drills/data/catalogue.yaml                            one entry per class (section 7)
drills/data/README.md
results/data-drills/<utc>-<class>-<run>.json          written by the owner's runs
results/data-drills/recovery/<utc>-bad_publish-<run>.json
postmortems/data-0001-<class>.md
docs/adr/0002-audit-before-publish.md
docs/runbooks/data-quarantine.md                      what to do when a batch is quarantined
tests/test_validator.py  test_validate_handler.py  test_send_batch.py  test_drill_result.py
tests/test_checks_duckdb.py  test_statemachine_graph.py  test_diagnoser.py
tests/test_make_batch.py  test_render_check.py  test_results_table.py  test_catalogue.py
tests/test_policies.py  test_migrate.py  test_dbt_handover.py           roles, the migration, the dbt copies
tests/asl_run.py  test_machine_runs.py                 whole executions of both machines on DuckDB
tests/test_event_pattern.py  test_drill_event.py      the filter; the payload against its contract
tests/test_statemachine_dataflow.py                   no state reads a field that a path into it leaves unset
.github/workflows/dbt-deploy.yml                      Brief 11's file: + migration step before dbt build, + job `unpublish` (D17)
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
- Status 2026-12-24: `bootstrap/` and `probe.yaml` are ready, and Brief 11's bootstrap reads them. Its probe has run
  (point 18 above section 0). The roles are not deployed, so the denied call is not recorded.

- *Deviation, approved by the owner on 2027-01-01:* the probe is not run again after the permissions change. It runs
  under the owner's profile, so it does not exercise the new roles. The calls of `probe.yaml` were answered on
  2026-12-24 (`brief-11/docs/evidence/probe-2026-12-24.json`). The roles have been deployed since: the
  pipeline and the drills of 2026-12-31 ran under them. What the operator may not do shows in the denied call of
  2027-01-01 (`docs/evidence/operator-start-execution.txt`).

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
- Status 2026-12-24: done offline, with the generator. The validator accepts all 7 batches of Brief 11 under its own
  contracts with our limits (point 20). `ci/offline.sh` passes on Linux; the workflow that calls it is a draft of Brief 11 and has not run on GitHub.

### Phase 3 — Stack, migration and handover (session A)

- `infra/12-ingest/` with `terraform test` on mocks; `tools/package_lambda.py` builds the two zips;
  `plan -lock=false` with `claude-ro`, summary and monthly cost for the owner.
- `ops/migrations/0001_ops_tables.sql`, `tools/migrate.py`, the step in `dbt-deploy.yml`.
- dbt handover (D4), `mart_ingest_lag`, the changelog entry.
- Owner approves the apply and the deploy.
- Checkpoint: `rl_ops` has the three tables and the view; `dbt build --target athena` no longer
  writes `stg_events`; `terraform plan` is clean.
- Status 2026-12-23: the migration and `tools/migrate.py` are in (tests on a fake Athena client,
  Trino parse, no reserved column names); the dbt handover is ready under
  `handover/brief-11/dbt/` and builds on dbt-duckdb.
- Status 2026-12-24: Terraform passes `validate` and its tests with a mocked provider, the two zips are built, and the
  deploy step is in Brief 11's drafts. Remaining: the plan against the account, the apply and the first run on Athena
  (`docs/runbooks/owner.md`, steps 1, 2 and 4).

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
- All generator variants; `data_drill.py` without `--operator-profile` (a dry run) that only builds and prints hashes.
- `data_results_table.py` with `--check`; README markers.
- Checkpoint: `python -m pytest`; `make_batch.py` gives identical SHA-256 on Windows and in WSL.
- Status 2026-12-24: the tools are done and tested against fakes. No run exists.

### Phase 6 — Runs (session B, owner)

- Freshness schedule on. The owner runs each class five times, the control ten times, with seeds
  from the catalogue; `upstream_outage` waits for the freshness finding and runs last, with nothing else
  sent to `synthetic_drills` meanwhile. `data_drill.py` refuses to start it while an execution is running or the schedule is off.
- A run of `poisoned_record` has no result file. The runner writes `results/run-records/<batch_id>.json` for
  Brief 15: `batch_id`, `key`, `t_sent`, `t_final`, `final_status`, and neither the class nor the label.
- Claude reads the result files, fills the README table, lists every control that was blocked as a
  false alarm, and marks the runs where the distribution check had insufficient history.
- Checkpoint: at least 5 runs per class and 10 controls in `results/data-drills/`.

### Phase 7 — Recovery drill (session B)

- The job `unpublish` in `dbt-deploy.yml` (D17); `data_drill.py recover`. Three runs: send `bad_publish`, the owner decides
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

The file exists (2026-12-23) and is the only place for expectations and variants: seven classes of the
brief, `bad_publish`, five variants each, and `foreign_classes` with Brief 15's `poisoned_record`. Two
values follow the brief, not the first sketch of this plan: `late_data` is `accepted` (its warning comes
from the audit, before the merge), and `control` and `bad_publish` have a limit of 180 s to publication,
`bad_publish` with the label `nothing_wrong`. "Marts corrected by the next build" is measured in the result
file (D16) and has no limit here, because the owner decides when the build starts.

### Result file `results/data-drills/<utc>-<class>-<run>.json` (schema 1)

`run`, `class`, `variant`, `seed`, `batch_id`, `source`, `dt`, `key`, `object_sha256`, `row_count`,
`t_sent`, `t_landed` (S3 event time), `t_execution_start`, `t_detected`, `t_final`,
`final_status`, `caught_at_stage` (`validate` | `audit` | `publish` | `freshness` | `none`),
`expected_stage`, `stage_as_expected`, `rows_inserted`, `rows_existing`, `bad_rows_published`,
`checks` (name, severity, failing_rows, metric, limit), `label`, `label_table`, `label_column`,
`expected_label`, `label_correct`, `culprit_correct`, `insufficient_history`, `limit_seconds`,
`seconds_to_detection`, `within_limit`, `execution_name`, `snapshot_before`, `snapshot_after`,
`evidence` (folder with the query IDs and the execution history, passed through `tools/redact.py`).
Recovery runs add `t_decision`, `t_unpublished`, `t_marts_rebuilt`, `t_corrected_published`,
`rows_deleted`, `time_travel_count_before`, `seconds_decision_to_correct_data`. `late_data` runs add
`t_marts_corrected`, `seconds_to_mart_correction`.

`drills/data/result.schema.json` is the exact format. It adds `label_source` (`pipeline` or `runner`, D16)
and `abort_reason`. To settle before the first run (Phase 5):

- the recovery proof has one count only; add the count after the removal, so that the two can be compared;
- `seconds_decision_to_correct_data` ends when the corrected batch is published, but the marts are stale
  until the next build; say so in the README or measure to the build;
- settled 2026-12-23: Brief 11's contracts forbid null in most fields, so the validator would have stopped
  `null_explosion` as `schema_drift`. It now leaves a null in a field of `event_types.<type>.required`
  (`checks/limits.yaml`) to the completeness check, as the brief wants; in every other field the contract
  decides. Every required field of the approved types has the limit 0 in `null_rate_limits`, so one null
  blocks the batch. The default of 2 percent (`null_rate_limit`) applies only to a field without an entry there.

### Ops tables (Iceberg, `rl_ops`)

- `ops_batches`: `batch_id`, `source`, `dt`, `s3_key`, `version_id`, `object_sha256`, `bytes`,
  `row_count`, `status`, `reason`, `stage`, `label`, `label_table`, `label_column`, `execution_name`,
  `landed_at`, `published_at`, `occurred_min`, `occurred_max`, `rows_inserted`, `rows_existing`,
  `rows_deleted`, `snapshot_before`, `snapshot_after`, `lock_acquired_at`, `lock_released_at`, `recorded_at`.
- `ops_dq_results`: `batch_id`, `source`, `dt`, `check_name`, `event_type`, `column_name`,
  `severity`, `failing_rows`, `row_count`, `metric_name`, `metric_value`, `limit_value`,
  `recorded_at`.
- `ops_quarantine`: `batch_id`, `source`, `dt`, `incoming_key`, `version_id`, `quarantine_key`,
  `stage`, `failed_checks` (JSON string), `recorded_at`. No label: the row is written before the
  diagnoser runs, and the label is in the `quarantined` row of `ops_batches`.
- `v_batch_status`: latest `ops_batches` row per `batch_id`; its extra column `rn` is always 1.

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
| ≥ 5 runs per class, 10 controls, no control blocked; a blocked control is a false alarm, not removed | `data_results_table.py --check --require-runs` counts the files and fails below the minimum (CI uses the flag from Session B on; before the drills it would only be red); the false-alarm row |
| Recovery drill shows the time-travel proof and the seconds to correct data | three recovery result files; the README table "Recovery" |
| `mart_ingest_lag` states the number of batches next to the percentiles | the model's `batches` column; the README table |
| CI green without AWS credentials | `ci.yml` has no AWS identity; the offline tests, mocks and `sqlglot` parse |

---

## 9. Cost and time estimate

Per published batch, counted by `tests/test_machine_runs.py`: 37 pipeline states and, inside the 15 query states, at least 5 states each (about 0.004 USD), 15 Athena
queries at the 10 MB minimum (0.00075 USD), 5 Lambda calls and two DynamoDB writes (negligible): **about
0.005 USD per batch**. Session B: roughly 50 drill batches plus 10 controls plus 3 recoveries ≈ 0.15 USD;
the freshness schedule every 5 minutes for 5 hours ≈ 60 runs × 5 transitions and one query ≈ 0.04 USD;
the runner's status polls ≈ 20 queries per run ≈ 0.06 USD. A batch that waits the full 15 minutes for the
lock adds 45 rounds × 8 states ≈ 0.01 USD (D6).
Mart rebuilds after `unpublish` cost what Brief 11's build costs. Idle cost: zero (no VPC, no
provisioned capacity, schedule off). Read the Stockholm prices again in Phase 8 and write the date.

Time: Phase 1 ≈ 1.5 h, Phase 2 ≈ 3 h, Phase 3 ≈ 2 h, Phase 4 ≈ 1 h (session A, 7 to 8 h with the
owner's applies); Phases 5 to 8 ≈ 2 + 2 + 1.5 + 2 h (session B). Wall time per batch is 15
Athena round trips (each 3 to 8 s on this data, the five checks three at a time) plus the Lambda calls:
about 2 min, to be measured in Session A, so the runs of Session B that send a batch take about 2 hours of
the 5; the runner therefore starts the next run as soon as the previous one has its final status. The five
runs of `upstream_outage` come **last and alone**: every drill batch has the source `synthetic_drills`, so any
other batch would end the outage and no finding would appear (found by Brief 15). Each waits 8 to 14 minutes,
together about an hour. The brief's "two sessions of about five hours" holds only if Phase 0
finds Brief 11 complete.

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
- **`stg_events` columns.** Settled: Brief 11 ships `batch_id` and `content_sha256` from its first
  version (its PLAN.md R1, phase A4). If that changes, the handover must alter the table (Athena
  `ALTER TABLE ADD COLUMNS` on Iceberg works) and the duckdb model must match.
- **Shape of `rl_raw.events`.** Brief 11 may end with a single text column holding the whole line
  if its probe shows Athena cannot read the nested `payload` object as a string. Then every check
  reads `json_extract(line, '$.payload.<field>')` and the envelope columns through `json_extract_scalar`
  too: the renderer gets one more deploy-time placeholder for the payload expression and the
  DuckDB harness mirrors the table shape. The check files stay the same for both engines either way.
- **`"$path"` filter.** Projection prunes to one source and day; the path filter then reads every
  object of that day. Fine at this size; say so in the README with the bytes scanned.
- **Services on the Free plan account** (review, R-D). In EventBridge Scheduler a group can be
  created (probe, 2026-12-24); a schedule itself is unconfirmed. D14
  names the fallback. The Phase 0 probe (one read call per service of the five briefs, the review's
  proposal) settles it before anything is applied. The Free plan's end date goes into
  `reference-data-stack.md`.
- **Brief 11's loads start the pipeline** (review, X6). Mitigated by D25's source list and the
  order in section 4; the pipeline must never quarantine a batch Brief 11 loaded on purpose.
- **Drill rows in the lab's marts** (review). Mitigated by the dedicated source (D15) and by
  `synthetic = true`, which Brief 11's marts leave out anyway; if both failed, the alternative is `unpublish` of every drill batch at the end of
  Session B, which costs one approval per batch.
- **Bucket names and prefixes are Brief 11's** (review, X7). The templates and the migration take
  them as placeholders (`raw_bucket`, `lake_bucket`, `results_bucket`, `stg_prefix`, `ops_prefix`);
  dbt-athena writes `{s3_data_dir}/{schema}/{table}/`, so `ops_prefix` is `<s3_data_dir>/rl_ops/`
  and the migration's `LOCATION` follows it. The values come from `reference-data-stack.md`.
- **Athena errors and conflicts.** Query failures are one error name; the retry cannot tell a
  conflict from a bad query, so a bad query fails three times (about 1 minute lost). Two concurrent
  inserts into an ops table can conflict; the retry covers it, the SHOULD concurrency test shows it.
- **Lambda and CI on one Python version.** Settled 2026-12-23: 3.12 for both (D7).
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

- **Q1 Where the code lives.** Settled 2026-12-23 by the owner: one shared repository
  `project51`, Brief 12 in `brief-12/` (section 5).
- **Q5 Files outside `brief-12/`.** Settled 2026-12-23 by the owner: Brief 12 prepares them under
  `brief-12/handover/` exactly as they should land in `brief-11/bootstrap/`, `brief-11/dbt/` and
  `.github/workflows/`, with tests that run against the copy (`handover/README.md`). Who applies
  each (Brief 11's session on a message from Brief 12, Brief 12 itself with permission, or the
  owner) is still the owner's call per file.
- **Q2 Who runs the `DELETE` of the recovery drill.** Settled with Q6.
- **Q3 Coordinate with Brief 11 now?** Proposal: send the Brief 11 session one message asking for
  `batch_id` and `content_sha256` columns in `stg_events` and for a `stg_events()` macro, so the
  handover is a flag flip, not an `ALTER TABLE`.
- **Q4 Language.** This plan and the repository files are in English (the series' convention);
  conversation in Czech.

From the plan review of 2026-12-23 (proposals; nothing of these is applied outside Brief 12's
own files until approved):

- **Q6 Where the recovery `DELETE` runs.** Approved 2026-12-23: the job `unpublish` in `dbt-deploy.yml`
  (Brief 11 writes it) starts the state machine `rl-data-unpublish`, which deletes under the pipeline's lock
  (D17).
- **Q7 Format of the bootstrap materials.** Settled 2026-12-23 by Brief 11's ownership: templates in
  `bootstrap/policies/`, extensions merged into one inline policy per role.
- **Q8 Drill batches in a dedicated source.** Approved 2026-12-23: `synthetic_drills` (D15). Brief 11 adds
  it to the projection enum and leaves it out of the marts.
- **Q9 `poisoned_record` and five variants per class.** Approved 2026-12-23 (D15). Brief 11 is asked for the
  contract of the event type `synthetic_note`.
- **Q10 Drill results for Brief 14.** Approved 2026-12-23: events `data_drill_run` in the source
  `data_drill_results`, collector written by Brief 12 (D21).
- **Q11 CI shape.** Settled 2026-12-23 by Brief 11's ownership: the job `brief-12` of the shared
  `ci.yml` calls `ci/offline.sh`.

---

## Sources checked on 2026-12-23

- Athena: Using Apache Iceberg tables; Querying Iceberg table data; MERGE INTO; Updating Iceberg
  table data; Time travel and version travel queries (`docs.aws.amazon.com/athena/latest/ug/`).
- S3: Using EventBridge; Amazon S3 event notification types (`EventBridge.html`, `ev-events.html`).
- Step Functions: Call Athena with Step Functions; Call DynamoDB with Step Functions; Integrating
  services with Step Functions (payload 256 KiB).
- DynamoDB API reference `PutItem` (`ConditionExpression`, `ConditionalCheckFailedException`).
- Lambda runtimes (`python3.13`, arm64). `python3.12`, chosen later, was not looked up.
- Pricing pages of Step Functions, Athena, Lambda, DynamoDB on-demand (US East figures).
- Sibling folders `project43` (Brief 3 formats), `project50` (`CLAUDE.md`, `PLAN.md`, ADR format),
  `project51/brief-11`, `brief-13` to `brief-15` (`BRIEF.md`), the shared note of Brief 15.
- Account, read-only: IAM roles, S3 buckets, Glue databases, Athena workgroups, Step Functions
  state machines in `eu-north-1`.

## Open and not verified after the reviews of 2026-12-26

Nothing here blocks the push or the first deployment, as far as reading the code shows. Nothing has run on AWS.

Check on the first run:
- Athena returns an empty string as `VarCharValue` `""`; if it omits the field, the step after the first `MERGE` fails with the lock held.
- Step Functions accepts `IncludedData` in `aws-sdk:sfn:describeExecution`, and the three definitions as a whole. The syntax check named
  above was of the ingest machine of 2026-12-23 only; the current definitions have not been validated.
- The rewritten check SQL on Athena engine 3 (an `EXPLAIN` of the rendered `schema` and `distribution` statements is enough).

Before the drills:
- `tools/data_drill.py`: `late_data` results are held in memory until the dbt build is seen; a closed terminal loses them, and whether
  Ctrl+C from WSL reaches `python.exe` as an interrupt is not tested. Keep the terminal open and the computer awake. After the removal
  the recovery drill keeps trying through read errors up to its limits (corrected batch 20 min; time-travel reads together 60 min;
  dbt build 60 min), so an error that will not pass is waited out too; Ctrl+C ends the wait. The discarding of an early Enter was
  not tried in the owner's terminal.

Before step 4 (switch of `stg_events`):
- Done: Brief 11's `tools/readme_tables.py` and Brief 14's `handover/tests/test_real_project.py` set
  `stg_events_external: false` themselves, so the switch does not turn them red.

The distribution opt-in (point 16) is on for `synthetic_drills` only (2026-12-31) and off for the real sources. It changes nothing until a source has 5 published batches (each
real source has 1 or 2 today). Before it is switched on for one: a history median of 0 can block a source for good, a change of sign passes the
factor test, small non-zero samples are widened by all rows, and `tests/test_checks_duckdb.py` asserts the list is empty.

Simulated on DuckDB with `checks/limits.yaml` (2026-12-26, the script is not committed): with 30 plain batches of history 52 of 56 drill runs gave the
catalogue's result, the other 4 were false `distribution` blocks; with 5 batches 15 of 56. So step 6 of the runbook comes before the
drills. A false block names its own column (`ops/diagnose_rules.py` sorts by column name, not by z), and one on a setup batch
stops the series.

Smaller: `tools/package_lambda.py` now takes `../brief-11/contracts` by default; a numeric field retyped to an object or
array passes the schema check on Athena, not on DuckDB (the validator stands before it); a `MERGE` or `DELETE` over 900 s releases the
lock while the query may still run.
