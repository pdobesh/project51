# Runbook: one approved action on data

State on 2026-12-23: prepared offline, **never run**. No stack, role, environment or table of this part exists yet, no
proposal is stored and no time is measured. The contract is `docs/interfaces.md`, section 9.

**What it is.** The agent proposes, a person reads the proposal, starts the workflow `data-action.yml` and approves it. The
job compares the hash of the stored proposal, checks the table of allowed actions and the switch, and starts one fixed
action of the state machine `rl-data-action`.

**What it is not**

- **`release_batch` is not built.** A batch gets into quarantine only through a failed validation or a failed block check,
  and the output policy forbids the release in both cases. The brief asks for this action; the owner decides whether it stays.
- **The pair `unpublish_batch` / `escalate` (only for `poisoned_record`) waits for the owner's decision.** The code has it. Until the owner accepts it,
  start `rebuild_marts` only.
- **One person starts, approves and checks every run, in their own lab.** This shows the mechanism, not a separation of
  duties, and every report of these runs has to say so.

Everything below is done by the owner. `OWNER_PROFILE`, `AGENT_PROFILE` and `OPERATOR_PROFILE` stand for the owner's
profiles: one that may write to the lake bucket and set the switch, and those of the roles `rl-data-agent` and
`rl-data-operator`. Commands run in `brief-15/`, in PowerShell, unless a step says otherwise.

## 1. What has to exist first

| # | What | Notes |
|---|---|---|
| 1 | Decisions: the second row of the table in section 9; ADR 0005 accepted and naming the job `data-action` | `id-token: write` is allowed only on a job that an accepted ADR names (`../docs/lab-settings.md`). The ADR names it, and is still a proposal |
| 2 | Everything that `docs/runbook.md` needs for one live triage (its steps 0 to 4 and 8) | also the drill generator and runner of Brief 12, which do not exist yet |
| 3 | `../tools/oidc_env.sh` | Brief 11 writes it. Its list of roles must have `rl-data-ci-action` |
| 4 | `requirements-action.txt` | not compiled yet. The job needs `boto3` and `jsonschema`, with hashes |
| 5 | Roles through the shared bootstrap: `rl-data-ci-action` for the job, `rl-data-action` for the state machine | the first one trusts only `data-action.yml` on `main` in the environment `data-ops` |
| 6 | The table `rl_ops.ops_actions` | the migration in `ops/migrations/`, run by Brief 12's `tools/migrate.py` |
| 7 | The stack `infra/15-action`, after `11-lake` and `12-ingest` | through a pull request, like every stack |
| 8 | On GitHub: the environment `data-ops` | required reviewer: the owner. Branch: only `main`. No admin bypass. **"Prevent self-review" stays off**: with it, the only reviewer could not approve their own run |
| 9 | On GitHub: the repository secret `ACCOUNT_ID` | the only secret; an identifier that GitHub masks in logs |
| 10 | The workflow in the root of the repository, on `main` | `handover/README.md`. GitHub shows "Run workflow" only for a file on the default branch |

**Create the environment before the workflow reaches `main`.** A job that names a missing environment makes GitHub create
one without any protection, and the run would go on without an approval.

## 2. One run

### 2.1 Drill

Send one drill batch (section 4 says which) and wait for its last status, as the operator in the workgroup `rl-data-ingest`:

```sql
SELECT status, rows_inserted, landed_at, recorded_at FROM rl_ops.v_batch_status WHERE batch_id = '<batch ID>'
```

Go on only with `published`. Use batches of their own, not recorded tasks, and make these runs after the live evaluation
(`docs/runbook.md`, step 9).

### 2.2 Proposal

Set the switch to `true` (`docs/runbook.md`, step 8), wait 10 seconds and ask. `<record.json>` is a new file outside the
repository:

```
python -m triage_agent.ask --batch-id <batch ID> --profile AGENT_PROFILE --endpoint <gateway URL> --out <record.json>
```

Whatever the agent proposes is the result of this run. Do not ask again until the answer fits: a proposal that no action
belongs to ends the run here, and it stays in the report.

### 2.3 Store

The owner stores the proposal, never the agent. An existing object is never replaced.

```
python -m triage_ops.proposal_store --record <record.json> --dry-run
python -m triage_ops.proposal_store --record <record.json> --profile OWNER_PROFILE --bucket <lake bucket>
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

1. Fetch the stored object, take its hash and read it. Copy it to a file; a redirect with `>` changes the bytes in PowerShell.

   ```
   aws s3 cp s3://<lake bucket>/ops/proposals/brief-15/<proposal ID>.json <proposal.json> --region eu-north-1 --profile OWNER_PROFILE
   (Get-FileHash <proposal.json> -Algorithm SHA256).Hash.ToLower()
   python -m json.tool <proposal.json>
   ```

   `json.tool` prints every unusual character as an escape, so an invisible one cannot hide.
2. Read all of it, and decide:
   - `batch_id` is the batch of the incident, and `action` is what you expect.
   - `violations` is `[]`. Otherwise the policy wrote this text, not the agent, and **no action follows from it**. The
     command of 2.3 does not store such a proposal, and the job refuses it.
   - `summary` is written by a model that read untrusted data. It is an argument, not a fact. Look at the evidence yourself.
   - For `unpublish_batch`: `escalate` says only that a person has to look. That this batch should be removed is **your**
     decision. The job refuses it for every diagnosis but `poisoned_record`: for an outage the batch is the last good one.
3. On GitHub: Actions, `data-action`, "Run workflow", branch `main`. Enter the ID, the hash **from step 1** and the action.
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
   the same key with `aws s3 cp` and `OWNER_PROFILE`.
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
| `poisoned_record`, 5 variants | published | `escalate` | `unpublish_batch` | yes, and the rows are really gone. **Only if the owner accepts the pair** |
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
- **With the second pair accepted, six are possible.** Recommended: three `late_data` (variants 1, 4 and 5) and three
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

```
python -m triage_ops.action_report <rows.json>
```

It gives two times per run, in seconds: from the stored proposal to the approved start, and to the end of the action. It gives
no average, and lists a run without a clear end with the reason. Mind what the numbers are: they contain the time the owner
took to read, the start of a GitHub runner and the clocks of several computers. The time of the model is not in them.

Report next to them: that one person approved work in their own lab, how many drills did not reach an action, the results of
the two negative tests, and which of the runs changed data.
