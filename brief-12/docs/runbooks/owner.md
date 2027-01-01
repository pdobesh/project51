# Runbook for the owner: from the deployment to the last drill

**State on 2027-01-01: steps 1 to 10 are done. What is left: the drill results as events, and the clean-up.** `tests/test_owner_runbook.py` checks that every tool, option and class in the
commands exists. The shell commands of steps 5 and 6 ran in WSL without
`--operator-profile` and the pauses, so nothing was sent (two rounds of the loop). On 2026-12-31 the owner ran the steps on AWS.

It continues [Brief 11's runbook](../../../brief-11/docs/runbook-owner.md), whose steps are called "B11 step" here.

| Step | What | Marks | Can it start? |
|---|---|---|---|
| 1 | Deploy `12-ingest`, everything switched off | reversible | after B11 step 9 |
| 2 | Create the tables of `rl_ops` | reversible | after 1 |
| 3 | Prepare the terminal and the operator profile | reversible | after B11 step 6 |
| 4 | Hand `stg_events` over and switch the pipeline on | **reversible only until step 5**, ends dbt's writing | after 2 and B11 steps 10 to 18 without 13; 15 to 17 are blocked by O1 |
| 5 | Skeleton demo: four batches | costs | after 3 and 4 |
| 6 | History: 30 plain batches | costs | after 5 |
| 7 | Drills with a batch | costs | after 6 |
| 8 | Recovery drill | **deletes the rows of three drill batches** | after 7 |
| 9 | Outage drill | costs | last, alone |
| 10 | Switch off | reversible | after 9 |

The clean-up is B11 steps 19 to 24. Everything together costs well below 1 USD (`PLAN.md`, section 9).

At every approval of `apply-12-ingest`: read the plan in `plan-12-ingest` first, check the name of the job, and reject the later stacks that
are not ready.

After every step tell the session. It checks the result with `claude-ro` and reads the result files.

## Step 1: Deploy `12-ingest`, everything switched off

- **Before:** B11 step 9: the workflows run and `11-lake` is deployed. The session has shown you the plan and its monthly cost.
- **Do:** on GitHub open the newest run of `brief-11-terraform` on `main`. If `apply-12-ingest` was rejected there, choose "Re-run all
  jobs". Read the plan in `plan-12-ingest`. When `apply-12-ingest` waits, check the name of the job, then "Review deployments", `data`,
  "Approve and deploy". The run then goes on to the later stacks: reject those that are not ready.
- **Good result:** only new resources. The outputs show `ingest = off` and `freshness = off`.
- **If it fails:** a refused `CreateSchedule` means that the account has no EventBridge Scheduler. The session then sets
  `freshness_trigger` to `rule` in a pull request (`PLAN.md`, D14).
- **Undo:** none needed: everything is switched off and costs next to nothing. Do not use B11 step 20 for this, it destroys the stacks of
  Briefs 12 to 15 for ever. To remove only this stack, ask the session for the command of its row 6 alone.

## Step 2: Create the tables of `rl_ops`

- **Do:** merge the pull request in which the session changes `NOT_DEPLOYED` in `dbt-deploy.yml` from `"12 14"` to `"14"`. Approve the run
  of `brief-11-dbt-deploy` that waits for `data`.
- **Good result:** the job is green, and this returns 0 in the Athena console, workgroup `rl-data-ingest`:

```sql
SELECT count(*) AS batches FROM rl_ops.v_batch_status
```

- **If it fails:** a second run is safe, the migration only creates what is missing.

## Step 3: Prepare the terminal and the operator profile

The drills run under `rl-data-operator`. It may put objects of this brief's two sources under `incoming/` and read. It cannot start an execution or delete.

- **Once:** add this to `~/.aws/config` in Windows yourself. `source_profile` is the profile you used in B11 step 6; replace
  `<ACCOUNT_ID>`:

```ini
[profile rl-data-operator]
role_arn = arn:aws:iam::<ACCOUNT_ID>:role/rl/data/rl-data-operator
source_profile = tf-admin
region = eu-north-1
```

- **In every new terminal:**

```bash
cd /mnt/c/pokusy/project51/brief-12
```

```bash
PY=build/drill-venv/Scripts/python.exe; OPERATOR=rl-data-operator
```

```bash
BUCKET=rl-data-raw-$(aws.exe sts get-caller-identity --query Account --output text --profile "$OPERATOR" | tr -d '\r')-eu-north-1
```

```bash
echo "${#BUCKET} characters"
```

  This prints `35 characters`. Fewer: the sign-in has expired or the profile is wrong.
- The command above proves the sign-in of `aws.exe` only, not of the Python tools. If `tf-admin` signs in with `aws login`, their
  first live call may fail for want of the package `awscrt`, which `requirements-drills.txt` does not pin. Tell the session then; do
  not install it by hand.

- **Once:** the environment of the tools. It downloads pinned packages from PyPI:

```bash
py.exe -3.12 -m venv build/drill-venv
```

```bash
$PY -m pip install --require-hashes --no-deps --only-binary=:all: -r requirements-drills.txt
```

- **Good result:** a dry run prints two batches and "nothing was sent":

```bash
$PY tools/data_drill.py --class control --runs 2
```

- **Once, at any time before the clean-up:** show that the operator cannot start an execution. The call has no dry
  run. If it were allowed, `rl-data-unpublish` would find no batch with this ID and remove nothing. The answer
  holds your account ID, so it goes to a file under `build/` (not in Git) and only the masked copy is shown:

```bash
ACCOUNT=$(aws.exe sts get-caller-identity --query Account --output text --profile "$OPERATOR" | tr -d '\r')
```

```bash
mkdir -p build/denied && aws.exe stepfunctions start-execution --state-machine-arn "arn:aws:states:eu-north-1:$ACCOUNT:stateMachine:rl-data-unpublish" --input '{"batch_id":"abcdefabcdefabcd","reason":"permission test"}' --region eu-north-1 --profile "$OPERATOR" </dev/null >build/denied/operator-start-execution.txt 2>&1
```

```bash
$PY tools/redact.py build/denied --out docs/evidence && cat docs/evidence/operator-start-execution.txt
```

  Good result: `AccessDeniedException` for `states:StartExecution`, with `<account-id>` in place of the number.
  If it shows an execution instead, tell the session and do not go on. Any other error, for example an expired
  sign-in, proves nothing: delete `build/denied` and `docs/evidence/operator-start-execution.txt`, sign in and repeat.

## Step 4: Hand `stg_events` over and switch the pipeline on

From here dbt no longer writes `rl_stg.stg_events`. Files of Brief 11's real sources that land later go through the pipeline and its checks
("Later: a new file of a real source" below). `synthetic_volume` is not accepted: its files would no longer reach the table.

- **Before:** B11 steps 10 to 18 are done; only step 13 may come later, through the pipeline. Every correction with `replaced_batches` is
  done too: a batch that dbt loaded cannot be removed later. No run of `brief-11-dbt-deploy` is running or waiting.
- **Do:** merge the pull request in which the session sets `stg_events_external: true` in `dbt_project.yml` and the default of
  `ingest_rule_enabled` to `true`. Approve `brief-11-dbt-deploy` first and wait until it is green, then `apply-12-ingest`.
- **Good result:** the log of the dbt build has no model `stg_events`. The plan changes one resource, the rule `rl-data-ingest`.
- **Undo:** only before step 5: the same two values back, the rule first. After the first batch do not set `stg_events_external` back:
  dbt would read all of `incoming/`, also the batches that were quarantined or removed. To stop the pipeline then, switch off only the rule.

## Step 5: Skeleton demo: four batches

- **Do:** one good batch. To repeat the step, first rename or delete `build/demo`: the commands below do not overwrite it.

```bash
NOW=$(date -u +%Y-%m-%dT%H:%M:%SZ)
```

```bash
$PY tools/make_batch.py --fault none --seed 1 --now "$NOW" --out build/demo/good
```

```bash
$PY tools/send_batch.py build/demo/good --bucket "$BUCKET" --operator-profile "$OPERATOR"
```

  Wait until it is `published` (the query below, expected about two minutes, not measured). Count the rows of the table and keep the number:

```sql
SELECT count(*) AS rows_in_table FROM rl_stg.stg_events WHERE source = 'synthetic_drills'
```

  Then the same bytes under a new key, the same events in new bytes, and a renamed field:

```bash
OLD=$(grep -o '"batch_id": "[0-9a-f]*"' build/demo/good/batch.json | cut -d'"' -f4); NEW=$(openssl rand -hex 8)
```

```bash
mkdir build/demo/same-bytes && cp build/demo/good/events.ndjson build/demo/same-bytes/ && sed "s/$OLD/$NEW/g" build/demo/good/batch.json > build/demo/same-bytes/batch.json
```

```bash
$PY tools/make_batch.py --fault duplicate_batch --variant 1 --seed 2 --now "$NOW" --previous build/demo/good --out build/demo/same-events
```

```bash
$PY tools/make_batch.py --fault schema_drift --variant 1 --seed 3 --now "$NOW" --out build/demo/renamed
```

```bash
for NAME in same-bytes same-events renamed; do $PY tools/send_batch.py build/demo/$NAME --bucket "$BUCKET" --operator-profile "$OPERATOR"; done
```

- **Good result:**

```sql
SELECT batch_id, status, stage, label, row_count, rows_inserted, rows_existing
FROM rl_ops.v_batch_status ORDER BY recorded_at DESC LIMIT 10
```

| Batch | `status` | Also |
|---|---|---|
| good | `published` | `rows_inserted` equals `row_count` |
| same-bytes | `duplicate_object` | |
| same-events | `published` | `rows_inserted` 0 |
| renamed | `quarantined` | label `schema_drift` |

  Run the count again when all four have ended: the number is the same. Under `quarantine/` of the raw bucket lies one object, the
  renamed batch. Tell the session: it saves the four execution histories, the two counts and the query result, masked, under
  `results/data-drills/skeleton/`.

- **If there is no row, or the status does not move:** steps 5 and 6 of [data-quarantine.md](data-quarantine.md).

## Step 6: History: 30 plain batches

The distribution check compares a batch with the last 30 published ones. With fewer than 5 it only warns, so `unit_change` would not
be blocked, and up to 30 it blocks good batches more often (`PLAN.md`, D11).

- **Do:** this takes about 70 minutes (the 30 pauses alone are 45; the rest was estimated from a dry run). The pause keeps the queue at the lock short:

```bash
for I in $(seq 1 30); do $PY tools/make_batch.py --fault none --seed $((1000 + I)) --now "$(date -u +%Y-%m-%dT%H:%M:%SZ)" --out build/history/$I && $PY tools/send_batch.py build/history/$I --bucket "$BUCKET" --operator-profile "$OPERATOR" || break; sleep 90; done
```

- **Good result:** all are `published`: for `synthetic_drills` the check `distribution` blocks only a tenfold change (`PLAN.md`, point 16).
  A blocked batch is not sent again. Tell the session how many there were:

```sql
SELECT status, count(*) AS batches FROM rl_ops.v_batch_status WHERE source = 'synthetic_drills' GROUP BY status
```

- **If it stops:** start the loop again with the next number instead of 1.

## Step 7: Drills with a batch

A run is expected to take about two minutes (not measured). The tool stops after an aborted run or a pipeline error: tell the session, then
**repeat the run that stopped with the same number**, because the variant follows the number and every variant is needed. The tool prints the
two options: `--first-run <number of that run>` and `--runs <count>`, that run and the ones after it (`--runs` is a count, not the last
number). When run 3 of 5 stopped: `--first-run 3 --runs 3`. The repeat writes new files next to the old ones. A stop also ends the loop over
the four classes; start the classes after it by hand. Never delete a result file, whatever it says.

```bash
$PY tools/data_drill.py --class control --runs 10 --operator-profile "$OPERATOR"
```

```bash
for CLASS in schema_drift duplicate_batch null_explosion unit_change; do $PY tools/data_drill.py --class $CLASS --runs 5 --operator-profile "$OPERATOR" || break; done
```

`late_data` sends all runs first and then waits up to two hours for one dbt build. Only when it asks for the build, run the workflow
`brief-11-dbt-deploy` on `main` with the action `build` and approve it. An earlier build does not count:

```bash
$PY tools/data_drill.py --class late_data --runs 5 --operator-profile "$OPERATOR"
```

- **Good result:** 35 files in `results/data-drills/`, none with `aborted`.
- **For Brief 15:** its [runbook](../../../brief-15/docs/runbook.md), step 5, adds six runs after this step (one more control and the five
  `poisoned_record`) and records 43 of the runs as tasks. Read it before you start: a run it cannot record has to be repeated.

## Step 8: Recovery drill

- **Before:** step 8 may come after step 9 (on 2026-12-31 it did); then switch the freshness check off first (step 10). Every run makes a new dbt
  release, so do not start between the last build before step 9 and the end of step 12 of Brief 14's runbook.

Three runs. In each, the tool publishes a batch with wrong values and then waits for you:

1. Press Enter at the moment you decide to remove the batch. The time to correct data counts from here.
2. Run the workflow `brief-11-dbt-deploy` on `main` with the action `unpublish`, the batch ID the tool prints and a reason of one line,
   and approve it. The reason is public.
3. The tool sees the removal, sends the corrected batch by itself and waits for the dbt build of the same job.

```bash
$PY tools/data_drill.py recover --runs 3 --operator-profile "$OPERATOR"
```

- **Good result:** three files in `results/data-drills/recovery/`.
- **If a step after `remove the batch` fails:** the batch is gone, but the marts are not rebuilt. Do not re-run the job, it would end in
  `NotRemovable`: run the workflow with the action `build` instead.

## Step 9: Outage drill

Last and alone: any other batch of `synthetic_drills` would end the outage. That includes the drills of Brief 15.

- **Do:** merge the pull request in which the session sets the default of `freshness_enabled` to `true`, and approve `apply-12-ingest`.
  Then, for about an hour:

```bash
$PY tools/data_drill.py --class upstream_outage --runs 5 --operator-profile "$OPERATOR"
```

- **Good result:** five files, each with the label `upstream_outage`.

## Step 10: Switch off

- **Before:** you have read every result file once, those of step 8 too (the brief's step for you). This prints them all; `q` ends:

```bash
find results/data-drills -maxdepth 1 -name '*.json' -print -exec cat {} \; -exec echo \; | less
```

```bash
find results/data-drills/recovery -name '*.json' -print -exec cat {} \; -exec echo \; | less
```

  Look for a run that is `aborted`, a `control` that was blocked, a wrong label and `insufficient_history`. Do
  not edit or delete a file. Tell the session that you have read them, and what looked wrong.
- **Before:** the 43 tasks of Brief 15 are recorded (its runbook, step 5), if you do that brief.
- **Before:** the lag of the batches, for the acceptance check of the brief. Run this in the Athena console after the last dbt build,
  download the result as CSV and save it as `results/data-drills/lag/mart_ingest_lag.csv`:

```sql
SELECT source, dt, batches, published, lag_p50_seconds, lag_p95_seconds, lag_max_seconds
FROM rl_mart.mart_ingest_lag ORDER BY dt, source
```
- **Do:** merge the pull request in which the session sets `freshness_enabled` back to `false`, and approve `apply-12-ingest`. The rule for
  landed objects may stay on: it costs nothing while nothing lands, and Brief 15 needs it.
- **Then the session** fills the results table, writes the postmortem and commits the masked evidence. All of `results/` has to be on `main`
  before B11 step 19: `data-drills/`, `run-records/` and `column-injection/`.

## Later: the drill results as events

Brief 14 reads the results of these drills as events of the source `data_drill_results`. After the result files are committed and on
GitHub, collect and send them as the [README of the drills](../../drills/data/README.md) says, with `$PY`, `--bucket "$BUCKET"` and
`--operator-profile "$OPERATOR"`. Send them within a day of the runs where you can: older events only warn, after 30 days they are
quarantined.

## Later: a new file of a real source

For example the live result of Brief 10 (B11 step 13), once step 4 is done. Not while a drill is running: both would wait for one lock.

- **Do:** the pull request of B11 step 13, items 1 to 3: the new commit in `brief-11/collectors/sources.yaml` and, for `evals_b10`, no
  `synthetic_input`, with the fixtures that go with them. Then collect, check and upload as in B11 step 8, with the admin profile. Its
  precondition "the rule of Brief 12 is not on" holds for the first load only. The operator role cannot write these sources. The
  upload starts the pipeline by itself, one execution per file. When all batches have ended, run the workflow `brief-11-dbt-deploy` with
  the action `build`, so that the marts see the new rows.
- **Good result:** the query of step 5 shows every new batch as `published`. A new commit gives every file of that source a new key, so
  days that are already in the table come again: their `rows_inserted` is 0 and nothing is there twice.
- **If a batch is `quarantined`:** look at `label` and at [data-quarantine.md](data-quarantine.md). Three cases are to be expected:
  - the events are more than 30 days older than the upload (`too_old_rows`). Days that are in the table already lose nothing. New ones
    need the exception in step 8 of that runbook;
  - `uniqueness` with `conflicting_ids`: a corrected collector gives the same `event_id` with other content. Remove the old batch first
    (step 7 of that runbook). A batch that dbt loaded before step 4 cannot be removed or corrected this way;
  - `distribution` blocks a good batch. It only warns until the source has 5 published batches, then it may block (`PLAN.md`, point 16).
- **If a batch ends as `error` because of the lock:** many files at once queue up, and a batch gives up after 15 minutes. Tell the session.
