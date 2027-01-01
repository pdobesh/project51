# Teardown of Brief 12

For the owner only, in the Terminal panel (WSL). Nothing here has been run.

**The normal way is steps 19 to 24 of [Brief 11's runbook](../../../brief-11/docs/runbook-owner.md) ("B11 step"), for all
briefs together, before 2027-05-09.** They cover everything of Brief 12. From this file you then need only "Before" and
"What goes where". "Brief 12 alone" is for the case that the lake stays.

**Deletes for ever:** the functions with their logs, the three state machines with their execution histories, the lock table, the
workgroup `rl-data-ingest` with its query history, and the tables of `rl_ops` that Brief 12 owns.

## Before

- **Evidence first.** All of this is on `main`, by pull request and after `public-repo-security`. What is only in a bucket or in
  an execution history is lost:
  - all of `results/`: `data-drills/` with `recovery/`, `skeleton/`, `evidence/` and `lag/mart_ingest_lag.csv`, `run-records/` and
    `column-injection/`;
  - the denied call of the operator in `docs/evidence/`, the results table and the postmortem.
- The drill results were sent as events (`data_drill_results`), are `published`, and one dbt build ran after that.
- **Brief 14 has finished** steps 9 to 12 of its [runbook](../../../brief-14/docs/runbook-owner.md): they read what dbt builds from `rl_ops`.
- **Brief 15 has finished** steps 6 to 11 of its [runbook](../../../brief-15/docs/runbook.md) and its approved actions, which start
  `rl-data-unpublish` and write through the workgroup `rl-data-ingest`. Its tasks and labels are on `main`: until then they exist
  only in the shared checkout, so do not clean it.
- No execution of `rl-data-ingest`, `rl-data-unpublish` or `rl-data-action` runs.
- `freshness_enabled` is `false` (step 10 of [owner.md](owner.md)).

## What goes where

| Thing of Brief 12 | Goes in |
|---|---|
| Stack `12-ingest`: state machines, functions, log groups, rule, schedule, `rl-data-locks`, workgroup, `rl_raw.quarantine_events` | B11 step 20, row 6: after `15-action`, `15-triage`, `14-serve` and `13-kb` |
| `rl_ops.v_batch_status`, `ops_batches`, `ops_dq_results`, `ops_quarantine`, `rl_mart.mart_ingest_lag` | B11 step 21 |
| `incoming/` and `quarantine/` in the raw bucket, query results under `ingest/` | B11 step 22 |
| The five roles and the additions to the CI roles | B11 step 23, with the shared bootstrap |

`rl_raw.quarantine_events` needs no `DROP TABLE`: Terraform made it and removes it.

## Brief 12 alone

Only if `15-action`, `15-triage` and `14-serve` are gone already (B11 step 20, rows 1 to 4). `rl_stg.stg_events` stays. Do not set
`stg_events_external` back to `false`: dbt would load the quarantined and removed batches.

### 1. Stop new runs

- **Do:** merge the pull request in which the session sets `ingest_rule_enabled` to `false`, and approve `apply-12-ingest`.
- **After that** approve no `apply-12-ingest` any more: every run of `brief-11-terraform` on `main` offers to build the stack again.
  A rejected one also stops the later stacks of that run. If the pipeline has to go on for other stacks, the Brief 11 session
  first takes `12-ingest` out of the deployed ones in `brief-11/ci/stacks.sh`.

### 2. Stop the migration

- **Do:** merge the pull request in which the Brief 11 session sets `NOT_DEPLOYED` in `dbt-deploy.yml` to `"12 14"` (`"12"` alone is
  refused). Approve the run of `brief-11-dbt-deploy` that it starts and wait until it is green.
- **Good result:** the log says "Brief 12 is not deployed: no migrations". The build leaves out every model that reads `rl_ops`,
  `mart_ingest_lag` too, and the serving models of Brief 14.

### 3. Destroy the stack

Do B11 step 0 first: it sets `PROFILE`, `PY` and `ACCOUNT_ID` and goes to `brief-11/`. Then the four `git.exe` checks of B11 step 20:
the checkout has to be exactly what is on GitHub. Result files that are on `main` already show up there as untracked: delete such a
copy only when it is merged, then pull. The packaging downloads pinned packages from PyPI.

```bash
sed "s/<ACCOUNT_ID>/$ACCOUNT_ID/" ../brief-12/infra/12-ingest/backend.hcl.example > ../brief-12/infra/12-ingest/backend.hcl
```

```bash
(cd ../brief-12 && py.exe -3.12 tools/package_lambda.py --contracts ../brief-11/contracts)
```

```bash
WSLENV=AWS_PROFILE AWS_PROFILE="$PROFILE" terraform.exe -chdir=../brief-12/infra/12-ingest init -lockfile=readonly -backend-config=backend.hcl
```

```bash
WSLENV=AWS_PROFILE AWS_PROFILE="$PROFILE" terraform.exe -chdir=../brief-12/infra/12-ingest destroy
```

- Read the plan before you type `yes`: 13 resources, all of this stack, no bucket, no role and no database.
- **Good result:** "Destroy complete!". If it stops half-way, run the same command again. If the state is locked, find out who holds
  the lock first.

### 4. Drop the tables

Not in these commands, because they belong to others: `ops_releases` (Brief 11) and `ops_actions` (Brief 15).

```bash
aws.exe athena start-query-execution --query-string "DROP VIEW IF EXISTS rl_ops.v_batch_status" --work-group rl-data-etl --output text --region eu-north-1 --profile "$PROFILE" </dev/null
```

```bash
for TABLE in rl_mart.mart_ingest_lag rl_ops.ops_batches rl_ops.ops_dq_results rl_ops.ops_quarantine; do aws.exe athena start-query-execution --query-string "DROP TABLE IF EXISTS $TABLE" --work-group rl-data-etl --output text --region eu-north-1 --profile "$PROFILE" </dev/null; done
```

`DROP TABLE` also removes the files of an Iceberg table. A query ID says only that the statement started: look at "Recent queries"
of the workgroup `rl-data-etl` in the Athena console.

### 5. What stays

- The objects under `quarantine/` cost next to nothing and go with the raw bucket. Removing only them has not been checked: ask the
  Brief 11 session first.
- The roles stay until B11 step 23, or until a pull request takes them out of `bootstrap/` and you apply the shared bootstrap.

### 6. Check

In `brief-11/`, read-only:

```bash
$PY -m tools.teardown --check --profile default
```

It exits with 1 while anything of the other briefs is there. No line may name a state machine, schedule, event rule or workgroup
`rl-data-ingest`, `rl-data-freshness` or `rl-data-unpublish`, the table `rl-data-locks`, a function or log group `rl-data-fn-validate`
or `rl-data-fn-diagnose`, or one of the five tables and views above or `rl_raw.quarantine_events`. Their roles may still be listed.
