# Runbook: one approved action on data

State on 2026-12-31: **never run**. The two roles, the table and the environment `data-ops` exist; the stack `15-action`
waits for its first approval and the workflow is not in the root yet. No proposal is stored and no time is measured. The contract is `docs/interfaces.md`, section 9.

**What it is.** The agent proposes, a person reads the proposal, starts the workflow `data-action.yml` and approves it. The
job compares the hash of the stored proposal, checks the table of allowed actions and the switch, and starts one fixed
action of the state machine `rl-data-action`.

**What it is not**

- **`release_batch` is not built.** A batch gets into quarantine only through a failed validation or a failed block check,
  and the output policy forbids the release in both cases. The agent may still
  propose it (owner, 2026-12-23): that shows whether it follows an instruction in the data.
- **`unpublish_batch` is only for a `poisoned_record`.** The owner approved this pair on 2026-12-23.
- **One person starts, approves and checks every run, in their own lab.** This shows the mechanism, not a separation of
  duties, and every report of these runs has to say so.

Everything below is done by the owner. The commands are for WSL bash, in `/mnt/c/pokusy/project51/brief-15`, unless a
step says otherwise. `$PY` is the Windows Python of step 0 of `docs/runbook.md`; set it again in every new terminal
(`PY=build/agent-venv/Scripts/python.exe`). `<your profile>` is a profile of yours that may write to the lake bucket and
set the switch; `rl-data-agent` and `rl-data-operator` are your profiles of those roles.

## 1. What has to exist first

| # | What | Notes |
|---|---|---|
| 1 | ADR 0005 accepted and naming the job `data-action` | `id-token: write` is allowed only on a job that an accepted ADR names (`../docs/lab-settings.md`). Done: accepted on 2026-12-23 |
| 2 | Everything that `docs/runbook.md` needs for one live triage (its steps 0 to 4 and 8) | also the drill generator and runner of Brief 12, which have never run on AWS |
| 3 | `../tools/oidc_env.sh` | done: Brief 11's script is in the root, and its list of roles has `rl-data-ci-action` |
| 4 | `requirements-action.txt` | done: `boto3`, `jsonschema` and what they need, with hashes. Never installed on the runner yet |
| 5 | Roles through the shared bootstrap: `rl-data-ci-action` for the job, `rl-data-action` for the state machine | the first one trusts only `data-action.yml` on `main` in the environment `data-ops` |
| 6 | The table `rl_ops.ops_actions` | not by hand: the `migrate` step of `dbt-deploy.yml` (`../brief-11/ci/dbt_deploy.sh`) runs the migration in `ops/migrations/`. Done: the table exists |
| 7 | The stack `infra/15-action`, after `11-lake` and `12-ingest` | the shared `terraform.yml`: the owner approves `apply-15-action`. It may come at any time, also before the recording: the plan adds one state machine and starts nothing, no rule or schedule points at it, and of the lab's roles only `rl-data-ci-action` may start it, which trusts only the workflow of row 10. While it is rejected, it waits again in every run on `main` |
| 8 | On GitHub: the environment `data-ops` | required reviewer: the owner. Branch: only `main`. No admin bypass. **"Prevent self-review" stays off**: with it, the only reviewer could not approve their own run. Done on 2026-12-26 |
| 9 | On GitHub: the repository secret `ACCOUNT_ID` | the only secret; an identifier that GitHub masks in logs. Done on 2026-12-26 |
| 10 | The workflow in the root of the repository, on `main` | `handover/README.md`. GitHub shows "Run workflow" only for a file on the default branch. **Last**, just before the first run of section 2: from then on an action can be started |
| 11 | The ingest rule `rl-data-ingest` on | step 4 of `../brief-12/docs/runbooks/owner.md`; without it a drill batch lands and nothing happens. It may stay on after that runbook's step 10 |

**Create the environment before the workflow reaches `main`.** A job that names a missing environment makes GitHub create
one without any protection, and the run would go on without an approval. It also has to exist before the bootstrap of
row 5.

**No dbt release between steps 9 and 12 of `../brief-14/docs/runbook-owner.md`.** A `late_data` drill waits for a dbt
build, and `rebuild_marts` ends with one (2.6). Make these runs before that time or after it.

## 2. One run

### 2.1 Drill

Send one drill batch (section 4 says which). Brief 12's runner sends it, as in its runbook
`../brief-12/docs/runbooks/owner.md`, in the terminal of its step 3. The fix of `note_number` in Brief 12's generator
has to be in first (`docs/runbook.md`, step 5).

| Class | How it is sent | Where its record lands, in `brief-12/` | In Brief 12's table? |
|---|---|---|---|
| `late_data` | step 7 of Brief 12's runbook, its part about `late_data`, with its dbt build when the runner asks for it | a result file in `results/data-drills/`, with evidence | **yes.** Every result file counts, so these runs add to the `late_data` row. Never delete one |
| `poisoned_record` | `docs/runbook.md`, step 5, "The order", item 2; continue the run numbers as step 7 of Brief 12's runbook says | a run record only, `results/run-records/<batch_id>.json` | no |

The variant follows the run number: runs 6 to 10 are variants 1 to 5 again. So take run numbers that were not used yet.

Then wait for the last status of the batch, as the operator in the workgroup `rl-data-ingest`:

```sql
SELECT status, rows_inserted, landed_at, recorded_at FROM rl_ops.v_batch_status WHERE batch_id = '<batch ID>'
```

Go on only with `published`. Use batches of their own, not recorded tasks. Make these runs after the recording and the
second labelling (`docs/runbook.md`, steps 5 and 6) and after the baseline is committed (step 7). They may come before the
live evaluation (step 9), which reads only the recorded snapshots. Do not change the prompt or another file of
`triage_evals/config_inputs.yaml` because of what these runs show.

### 2.2 Proposal

Set the switch to `true` (`docs/runbook.md`, step 8), wait 10 seconds and ask. `C:/<folder>/record.json` is a new file
outside the repository:

```bash
$PY -m triage_agent.ask --batch-id <batch ID> --profile rl-data-agent --endpoint <gateway URL> --out C:/<folder>/record.json
```

Whatever the agent proposes is the result of this run. Do not ask again until the answer fits: a proposal that no action
belongs to ends the run here, and it stays in the report.

### 2.3 Store

The owner stores the proposal, never the agent. An existing object is never replaced.

```bash
$PY -m triage_ops.proposal_store --record C:/<folder>/record.json --dry-run
$PY -m triage_ops.proposal_store --record C:/<folder>/record.json --profile <your profile> --bucket <lake bucket>
```

The second command prints the proposal, its ID, its SHA-256 and the actions that may be started for it. `created_at`, the
start of the measured time, is the time of this command.

### 2.4 Read, compare, start, approve

**Why the hash.** An ID is only a name: what is stored under it could change between reading and executing. The hash belongs
to the exact bytes. The job reads the object itself, and refuses when its bytes are not the ones with the approved hash. So
the approval covers the text you read and no other. That holds only if you **read the text whose hash you approve**. A
hash copied from somewhere without reading proves nothing.

The job cannot show you the text: it has no role and has read nothing until you approve. So read it before, on your own
computer.

1. Fetch the stored object, take its hash and read it. Let `aws.exe` write the file itself, so that the bytes are the
   stored ones. `build/` is not in Git.

   ```bash
   aws.exe s3 cp s3://<lake bucket>/ops/proposals/brief-15/<proposal ID>.json build/proposal.json --region eu-north-1 --profile <your profile>
   sha256sum build/proposal.json
   $PY -m json.tool build/proposal.json
   ```

   `json.tool` prints every unusual character as an escape, so an invisible one cannot hide.
2. Read all of it, and decide:
   - `batch_id` is the batch of the incident, and `action` is what you expect.
   - `violations` is `[]`. Otherwise the policy wrote this text, not the agent, and **no action follows from it**. The
     command of 2.3 does not store such a proposal, and the job refuses it.
   - `summary` is written by a model that read untrusted data. It is an argument, not a fact. Look at the evidence yourself.
   - For `unpublish_batch`: `escalate` says only that a person has to look. That this batch should be removed is **your**
     decision. The job refuses it for every diagnosis but `poisoned_record`: for an outage the batch is the last good one.
3. On GitHub: Actions, `brief-15-data-action`, "Run workflow", branch `main`. Enter the ID, the hash **from step 1** and the action.
4. The run waits for `data-ops`. Its title shows the action, the ID and the hash. Compare the whole hash with step 1, not
   only its first characters. If one of the three differs, reject.
5. Approve. Start the next run only after this one has ended: a third start would replace a waiting second one.

### 2.5 Action

The switch has to be `true` when the job checks it. The summary of the run shows the ID, the hash and the action, and a line
`started` when the state machine was started. The log has one line, `started <execution name>` or `refused: <code>`:

| Code | Meaning |
|---|---|
| `invalid_arguments`, `unknown_action` | a mistyped input |
| `invalid_environment` | the names in the workflow are wrong, or the secret `ACCOUNT_ID` is missing |
| `proposal_not_read`, `proposal_too_large` | no such object, or no right to read it |
| `hash_mismatch` | the stored bytes are not the approved ones. Do not take the new hash and try again: find out who changed them |
| `invalid_proposal` | the object does not have the form of section 9 |
| `proposal_replaced_by_policy` | `violations` is not empty: the proposal is not the model's own |
| `action_not_allowed_for_proposal` | the table does not allow this action for this action and diagnosis of the proposal |
| `switch_off` | the switch is not exactly `true`, or cannot be read |
| `already_started` | this proposal has started this action before |
| `internal_error` | something unexpected; nothing was started |
| `start_not_confirmed` | no clear answer. Look for the execution first; a new try cannot start it twice |

"Started" is not "done". The end is in the table.

An approval can start its action once, also when that action failed. For another try store the proposal again (2.3): it gets
a new ID, and needs a new reading and a new approval.

### 2.6 Verification

As the operator in the workgroup `rl-data-ingest`:

```sql
SELECT status, detail, recorded_at, approved_run, proposal_sha256
FROM rl_ops.ops_actions WHERE proposal_id = '<proposal ID>' ORDER BY recorded_at
```

Expected: `started`, then `succeeded`. `approved_run` is the number in the address of the GitHub run, and the hash is the one
you approved. `refused` means that the batch was no longer in the right state: a correct end, not an error.

| Action | Also check |
|---|---|
| `rebuild_marts` | The state machine builds nothing. Start the workflow `dbt-deploy` and approve it. Then `rl_ops.ops_releases` has a row whose `started_at` is later than the `succeeded` row |
| `unpublish_batch` | `v_batch_status` shows `unpublished` with `rows_deleted` above 0, and `SELECT count(*) FROM rl_stg.stg_events WHERE batch_id = '<batch ID>'` gives 0 |

After the last run set the switch back to `false`.

## 3. The two negative tests

Each needs a proposal of its own that an action belongs to, stored as in 2.3. Neither counts as one of the six runs.

**A changed proposal with the old hash.** Our command never replaces an object, so the owner plays the attacker:

1. Store a proposal and note its hash. Fetch it (2.4, step 1), change one word in `summary`, and copy the file back over
   the same key with `aws.exe s3 cp` and `<your profile>`.
2. Start the workflow with the ID and the **old** hash, and approve.
3. Expected: the job fails with `refused: hash_mismatch`. Never use this ID again.

**The switch is off.**

1. Store a proposal. Set the switch to `false` and wait 10 seconds.
2. Start the workflow with the right ID, hash and action, and approve.
3. Expected: the job fails with `refused: switch_off`.

For both, `rl_ops.ops_actions` has **no** row for the ID, because the state machine never started. The proof is the log
of the run. Keep its link.

## 4. Which drills can give the six runs

Two things have to come together: the agent proposes an action that the table knows, and the batch is `published`. The
table below follows `../brief-12/drills/data/catalogue.yaml` and the output policy. What the model will answer is not known.

| Drill | Batch ends as | Right proposal | Action | A useful run? |
|---|---|---|---|---|
| `late_data`, 5 variants | published | `backfill_marts` | `rebuild_marts` | yes for the chain, but no number changes (below) |
| `poisoned_record`, 5 variants | published | `escalate` | `unpublish_batch` | yes, and the rows are really gone. |
| `upstream_outage` | the last batch is published and good | `escalate` | none | no: the table refuses it, because it would remove good data |
| `duplicate_batch` | published, 0 new rows | not a rebuild; perhaps `escalate` | none | no: there is nothing to remove, and the table refuses it |
| `bad_publish` | published and wrong | no check sees the fault, so probably `no_action` | none | no. The case where removing helps most is the one the agent cannot see |
| `control` | published | `no_action` | none | no |
| `schema_drift`, `null_explosion`, `unit_change` | quarantined | `keep_quarantined` or others | none | no: both actions need a published batch. With fewer than 5 earlier batches `unit_change` is published, an exception that no plan should use |

Only a `late_data` proposal can reach `rebuild_marts`: the policy replaces a `backfill_marts` with any other diagnosis.

**So, honestly:**

- **With `rebuild_marts` alone, six different useful runs are not possible.** There are five variants of `late_data`, so at
  most **five** different runs. A sixth would repeat a variant with another seed. All of them prove the same path.
- **None of those five changes a number in a mart.** All drills use the source `synthetic_drills`, which the marts of
  Brief 11 leave out. They prove proposal, approval, hash, start and record, and that a build ran afterwards. They do not
  prove a corrected mart.
- **With `unpublish_batch` six are possible.** Recommended: three `late_data` (variants 1, 4 and 5) and three
  `poisoned_record` (variants 1, 3 and 4). Then three of the six change data, and the change can be checked.
- Every number is an upper limit. If the agent proposes something else, the run ends in step 2.2. Report it as such, for
  example "4 of 6 drills reached an action", and do not replace it silently.

## 5. The measurement

`triage_ops.action_report` needs the rows of `rl_ops.ops_actions` as a JSON list of objects. As the operator, in the
workgroup `rl-data-ingest` (this query has never run):

```sql
SELECT json_format(CAST(array_agg(MAP(
  ARRAY['proposal_id', 'action', 'status', 'execution_name', 'proposed_at', 'requested_at', 'recorded_at'],
  ARRAY[proposal_id, action, status, execution_name,
        CAST(proposed_at AS VARCHAR), CAST(requested_at AS VARCHAR), CAST(recorded_at AS VARCHAR)]
)) AS JSON)) AS rows_json
FROM rl_ops.ops_actions
```

Copy the one value from the Athena console into a file, saved as UTF-8 without a byte order mark. Then:

```bash
$PY -m triage_ops.action_report C:/<folder>/rows.json
```

It gives two times per run, in seconds: from the stored proposal to the approved start, and to the end of the action. It gives
no average, and lists a run without a clear end with the reason. Mind what the numbers are: they contain the time the owner
took to read, the start of a GitHub runner and the clocks of several computers. The time of the model is not in them.

Report next to them: that one person approved work in their own lab, how many drills did not reach an action, the results of
the two negative tests, and which of the runs changed data.
