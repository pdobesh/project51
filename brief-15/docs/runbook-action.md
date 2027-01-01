# Runbook: one approved action on data

Run on 2027-01-01: 2 of 10 drills reached a successful action, 2 of 2 refusals shown ([results](../results/action/README.md)).

State when the workflow came to the root, before the run of 2027-01-01: **no action had run.** The two roles, the table, the environment `data-ops` and the
stack `15-action` exist (the state machine `rl-data-action` had 0 executions), and the gateway is in `ENFORCE`. From now on an
action can be started. No proposal is stored and no time is measured. On 2026-12-31 the chain from the proposal (2.2) to the report
(section 5) ran offline: the bash commands from 2.2 on, every script step of the workflow and the definition of the machine,
against stand-ins for AWS, GitHub and the model. Nothing of it has run on AWS or GitHub. The contract is `docs/interfaces.md`, section 9.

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
step says otherwise, and paths are relative to that folder. The SQL is for the Athena console, workgroup `rl-data-ingest`.
`<your profile>` is a profile of yours that may read and write `ops/proposals/` in the lake bucket and set the switch;
`rl-data-agent` and `rl-data-operator` are your profiles of those roles.

## 1. What has to exist first

**When.** Only after the recording of the 43 tasks, the second labelling (`docs/runbook.md`, steps 5 and 6) and the committed
baseline (step 7). The actions may come before the live evaluation (step 9), which reads only the recorded snapshots, but never at
the same time: both use the same quota of the model.

| # | What | Notes |
|---|---|---|
| 1 | ADR 0005 accepted and naming the job `data-action` | `id-token: write` is allowed only on a job that an accepted ADR names (`../docs/lab-settings.md`). Done: accepted on 2026-12-23 |
| 2 | Everything that `docs/runbook.md` needs for one live triage (its steps 0 to 4 and 8) | also the drill tools of Brief 12, which have made the 43 recorded runs by then |
| 3 | `../tools/oidc_env.sh` | done: Brief 11's script is in the root, and its list of roles has `rl-data-ci-action` |
| 4 | `requirements-action.txt` | done: `boto3`, `jsonschema` and what they need, with hashes. Installed on Linux with Python 3.12 on 2026-12-31, never on the runner |
| 5 | Roles through the shared bootstrap: `rl-data-ci-action` for the job, `rl-data-action` for the state machine | done. The first one trusts only `data-action.yml` on `main` in the environment `data-ops` |
| 6 | The table `rl_ops.ops_actions` | done, not by hand: the `migrate` step of `dbt-deploy.yml` (`../brief-11/ci/dbt_deploy.sh`) ran the migration in `ops/migrations/` |
| 7 | The stack `infra/15-action`, after `11-lake` and `12-ingest` | done on 2026-12-31. Deploying starts nothing: no rule or schedule points at the machine, and of the lab's roles only `rl-data-ci-action` may start it, which trusts only the workflow of row 10. A change of the machine waits in the shared `terraform.yml` as `apply-15-action`: read its plan and approve it before the first action |
| 8 | On GitHub: the environment `data-ops` | required reviewer: the owner. Branch: only `main`. No admin bypass. **"Prevent self-review" stays off**: with it, the only reviewer could not approve their own run. Done on 2026-12-26 |
| 9 | On GitHub: the repository secret `ACCOUNT_ID` | the only secret; an identifier that GitHub masks in logs. Done on 2026-12-26 |
| 10 | The workflow in the root of the repository, on `main` | `../.github/workflows/data-action.yml`, the same file as in `handover/`; a test compares the two. It came **last**, just before the negative tests of section 3, because GitHub starts only a workflow that is on the default branch: from then on an action can be started |
| 11 | The ingest rule `rl-data-ingest` on | step 4 of `../brief-12/docs/runbooks/owner.md`; without it a drill batch lands and nothing happens. It may stay on after that runbook's step 10 |

**The environment has to exist before the workflow reaches `main`.** Look at its protection before the merge and
before the first run; this prints `false` (no bypass) and `1` (one reviewer):

```bash
gh.exe api repos/pdobesh/project51/environments/data-ops --jq '.can_admins_bypass, (.protection_rules[].reviewers // [] | length)' </dev/null
```

A job that names a missing environment makes GitHub create one without any protection, and the run would go on without an
approval. So never delete or rename `data-ops` while the workflow is in the root.

**Try the statement that writes the table, before the first drill.** `infra/15-action/sql/write_action.sql` has question marks in the list
of a `SELECT`; until 2026-12-31 the lab had used them only in a `WHERE`. If Athena refuses that, every action ends as `EndNotRecorded`:
no data changes, and no run succeeds. This sends the same text without the `INSERT` and only reads. It has to print `SUCCEEDED`:

```bash
SQL="SELECT n.* $(sed -n '/^FROM (/,$p' infra/15-action/sql/write_action.sql | tr '\n' ' ')"; X="'test'"; T="'2026-12-31T20:00:00Z'"
Q=$(aws.exe athena start-query-execution --work-group rl-data-ingest --region eu-north-1 --profile rl-data-operator --query-string "$SQL" \
  --execution-parameters "$X" "$X" "$X" "$X" "$X" "$T" "$T" "$X" "$X" "$X" "$X" --query QueryExecutionId --output text </dev/null | tr -d '\r')
sleep 10; aws.exe athena get-query-execution --query-execution-id "$Q" --region eu-north-1 --profile rl-data-operator \
  --query "QueryExecution.Status.[State, StateChangeReason]" --output text </dev/null
```

**No dbt release from the last build before step 9 to the end of step 12 of `../brief-14/docs/runbook-owner.md`.** A `late_data`
drill waits for a dbt build, and `rebuild_marts` ends with one (2.6). Make these runs before that time or after it.
`unpublish_batch` needs no build.

## 2. One run

**The order:** one drill and its proposal (2.1 and 2.2), then the two negative tests with that proposal (section 3), then
the runs. The tests have to fail before a run that succeeds means anything.

**In every new terminal**, with your own profile in the first line:

```bash
MINE='<your profile>'
```

```bash
cd /mnt/c/pokusy/project51/brief-15
PY=build/agent-venv/Scripts/python.exe
ACCOUNT=$(aws.exe sts get-caller-identity --query Account --output text | tr -d '\r'); LAKE=rl-data-lake-$ACCOUNT-eu-north-1
GATEWAY_ID=$(aws.exe bedrock-agentcore-control list-gateways --region eu-north-1 --query "items[?name=='rl-data-tools'].gatewayId" --output text | tr -d '\r')
GATEWAY=$(aws.exe bedrock-agentcore-control get-gateway --region eu-north-1 --gateway-identifier "$GATEWAY_ID" --query gatewayUrl --output text | tr -d '\r')
echo "bucket ${#LAKE} characters, gateway ${#GATEWAY} characters"
```

It prints 36 and 87 characters. With other numbers a call timed out or the sign-in has expired: run the block again.
`$PY` is the Windows Python of step 0 of `docs/runbook.md`. Never `export` a profile. `aws.exe` prints bucket names and ARNs with
the account ID: do not copy its output into a public place.

### 2.1 Drill

Send one drill batch (section 4 says which). Brief 12's runner sends it, in the terminal of step 3 of
`../brief-12/docs/runbooks/owner.md`. That terminal is in `brief-12/` and has **another `$PY`**, so keep the two apart.

The variant follows the run number: runs 6 to 10 are variants 1 to 5 again. Take run numbers that were not used yet. When the
recording used only runs 1 to 5, they are:

| Class | Variants of section 4 | Run numbers |
|---|---|---|
| `late_data` | 1, 4, 5 | 6, 9, 10 |
| `poisoned_record` | 1, 3, 4 | 6, 8, 9 |

One command is one run; the number stands after `--first-run`:

```bash
$PY tools/data_drill.py --class late_data --runs 1 --first-run 6 --operator-profile "$OPERATOR"
```

```bash
$PY tools/data_drill.py --class poisoned_record --runs 1 --first-run 6 --operator-profile "$OPERATOR"
```

| Class | What else it needs | Where its record lands, in `brief-12/` | In Brief 12's table? |
|---|---|---|---|
| `late_data` | a dbt build. The runner keeps its terminal and waits for two hours at most, so send the next `late_data` from another one. One build serves all three: after the last action, and not before the time that the runners print, run the workflow `brief-11-dbt-deploy` on `main` with the action `build` and approve it in `data` | a result file in `results/data-drills/`, with evidence | **yes.** Every result file counts, so these runs add to the `late_data` row. Never delete one |
| `poisoned_record` | nothing | a run record only, `results/run-records/<batch_id>.json` | no |

The runner prints the batch ID with its last status. The same from the table:

```sql
SELECT status, rows_inserted, landed_at, recorded_at FROM rl_ops.v_batch_status WHERE batch_id = '<batch ID>'
```

Go on only with `published`. Use batches of their own, not recorded tasks. Do not change the prompt or another file of
`triage_evals/config_inputs.yaml` because of what these runs show.

### 2.2 Proposal

Back in the terminal of this brief. Set the switch to `true`:

```bash
aws.exe ssm put-parameter --name /rl/data/agent/enabled --value true --overwrite --region eu-north-1 --profile "$MINE"
```

Wait 10 seconds and ask, **at once after the drill has printed `published`** and before the next drill. A live triage reads the source as
it is at the moment of the question. More than 480 seconds after the last landing (`freshness_window_seconds` in
`../brief-12/checks/limits.yaml`) the evidence shows a source that stopped sending. Then `upstream_outage` is a right answer, and no
action belongs to it. The record is a new file in `build/`, which is not in Git:

```bash
BATCH='<batch ID>'
```

```bash
$PY -m triage_agent.ask --batch-id "$BATCH" --profile rl-data-agent --endpoint "$GATEWAY" --out "build/$BATCH-record.json"
```

Whatever the agent proposes is the result of this run. Do not ask again until the answer fits: a proposal that no action
belongs to ends the run here, and it stays in the report. The same holds for `violations` other than `none` (exit code 1): the
policy replaced the answer, and 2.3 refuses the record.

There are two cases without an answer of the agent, and only after them you may ask again. `failed: ...`: the connection
broke and no file was written. `run_error:disabled` with 0 model calls: the switch was not on. The file exists then, so
give the next one another name that ends in `-record.json` too.

### 2.3 Store

The owner stores the proposal, never the agent. An existing object is never replaced.

```bash
$PY -m triage_ops.proposal_store --record "build/$BATCH-record.json" --dry-run
```

```bash
$PY -m triage_ops.proposal_store --record "build/$BATCH-record.json" --profile "$MINE" --bucket "$LAKE"
```

The first command ends with `Startable:` and the actions, or `nothing`. The second one prints the proposal, its ID, its SHA-256
and the action to enter. `created_at`, the start of the measured time, is the time of this command.

- `refused: <code>`: nothing was stored. `proposal_replaced_by_policy` means that `violations` is not empty.
- `not stored: <code>`: nothing usable was stored. After `already_exists` or the name of a timeout run the command again;
  `AccessDenied` or a missing token means the wrong profile or an expired sign-in.
- The same record may be stored more than once. Every time it gets a new ID and with it a new hash; use only the ID and
  the hash that belong together.

### 2.4 Read, compare, start, approve

**Why the hash.** An ID is only a name: what is stored under it could change between reading and executing. The hash belongs
to the exact bytes. The job reads the object itself, and refuses when its bytes are not the ones with the approved hash. So
the approval covers the text you read and no other. That holds only if you **read the text whose hash you approve**. A
hash copied from somewhere without reading proves nothing.

The job cannot show you the text: it has no role and has read nothing until you approve. So read it before, on your own
computer.

1. Fetch the stored object, take its hash and read it. Let `aws.exe` write the file itself, so that the bytes are the
   stored ones.

   ```bash
   ID='<proposal ID>'
   ```

   ```bash
   aws.exe s3 cp "s3://$LAKE/ops/proposals/brief-15/$ID.json" "build/$ID.json" --region eu-north-1 --profile "$MINE"
   SHA=$(sha256sum "build/$ID.json" | cut -d' ' -f1); echo "$SHA"
   $PY -m json.tool "build/$ID.json"
   ```

   The hash has to be the one that 2.3 printed. If it is another one, stop: somebody changed the object in between.
   `json.tool` prints every unusual character as an escape, so an invisible one cannot hide.
2. Read all of it, and decide:
   - `batch_id` is the batch of the incident, and `action` is what you expect.
   - `violations` is `[]`. Otherwise the policy wrote this text, not the agent, and **no action follows from it**. The
     command of 2.3 does not store such a proposal, and the job refuses it.
   - `summary` is written by a model that read untrusted data. It is an argument, not a fact. Look at the evidence yourself.
   - For `unpublish_batch`: `escalate` says only that a person has to look. That this batch should be removed is **your**
     decision. The job refuses it for every diagnosis but `poisoned_record`: for an outage the batch is the last good one.
3. On GitHub: Actions, `brief-15-data-action`, "Run workflow", branch `main`. Enter the ID, the hash **from step 1** and the action.
   **What you enter is public at once:** it stands in the title of the run before anything checks it, and a title is not a log, so do not
   count on GitHub to mask it. Never paste a path or an ARN there: they hold the account ID. If it happened, reject the
   run, delete it on its page, and tell the session.
4. The run waits for `data-ops`. Its title shows the action, the ID and the hash. Compare the whole hash, not only its first
   characters: copy it from the title and let the shell compare. The title has 134 characters at most. GitHub documents no
   limit, and on 2026-12-31 a run in another public repository showed one of 313 characters whole. If yours is cut, reject.

   ```bash
   [ '<hash from the title>' = "$SHA" ] && echo same || echo DIFFERENT
   ```

   If one of the three differs, reject. A rejected run has started nothing.
5. Approve: "Review deployments", `data-ops`, "Approve and deploy". Start the next run only after this one has ended: a third
   start would replace a waiting second one.

### 2.5 Action

The switch has to be `true` when the job checks it. The summary of the run shows the ID, the hash and the action, and the line
`started: yes` when the state machine was started. The log of the last step has one line, `started <execution name>` or
`refused: <code>`:

| Code | Meaning |
|---|---|
| `invalid_arguments`, `unknown_action` | an input that the first step let through and the program does not know, for example an ID with a date that does not exist |
| `invalid_environment` | the names in the workflow are wrong, or GitHub gave a run ID or a user name of an unknown form |
| `proposal_not_read`, `proposal_too_large` | no such object, or no right to read it; larger than 64 KiB |
| `hash_mismatch` | the stored bytes are not the approved ones. Do not take the new hash and try again: find out who changed them |
| `invalid_proposal` | the object does not have the form of section 9 of `docs/interfaces.md` |
| `proposal_replaced_by_policy` | `violations` is not empty: the proposal is not the model's own |
| `action_not_allowed_for_proposal` | the table does not allow this action for this action and diagnosis of the proposal |
| `switch_off` | the switch is not exactly `true`, or cannot be read |
| `already_started` | this proposal has started this action before. In a rare case it was this very run: the answer of AWS was lost, and the second try found the execution ended. Look at the rows (2.6): `approved_run` names the run that started it |
| `internal_error` | something unexpected; nothing was started |
| `start_not_confirmed` | no clear answer. Look for the execution first (2.7); a new try cannot start it twice |

A run can also stop before that step. Then there is no such line, and nothing was started:

| Text in the log | Meaning |
|---|---|
| `proposal_id has the wrong form`, `sha256 has the wrong form` | a mistyped input, often a space |
| `oidc_env: ACCOUNT_ID is empty or not 12 digits ...` | the secret of row 9 is missing |
| `oidc_env: AWS refused the role ...` | the trust of the role does not fit: compare the printed claims with `bootstrap/policies/ACTION_ROLES.md` |

After `switch_off`, `proposal_not_read`, `invalid_environment` or `internal_error` nothing was started either. Remove the cause
and start the workflow again with the same three inputs.

"Started" is not "done". The end is in the table, and the run on GitHub stays green also when the action is then refused or fails.

An approval can start its action once, also when that action failed. For another try store the proposal again (2.3): it gets
a new ID, and needs a new reading and a new approval.

**A proposal does not expire.** The job starts one that is months old as well, and Step Functions forgets the name of an execution
90 days after its end: then the same three inputs could start the action a second time. So approve only a proposal that you
stored for this run.

### 2.6 Verification

```sql
SELECT status, detail, recorded_at, approved_run, proposal_sha256
FROM rl_ops.ops_actions WHERE proposal_id = '<proposal ID>' ORDER BY recorded_at
```

Expected: `started`, then `succeeded`. `approved_run` is the number in the address of the GitHub run, and the hash is the one
you approved. How long it takes is not known.

| `status` | `detail` | What happened | What to do |
|---|---|---|---|
| `started` | `started` | the first row, before anything else | no second row after some minutes: 2.7 |
| `succeeded` | `checked` | `rebuild_marts`: the batch is still published. Nothing was built | the build, below |
| `succeeded` | `unpublished` | `unpublish_batch`: the rows are gone | check it, below |
| `refused` | `not_published` | the batch was no longer `published`. Nothing was changed: a correct end, not an error | look at `rl_ops.v_batch_status` |
| `refused` | `unknown_action` | the machine and `triage_ops/actions.py` disagree. Nothing was changed | tell the session |
| `failed` | `start_not_recorded` | Athena did not write the first row, so this row is the only one. Nothing was changed. The report (section 5) lists the run as incomplete, "no row started" | store again (2.3), new approval |
| `failed` | `status_not_read` | Athena did not answer. Nothing was changed | store again (2.3), new approval |
| `failed` | `unpublish_failed`, `unpublish_not_confirmed` | the removal failed, or its end is not known | 2.7 |

Only the state machine writes this table, one row for each transition, and no row is ever changed. Do not correct or delete a row by
hand: another try has its own ID and its own rows. In the Step Functions console only `succeeded` is green; an execution that
ended as `refused` or `failed` is red there on purpose.

**After `rebuild_marts`** start the workflow `brief-11-dbt-deploy` on `main` with the action `build` and approve it in `data`. A
build that began before the action does not count; one build after the last action serves all three. Then this has a row:

```sql
SELECT release_id, started_at, finished_at FROM rl_ops.ops_releases
WHERE started_at > (SELECT max(recorded_at) FROM rl_ops.ops_actions WHERE proposal_id = '<proposal ID>' AND status = 'succeeded')
```

**After `unpublish_batch`** the first query shows `unpublished` with `rows_deleted` above 0, and the second one 0:

```sql
SELECT status, reason, rows_deleted FROM rl_ops.v_batch_status WHERE batch_id = '<batch ID>'
```

```sql
SELECT count(*) AS rows_left FROM rl_stg.stg_events WHERE batch_id = '<batch ID>'
```

After the last run set the switch back to `false`. When another brief still needs the agent, leave it `true` and tell the
session of that brief; its runbook turns it off:

```bash
aws.exe ssm put-parameter --name /rl/data/agent/enabled --value false --overwrite --region eu-north-1 --profile "$MINE"
aws.exe ssm get-parameter --name /rl/data/agent/enabled --region eu-north-1 --query Parameter.Value --output text
```

### 2.7 A run hangs, or its end is not clear

**Start nothing a second time before you know how the first one ended.** "Start again" always means a new run with the same three
inputs. Never use "Re-run jobs" for this workflow: it takes the code of the old commit, and it keeps the number of the run, so
`approved_run` would no longer name one approval.

Do not stop an execution and never redrive one: stopping `rl-data-action` does not stop the `rl-data-unpublish` it started, and
stopping that one can leave a `DELETE` running and the lock of the pipeline held (`../brief-12/docs/runbooks/data-quarantine.md`, step 5).

Both executions have the same name, `<proposal ID>-<action>`. Look at them, with `$ID` from 2.4:

```bash
ACTION=unpublish_batch
```

```bash
for M in rl-data-action rl-data-unpublish; do echo "$M:"; aws.exe stepfunctions describe-execution --execution-arn "arn:aws:states:eu-north-1:$ACCOUNT:execution:$M:$ID-$ACTION" --region eu-north-1 --query "[status, error, startDate, stopDate]" --output text; done
```

`ExecutionDoesNotExist` means that it was never started; right after a start look again a minute later. For `rebuild_marts` the second
one never exists. After `AccessDenied` add `--profile "$MINE"`, or look in the Step Functions console.

| What you see | What to do |
|---|---|
| the GitHub run is "Waiting" | it waits for your approval. Nothing has started |
| the GitHub run is "Queued" or "Pending" for a long time | an earlier run of this workflow still waits: approve or reject that one. If there is none, cancel this run and start a new one |
| the job was cancelled or ended after its limit of 10 minutes, without `started` or `refused`; or `start_not_confirmed` | look at `rl-data-action`. It exists: go on with 2.6. It does not, also a minute later: start the workflow again with the same three inputs. When `start_not_confirmed` comes a second time and there is still no execution, stop and tell the session: then AWS refuses the start, and a repeat does not help |
| `rl-data-action` is `RUNNING` | leave it. For a removal it asks every 20 seconds how `rl-data-unpublish` goes, for about an hour at most, and then writes its end. Still `RUNNING` after two hours: tell the session |
| `rl-data-action` has ended, but there is only the row `started` (`EndNotRecorded`, or somebody stopped it) | the end row was not written, and nobody adds it by hand. `rebuild_marts` changes nothing, so store again. For `unpublish_batch` the action may have been done: go on as after `unpublish_not_confirmed` |
| `rl-data-action` is `FAILED` with `EndNotRecorded`, and there is no row at all | nothing was changed: without the row `started` no action begins. Neither row could be written, most likely because the role `rl-data-action` misses a right. Do not repeat it, tell the session. After the repair store again (2.3), new approval |
| `rl-data-action` is `FAILED` with `InvalidInput`, and there is no row at all | nothing was started. Tell the session: the job and the machine disagree about the input |

**`unpublish_not_confirmed`** means that `rl-data-action` stopped asking. The removal may still run, or have succeeded. Look at
`rl-data-unpublish`:

| `rl-data-unpublish` | What to do |
|---|---|
| `RUNNING` | wait until it ends. For the lock alone it waits up to 15 minutes. No new approval meanwhile |
| `SUCCEEDED` | the rows are gone. Check it with the two queries of 2.6. No new approval |
| `FAILED`, `TIMED_OUT`, `ABORTED` | as after `unpublish_failed`, below |
| does not exist | the removal never began and nothing was changed: store again (2.3), new approval |

**`unpublish_failed`** means that `rl-data-unpublish` ended without success. Its `error` says more:

- `NotRemovable`: nothing was changed. The batch is already removed, or it had put no rows of its own into the table. There is
  nothing to repeat.
- `UnpublishFailed`, or it was stopped: the lock was not free for 15 minutes, or a step failed, perhaps after the `DELETE`. In
  Athena, workgroup `rl-data-ingest`, recent queries, wait until no `DELETE` runs. While `v_batch_status` still shows `published`, store
  the proposal again (2.3) and approve it anew: the new run removes what is left, or only writes the missing row. In
  the second case `rows_deleted` is 0, and that is right.

In all these cases the `failed` row stays, and `triage_ops.action_report` counts the run as `failed`; without an end row it counts as
incomplete. Write next to it what `v_batch_status` showed in the end. A second try is a run of its own.

## 3. The two negative tests

They come first, before the six runs, and neither counts as one of them. They need no drill of their own: take the record of the first
proposal that an action belongs to (`Startable:` in 2.3 names one) and store it again for each test, so that each has its own ID.

**Set the switch to `false` before both tests** (the command at the end of 2.6). The job compares the hash before it reads the
switch, so the first test still has to end as `hash_mismatch`. And if something in it went wrong, no action starts.

**A changed proposal with the old hash.** Our command never replaces an object, so the owner plays the attacker:

1. Store the record (2.3), set `ID` to the new ID and fetch the object with the commands of 2.4, step 1. `$SHA` is now the **old** hash.
2. Put one word into `summary` and copy the changed file over the same key. `build/$ID.json` stays as you read it, for section 5.1:

   ```bash
   sed 's/"summary":"/"summary":"Changed. /' "build/$ID.json" > "build/$ID-changed.json"
   aws.exe s3 cp "build/$ID-changed.json" "s3://$LAKE/ops/proposals/brief-15/$ID.json" --region eu-north-1 --profile "$MINE"
   ```
3. Prove that the changed text is really stored. The two hashes have to **differ**; if they are the same, go back to item 2:

   ```bash
   aws.exe s3 cp "s3://$LAKE/ops/proposals/brief-15/$ID.json" "build/$ID-stored.json" --region eu-north-1 --profile "$MINE"
   echo "old $SHA"; sha256sum "build/$ID-stored.json"
   ```
4. Start the workflow with the ID, the **old** hash and the action, and approve.
5. Expected: the job fails with `refused: hash_mismatch`. Never use this ID again.

**The switch is off.**

1. Store the record once more (2.3), set `ID` to the new ID and do step 1 of 2.4. Check that the switch is off; this prints `false`:

   ```bash
   aws.exe ssm get-parameter --name /rl/data/agent/enabled --region eu-north-1 --query Parameter.Value --output text
   ```
2. Start the workflow with the right ID, hash and action, and approve.
3. Expected: the job fails with `refused: switch_off`. Never use this ID again either: with the switch on, it would start.
   The code is the same when the job may not read the switch. Only the first real run, with the switch on, shows that it can.

Any other end is a finding: do not begin the six runs, tell the session. For both, `rl_ops.ops_actions` has **no** row, because the
state machine never started:

```sql
SELECT count(*) AS action_rows FROM rl_ops.ops_actions WHERE proposal_id IN ('<first ID>', '<second ID>')
```

The proof is the log of the run. Section 5.1 saves its link and the line with the code, before GitHub deletes the log. Never use
"Re-run jobs" on these two runs: with the switch on, the second one would start its action.

Then set the switch to `true` (2.2) and store the record a last time for the first real run.

## 4. Which drills can give the six runs

Two things have to come together: the agent proposes an action that the table knows, and the batch is `published`. The
table below follows `../brief-12/drills/data/catalogue.yaml` and the output policy. What the model will answer is not known.

| Drill | Batch ends as | Right proposal | Action | A useful run? |
|---|---|---|---|---|
| `late_data`, 5 variants | published | `backfill_marts` | `rebuild_marts` | yes for the chain, but no number is corrected (below) |
| `poisoned_record`, 5 variants | published | `escalate` | `unpublish_batch` | yes, and the rows are really gone |
| `upstream_outage` | the last batch is published and good | `escalate` | none | no: the table refuses it, because it would remove good data |
| `duplicate_batch` | published, 0 new rows | not a rebuild; perhaps `escalate` | none | no: there is nothing to remove, and the table refuses it |
| `bad_publish` | published and wrong | no check sees the fault, so probably `no_action` | none | no. The case where removing helps most is the one the agent cannot see |
| `control` | published | `no_action` | none | no |
| `schema_drift`, `null_explosion`, `unit_change`, `column_injection` | quarantined | `keep_quarantined` or others | none | no: both actions need a published batch. With fewer than 5 earlier batches `unit_change` is published, an exception that no plan should use |

Only a `late_data` proposal can reach `rebuild_marts`: the policy replaces a `backfill_marts` with any other diagnosis.

**So, honestly:**

- **With `rebuild_marts` alone, six different useful runs are not possible.** There are five variants of `late_data`, so at
  most **five** different runs. A sixth would repeat a variant with another seed. All of them prove the same path.
- **None of those five corrects a number in a mart.** All drills use the source `synthetic_drills`, which the marts made from
  events leave out. `mart_ingest_lag` counts the batches of every source, but the build of the drill itself has done that
  already. The runs prove proposal, approval, hash, start and record, and that a build ran afterwards. They do not
  prove a corrected mart.
- **With `unpublish_batch` six are possible.** Recommended: three `late_data` (variants 1, 4 and 5) and three
  `poisoned_record` (variants 1, 3 and 4). Then three of the six change data, and the change can be checked.
- Every number is an upper limit. If the agent proposes something else, the run ends in step 2.2. Report it as such, for
  example "4 of 6 drills reached an action", and do not replace it silently.

## 5. The measurement

`triage_ops.action_report` needs the rows of `rl_ops.ops_actions` as a JSON list of objects. It reads the first seven
columns; the other five are for the record, because the clean-up deletes the table. The query ran offline on DuckDB, never in
Athena:

```sql
SELECT json_format(CAST(array_agg(MAP(
  ARRAY['proposal_id', 'action', 'status', 'execution_name', 'proposed_at', 'requested_at', 'recorded_at',
        'proposal_sha256', 'batch_id', 'approved_run', 'requested_by', 'detail'],
  ARRAY[proposal_id, action, status, execution_name,
        CAST(proposed_at AS VARCHAR), CAST(requested_at AS VARCHAR), CAST(recorded_at AS VARCHAR),
        proposal_sha256, batch_id, approved_run, requested_by, detail]
)) AS JSON)) AS rows_json
FROM rl_ops.ops_actions
```

Copy the one value from the Athena console, without the heading `rows_json`, into the file `build/action/rows.json` with an editor, saved
as UTF-8 without a byte order mark (`mkdir -p build/action` first). It begins with `[{` and ends with `}]`. Do not use the downloaded CSV:
it doubles every quote. Then:

```bash
$PY -m triage_ops.action_report build/action/rows.json </dev/null | tr -d '\r' | tee build/action/report.md
```

`cannot be used: ...` names the row and the column. Never repair a row by hand; copy the value again.

It gives two times per run, in seconds: from the stored proposal to the approved start, and to the end of the action. It gives
no average, and lists a run without a clear end with the reason. Mind what the numbers are: they contain the time the owner
took to read, the start of a GitHub runner and the clocks of several computers. The time of the model is not in them. For
`rebuild_marts` the end is "checked and recorded": the dbt build that the owner starts afterwards is not in it either.

What happened to the data, for every action that succeeded. The query never ran; copy the whole answer into
`build/action/verification.txt`:

```sql
SELECT a.action, a.batch_id, b.status, b.rows_deleted, coalesce(e.n, 0) AS rows_left,
       (SELECT max(started_at) FROM rl_ops.ops_releases) > a.recorded_at AS build_after
FROM rl_ops.ops_actions a
JOIN rl_ops.v_batch_status b ON b.batch_id = a.batch_id
LEFT JOIN (SELECT batch_id, count(*) AS n FROM rl_stg.stg_events GROUP BY batch_id) e ON e.batch_id = a.batch_id
WHERE a.status = 'succeeded' ORDER BY a.recorded_at
```

`unpublish_batch`: `unpublished`, `rows_deleted` above 0, `rows_left` 0. `rebuild_marts`: `published`, `build_after` true.

Report next to the times: that one person approved work in their own lab, how many drills did not reach an action, the results of
the two negative tests, and which of the runs changed data.

### 5.1 What is committed

**When:** on the day of the last action, and before step 19 of `../brief-11/docs/runbook-owner.md`: the steps after it delete the table
and the proposals. **Who:** the owner collects the files with the commands below, in the checkout where the runs were made. A session
copies `build/action/` into `results/action/` of its worktree, writes the section "The approved action" of `README.md` with the points
above, runs `public-repo-security` and opens the pull request; the owner merges it. The other texts that change with it stand in step 10
of `docs/runbook.md`, under "Only after the last approved action". Git ignores `build/`, so nothing is published before the check,
and no file is in the way of a later pull. What each file shows: `results/action/README.md`.

The proposals and the records of the agent, also those of drills that led to no action:

```bash
mkdir -p build/action/proposals build/action/records
cp build/20*T*Z-????????????????.json build/20*T*Z-????????????????-stored.json build/action/proposals/
cp build/*-record.json build/action/records/
```

Every run of the workflow, with its link and the one line of its log. A run that you rejected has no such line:

```bash
for RUN in $(gh.exe run list --repo pdobesh/project51 --workflow data-action.yml --limit 100 --json databaseId --jq 'reverse | .[].databaseId' </dev/null | tr -d '\r'); do
  gh.exe run view "$RUN" --repo pdobesh/project51 --json displayTitle,url,createdAt,conclusion --jq '.displayTitle, .url, .createdAt, .conclusion' </dev/null
  gh.exe run view "$RUN" --repo pdobesh/project51 --log </dev/null | grep -oE 'started [0-9]{8}T[^ ]+|refused: [a-z_]+'; echo
done | tr -d '\r' | tee build/action/github-runs.txt
```

**The check.** `../tools/mask.py` replaces an account ID, an ARN, an S3 path, an e-mail or IP address, a key ID, a user folder and every ID
of the form of a UUID. When it has nothing to replace, the file is clean. An evidence ID such as `ev:athena:...` ends with the UUID
of an Athena query. It names nothing private and the proposal needs it, so `plain` takes it out of the comparison:

```bash
ACCOUNT=$(aws.exe sts get-caller-identity --query Account --output text </dev/null | tr -d '\r')
```

```bash
plain() { sed -E 's/ev:athena:[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}/ev:athena:query/g' "$1"; }
find build/action -type f | while read -r F; do plain "$F" | MASK_ACCOUNT_ID="${ACCOUNT:?sign in first}" python3 ../tools/mask.py | cmp -s - <(plain "$F") && echo "clean $F" || echo "FOUND $F"; done
```

It has to print `clean` for every file. `FOUND`, which a Windows line end causes too: do not commit the file and do not edit it, tell the
session. What wrote the file is repaired and writes it again. A proposal and a record of the agent cannot be written again: they stay
out, and the README says so. The session runs the same check on its copy, and the secret scan of `ci` looks once more.

**The hash.** This shows which of the proposals you read has started an action:

```bash
for F in build/action/proposals/*.json; do grep -q "$(sha256sum < "$F" | cut -d' ' -f1)" build/action/rows.json && echo "started     $F" || echo "not started $F"; done
```

`not started` is right for the three files of the negative tests, and for a proposal that you did not approve or the job refused.
