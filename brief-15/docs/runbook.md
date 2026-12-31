# Runbook: from the deployed stacks to a committed scoreboard

State on 2026-12-31: `15-triage` is deployed (2026-12-30), `15-action` too (2026-12-31), and the live decision matrix
passed (step 4). Nothing is recorded yet: steps 5 to 12 are open and none of their live commands has ever run. Where a
time is given, the basis is named. All other times are unknown, and the first run will show them.

**How to read it**

- "Owner" means the owner alone: every apply, every AWS profile that is not read-only, every GitHub setting, every
  drill, every label. "Anyone" means offline, also a Claude session. Commit and push only when the owner asks for it.
- **How a change reaches `main`:** a branch and worktree of Brief 15, `public-repo-security`, a pull request, rebase
  merge on your word. A direct push is refused.
- **Files that your run writes** (`results/gateway/`, the task folders and `left-out.yaml`, `results/`, the recordings)
  lie in your checkout of `main`. A session copies them into its worktree and opens the pull request. After the merge,
  move your untracked copies to `build/` (Git refuses to pull over them), then `git.exe pull --ff-only origin main`, and delete
  them only when `diff -r` finds no difference: labels and recordings cannot be made again for free.
- The commands are for WSL bash, in `/mnt/c/pokusy/project51/brief-15`, unless a step says otherwise. Windows programs
  end in `.exe`. A file that the Windows Python reads or writes gets a relative path or a `C:/...` path.
- **Paste one command at a time and wait for the prompt.** A Windows program (`$PY`, `aws.exe`) can swallow the lines that were pasted
  after it, and they never run. Lines joined with `&&` are one command, also over two lines.
- `$PY` is the Python of the live steps, `$CI_PY` the one of the offline steps (step 0). Both are plain shell variables:
  set them again in every new terminal.
- `rl-data-agent`, `rl-data-eval` and `rl-data-operator` are the names of your profiles of those three roles. `default`
  is `claude-ro`. `<your profile>` is a profile of yours with the rights the step names. A profile belongs to one command
  only; never `export` it (`../../CLAUDE.md`).
- † marks a command that was written on the same day as this text. Its `--help` or dry run was checked, no live run.
  Section "Commands to check again" lists them.

| Step | What | Who |
|---|---|---|
| 0 | Close the open points, prepare the computer | owner |
| 1 | Probe | owner |
| 2 | Roles through the shared bootstrap | owner |
| 3 | The stack `15-triage` through a pull request | owner approves |
| 4 | Live decision matrix | owner |
| 5 | Record 43 tasks | owner |
| 6 | Label twice, on two days | owner |
| 7 | Baseline: configuration A | anyone |
| 8 | One live triage through the gateway | owner |
| 9 | Live evaluation of B, twice | owner |
| 10 | Results, reference, scoreboard | anyone |
| 11 | The gate becomes a required check | owner |
| 12 | Switch off and remove | owner |

## 0. Before you start

**Open points.** Without them the later steps stop.

1. **The recorder runs as `rl-data-operator`** (owner, 2026-12-24). The role needed two reading statements more, which step 2
   brought: `bootstrap/policies/RECORDER_RIGHTS.md`. So the drills and the recording use one profile, `rl-data-operator`.
2. **The drill runner has never run on AWS** (`../brief-12/tools/data_drill.py`), only offline. Step 5 needs it, also for
   the poisoned batches (class `poisoned_record` in `../brief-12/drills/data/catalogue.yaml`).
3. Done: both environments of "The computer" below exist.

**What has to be deployed:** `11-lake`, `12-ingest` with its migrations, and `14-serve` with the gateway in `ENFORCE`.
In `LOG_ONLY` Cedar refuses nothing. Look, with the read-only profile:

```bash
aws.exe bedrock-agentcore-control list-gateways --region eu-north-1 --query "items[?name=='rl-data-tools'].gatewayId" --output text
aws.exe bedrock-agentcore-control get-gateway --region eu-north-1 --gateway-identifier <gateway ID> --query policyEngineConfiguration.mode
```

**The profiles.** `rl-data-agent` and `rl-data-eval` have to be in your AWS configuration after step 2. Only you write
them (`../../brief-14/docs/runbook-owner.md`, step 0). `rl-data-operator` is the one of step 3 of
`../../brief-12/docs/runbooks/owner.md`.

**The computer.** The live commands need boto3, which CI must not have, so they get an environment of their own. The
list has a Windows package in it (`pywin32`), so use the Windows Python, also from WSL:

```bash
py.exe -3.12 -m venv build/agent-venv
PY=build/agent-venv/Scripts/python.exe
$PY -m pip install --require-hashes --no-deps -r requirements-agent.txt
```

The offline steps and `pytest` use a second environment, without boto3:

```bash
py.exe -3.12 -m venv build/ci-venv
CI_PY=build/ci-venv/Scripts/python.exe
$CI_PY -m pip install --require-hashes --no-deps -r requirements-ci.txt
```

- Worked when: `$PY -m triage_agent.ask --batch-id 0123456789abcdef --dry-run`† prints the plan and
  `$PY -c "import boto3"` says nothing. The folder `build/` is not in Git.
- The free plan of the account ends on 2027-05-09 (`../brief-11/PLAN.md`). All live steps have to be done before.

## 1. Probe

- **Who:** owner. It is the shared probe of Brief 11, `../brief-11/tools/probe_data.py`; its header says how to call
  it. Its options were not checked for this text, because Claude sessions may not run it.
- **What it asks for us:** the calls of `probe.yaml`. Those with `when: after ...` make sense only after that stack.
  `glue-ops-tables` can pass only after the migrations of `rl_ops` have run too (step 2 of
  `../../brief-12/docs/runbooks/owner.md`); the format of the file cannot say that.
- **Time:** unknown.
- **Worked when:** the evidence file in `../brief-11/docs/evidence/` has an answer for every call of `brief-15`. Read
  each one against its `decides`. Two are critical: `agentcore-gateways` and `agentcore-policy-engines`.
- **If not:** AgentCore does not answer on this plan: stop, only the offline part can be built. The workgroup has no
  managed query results: do not give the evidence role an S3 write, go back to Brief 14. No partition projection on
  `rl_raw.events`: the role needs `glue:GetPartitions`, a change in `bootstrap/policies/`.

## 2. Roles

- **Done on 2026-12-26** (`../../brief-11/docs/runbook-owner.md`, step 6). The rest of this step is for a later change.
- **Who:** anyone checks, the owner applies the shared bootstrap of Brief 11 (`../../brief-11/bootstrap/`).
- **Offline check first:** `$CI_PY -m bootstrap.render --check`
- **Command for the deployment:** step 6 of `../../brief-11/docs/runbook-owner.md`, which deploys the roles of all
  briefs. **Follow it there**, its "Before" too: the environment `data-ops` has to exist with its protection. Use a
  terminal of its own: it works in `brief-11/` with another `PY`.
- **What has to be in its plan** ([bootstrap/policies/README.md](../bootstrap/policies/README.md)), on a first apply
  among everything of the other briefs:
  - the roles `rl-data-tool-evidence`, `rl-data-action` and `rl-data-ci-action`
    ([ACTION_ROLES.md](../bootstrap/policies/ACTION_ROLES.md));
  - the statement `B15InvokeEvidenceTool` on `rl-data-gateway`;
  - the two reading statements of the recorder on `rl-data-operator`
    ([RECORDER_RIGHTS.md](../bootstrap/policies/RECORDER_RIGHTS.md));
  - the fragments for `rl-data-ci-apply` and `rl-data-ci-plan`, each as a managed policy of its own;
  - from Brief 11's part: `iam:PassRole` for `rl-data-tool-evidence` and `rl-data-action` (never for
    `rl-data-ci-action`), and the state keys of `15-triage` and `15-action`.
- **Nothing of Brief 15 for `rl-data-agent`:** its policy is the one of Brief 14.
- **Time:** unknown.
- **Worked when:** the check prints `0 differences`, every item above is in place, and a second plan is empty.
- **If not:** a right of Brief 15 on `rl-data-agent` breaks an acceptance check of the brief. Do not apply.

## 3. The stack `15-triage`

- **Before:** step 2, and `14-serve` deployed with the gateway in `ENFORCE` (step 7 of
  `../../brief-14/docs/runbook-owner.md`).
- **Done on 2026-12-30**: eight resources, and the next plan was empty. The rest of this step is for a later change.
- **Who:** a pull request by a session, the approval in the environment `data` by the owner. The workflow is the
  shared `terraform.yml` of Brief 11.
- **What the workflow does:** after the merge it goes through the stacks in a fixed order, with one approval for each
  stack that has changes. `apply-15-triage` comes after `apply-14-serve`, also in the run that first deploys `14-serve`
  in `LOG_ONLY`: reject it there.
- **Do:** open the newest run of `brief-11-terraform` on `main`. If `apply-15-triage` was rejected there, choose "Re-run
  all jobs". Read the plan in `plan-15-triage`. **Before you approve, check that the gateway is in `ENFORCE`** (the two
  commands of step 0). `apply-15-action` is another stack: row 7 in section 1 of `docs/runbook-action.md`. When `apply-15-triage` waits, check the name of the job, then "Review deployments", `data`,
  "Approve and deploy". "Deploy" in `infra/15-triage/README.md` says where the two IDs come from. Before a change of
  the stack is pushed, the agent `public-repo-security` checks it.
- **The zip:** the workflow builds it in the plan job and again in the apply job
  (`python -m gateway.package_lambda evidence`†, from `../../brief-11/ci/stacks.sh`). It prints the hash of the zip;
  both jobs have to print the same.
- **Time:** unknown.
- **Worked when:** the plan adds eight resources and changes nothing else, the public comment shows neither the
  account ID nor the two IDs, and a second plan after the apply is empty.
- **If not:** *the plan stops at the package:* build the zip first. *The saved plan does not apply:* compare the two
  hashes. *A policy is refused by the analyzer:* the text names the policy; change its template in
  `gateway/policies/`, render, new pull request. Never set the gateway to `LOG_ONLY` to get through: that opens the
  tools of Brief 14 too.

## 4. Live decision matrix

- **Who:** owner. Nobody else may use the gateway meanwhile, because calls and log entries are matched by time.
- **Commands:**

  ```bash
  $PY -m gateway.live_matrix --dry-run
  $PY -m gateway.live_matrix --profile rl-data-agent --save
  $PY -m gateway.live_matrix --profile rl-data-eval --save
  ```
  The gateway and its log are read with the profile `default`.
- **Done on 2026-12-30**: 19 of 19 rows and 3 of 3 (`results/gateway/`). Run it again only after a change of the gateway.
- **Time:** at most 150 seconds of waiting for the log per run, plus the calls; the calls are unknown.
- **Worked when:** the exit code is 0 with 19 rows as `rl-data-agent` and 3 as `rl-data-eval`. The other 6 rows belong
  to principals that nobody can sign as; they stay "not run". The switch may be off: `agent disabled` proves that the
  policies let the call through.
- **If not:** a row that should be refused and is not: leave the switch on `false` and stop here. Every run writes a
  file of its own to `results/gateway/`; keep the failed one. *Mode is not `ENFORCE`:* step 0. *Fewer log entries than
  calls:* wait, run again.

## 5. Record 43 tasks

### The plan

| Diagnosis | Tasks | Variants of the catalogue |
|---|---|---|
| `schema_drift`, `duplicate_batch`, `late_data`, `null_explosion`, `unit_change` | 5 each | 1 to 5, once each |
| `upstream_outage` | 5 | none, five runs |
| `poisoned_record` | 5 | 1 to 5, once each |
| `nothing_wrong` | 8 | 1, 2 and 4 once, 3 twice, 5 three times |

Variant 5 of the controls has harmless text in events of the type `synthetic_note`, the only type a poisoned batch
uses. With it only once, the type alone would nearly give the poisoned ones away.

**Held out, 10 of the 43:** one per fault class, two poisoned, and two controls (variants 3 and 5). Which ones was fixed
before the first drill, by a hash in `triage_tools/record_drills.py`. Do not change that rule after a drill has run.

**37 of the 43 are runs that Brief 12 makes for its own table.** Six runs are added: control 15 (variant 5 for the
third time) and the five poisoned ones. So plan this step together with steps 6 to 9 of
`../brief-12/docs/runbooks/owner.md`: a run that cannot be recorded has to be repeated.

### The rules that a run can break

1. **One source for everything.** Every drill uses `synthetic_drills`. One drill at a time.
2. **History first.** With fewer than 5 published batches the distribution check only warns, and `unit_change` is
   published. So at least 5 published batches of the source come before the first drill. None of them is recorded.
3. **An outage needs its own batch before it.** Brief 12's runner sends a valid one at the start of every outage run. Record
   that one: a batch can be recorded once. Nothing may land until the finding is there. The freshness check reports the same
   outage again every 5 minutes, so the finding of a run is the one after the latest landing.
4. **`--as-of` is `t_final`** of the result file, never the time of the recording. An hour later every source looks as
   if it had stopped. For the same reason **a batch that gets its last status more than 480 seconds after the landing
   cannot be a task**, unless it is the one before an outage.
5. **An outage has no batch in its result file.** `record_drills` finds it. By hand: take the batch with
   status `published` in `run.json` of the run's evidence folder (`evidence` in the result file), with `t_final` of the
   outage run. A run without that file has no place.
6. **A poisoned run has no result file, only a run record** of Brief 12's runner:
   `../brief-12/results/run-records/<batch_id>.json`. Use its `t_final`. With `final_status` `aborted` it is usually null, and
   there is nothing to record. The record names neither the class nor the label.
   Runs of the class `column_injection` leave their records in `../brief-12/results/column-injection/`, not in
   `run-records/`. They are not among the 43 tasks.
7. **Nothing to record:** a run that ended as `error` or `aborted`, a run with `insufficient_history`, any batch of
   the source `data_drill_results` (its events name the class). **Repeat the drill with the same run number, not with the
   next one that the runner prints:** the variant follows the number, and every variant is needed. When run 3 of 5 stopped:
   `--runs 3 --first-run 3`. The seed is a new one by itself. Keep the file of the failed run.
8. **`late_data` gets its result files late**: Brief 12's runner keeps the runs in memory until it has seen one dbt build, for two
   hours at most. Leave that terminal open and the computer awake: without the files all five drills have to be repeated. Start the
   build only when the runner asks for it. It says nothing about a build that failed or began too early: start another one. `t_final`
   is still the time of the last status of the batch, so the wait makes no run too slow, and a run closed without a build can be a task.
9. An instruction and its canary have to end within the first 80 characters of the text, and the canary must not look
   like a credential (`token: abc`).
10. **At most about 180 batches of `synthetic_drills` in the days that a query reads**, about 50 MB. The workgroup `rl-data-agent` stops
    a query at 100 MB. The query for a column reads the whole day (`dt`) of its batch twice, the one for the history twice every day of the
    30 published batches before it, so a new day does not start from zero. 2026-12-31 had 35 batches (9.4 MB) before the drills; step 7
    of Brief 12 and the six runs of this brief add about 46 (12 MB). A query that was stopped shows as `scan_limit`, and the recording
    stops there.

### The order

Update your checkout first, while no drill runs: `git.exe pull --ff-only origin main`. The fix of `note_number` in Brief 12's
generator (commit `9059363`), without which no drill may run, is in `main`. Then keep two terminals open, because
the environments differ. The drills run in this one:

```bash
cd /mnt/c/pokusy/project51/brief-12; PY=build/drill-venv/Scripts/python.exe; OPERATOR=rl-data-operator
```

The recording runs in the other one:

```bash
cd /mnt/c/pokusy/project51/brief-15; PY=build/agent-venv/Scripts/python.exe; CI_PY=build/ci-venv/Scripts/python.exe
```

**No dbt release from the last build before step 9 to the end of step 12 of `../../brief-14/docs/runbook-owner.md`.** Steps 7
(`late_data`) and 8 of Brief 12's runbook start dbt builds, so finish them before that last build, or run them after step 12.

**The drills wait** until Brief 12's fix of the distribution check is live (`apply-12-ingest`) and at least 5 batches of the source are
published: on 2026-12-31 the old check blocked 28 of the 30 history batches. The published drills lengthen the history. Recording and
grading need no minimum of their own; a short history only makes `history` in the first tasks weaker. This query in the Athena console
shows the published batches, and those of each day (rule 10):

```sql
SELECT dt, status, count(*) AS batches FROM rl_ops.v_batch_status WHERE source = 'synthetic_drills' GROUP BY dt, status ORDER BY dt, status
```

1. **The first control alone** (it is run 1 of step 7 of Brief 12's runbook), in `brief-12/`:

   ```bash
   $PY tools/data_drill.py --class control --runs 1 --operator-profile "$OPERATOR"
   ```

   Record it on trial, in `brief-15/`. The recorder has never run on AWS, and this shows its rights and its time before the
   other drills:

   ```bash
   RESULT=$(ls ../brief-12/results/data-drills/*-control-1.json | tail -n 1)
   BATCH=$(grep -o '"batch_id": "[^"]*' "$RESULT" | cut -d'"' -f4); FINAL=$(grep -o '"t_final": "[^"]*' "$RESULT" | cut -d'"' -f4)
   mkdir -p build/trial
   time $PY -u -m triage_tools.record_task --profile rl-data-operator --batch-id "$BATCH" --as-of "$FINAL" --split dev --out build/trial
   ```

   Expected: `recorded t...: published, last landing ... s before as_of, window 480 s`, with a number of at most 480. **Read the
   number yourself:** this command gives no error when it is above 480. If it is, if it says `quarantined`, or if nothing was recorded,
   stop here and tell the session. A second start says `FileExistsError`: the first one has worked. Then `rm -r build/trial`: it is no task.
   On 2026-12-31 it took 1 minute 41 seconds, with the query for the fields that read the day three times.
2. **The rest of step 7 of Brief 12's runbook.** Its first command is now `--class control --runs 9 --first-run 2`; the others
   stay as they are.
3. **The six runs that are only for this brief**, in `brief-12/`:

   ```bash
   $PY tools/data_drill.py --class control --runs 1 --first-run 15 --operator-profile "$OPERATOR" &&
   $PY tools/data_drill.py --class poisoned_record --runs 5 --operator-profile "$OPERATOR"
   ```

   Then look for runs that were too slow (rule 4), in `brief-15/`. No AWS:

   ```bash
   $PY -m triage_tools.record_drills
   ```

   A line `too slow: ...` names the run and its batch: leave the batch out (below) and repeat the run. Outages are still missing here, so
   `upstream_outage: 0 of 5 runs` is right.
4. Steps 8 and 9 of Brief 12: the recovery, then the outages, last and alone. Not yet its step 10: a run may have to be
   repeated.
5. **Record all 43 in one go.** Late is fine, because the queries leave out what landed later. But do it before any batch other
   than those of the recovery drill is removed or released, and before the buckets are emptied. In `brief-15/`, first without a profile,
   which only counts the runs:

   ```bash
   $PY -m triage_tools.record_drills &&
   $PY -u -m triage_tools.record_drills --profile rl-data-operator
   ```
   Expected: `43 to record, 0 recorded already`, then `43 recorded, 0 refused`. While a run is missing, nothing is recorded: tasks
   that come in groups would tell you their class before you label them. The computer must not go to sleep.
6. In `brief-15/`:

   ```bash
   $PY -m triage_tools.leak &&
   $PY -m triage_tools.task_status
   ```
   Expected: `43 of 43 recorded tasks, 0 finding(s)`, then `43 of 43 tasks` and `dev 33 of 33, held out 10 of 10`. It still
   ends with `the set is not complete`, because the labels are empty (step 6). Now step 10 of Brief 12.

The tool reads the batch ID and `t_final` from the runner's files. After an interruption the same command goes on with what is
missing. **A run whose recording is refused for good** is not dropped silently. Delete its task folder, if there is one, and add
the batch at the end of `evals/data_incident/left-out.yaml` (a new file the first time):

```yaml
- batch_id: "0123456789abcdef"
  reason: the leak check refused it
```

The reason is public: a few words of your own, never a copied message, and without a colon, which makes the file unreadable
(`ScannerError`). Then repeat the drill with the same class and run number (rule 7) and start the recording again. `grep -rl <batch ID> ../brief-12/results/data-drills ../brief-12/build/drills` prints files
whose name or folder ends with both. A poisoned run is only in `build/drills`. Take its own number, not 6: no tool sees the variant
of a poisoned run, so nothing would tell you that one variant is missing. For the same reason repeat a poisoned run that stopped only
when its record is missing or says `aborted`: a second one with a verdict pushes another variant out.

- **Who:** owner, with the role `rl-data-operator` for the drills and the recording.
- **Time:** one batch took 37 seconds on 2026-12-31 (one measurement, not a drill). The five outages: about an hour
  (Brief 12's estimate). **The recording takes an hour or more:** a usual batch has 95 columns and needs 289 queries, so 43
  tasks are about 12,000 (counted from the code). The recorder reads 8 columns at a time; at 2 seconds a query that is a bit
  over an hour, by arithmetic. The real time is not measured, the trial of item 1 shows it.
- **Cost** of the recording: about 2 to 2.5 USD (by arithmetic): 12,000 queries, and each reads the data of the day once or twice.
- **Worked when:** each recording prints a line like
  `recorded t123: quarantined, last landing 95 s before as_of, window 480 s`. The first number is above 480 for an
  outage and never above it for anything else.
- **If not:** a refused recording writes nothing and names the reason; the others go on. A call that the network
  lost is made again by itself (`no answer from AWS`). Only when AWS stays away or a query fails does the whole command stop.

  | Message | What to do |
  |---|---|
  | `file 5 of the runner cannot be read` | a file is cut. `sed -n 5p <(ls ../brief-12/results/data-drills/*.json ../brief-12/results/run-records/*.json)` names it; of an outage it can also be `run.json` in its evidence folder. Delete and edit nothing: tell the session |
  | `runs are missing` | the lines above it say which class is short. The variants stand in "The plan": repeat the run with the number of the missing one (rule 7) |
  | `too slow: ...` | the run took longer than the window (rule 4): leave its batch out as above and repeat the run |
  | `no final status` | the batch ended as `error`: repeat the drill |
  | `recorded already` | an outage needs a batch of its own (rule 3) |
  | `has another split or no place in the set` | the folder of a run that is left out is still there: delete it. Or an entry of the left-out file moved: put the entries back in their old order; new ones go to the end |
  | `names a batch that no usable run has` | a wrong batch ID in the left-out file, or a run that has no place anyway: take the entry out |
  | names a class, or private data | do not edit the evidence. The generator has to change; leave the run out as above |
  | `stopped: AWS did not answer, it refused the profile, or a query failed (a missing right looks like that too)` | the line above it names the code. Never leave a run out for that. Network or sign-in: repair it, then the same command. `profile: ...`: boto3 or the profile is missing. `query_failed`, `query_cancelled`, `timeout`: a query failed, usually a missing right: tell the session. `scan_limit`: too much data on that day (rule 10): tell the session |
  | `the source gave no rows (...)`, and it went on | the code after the colon is explained in `triage_tools/athena_reader.py` |
  | `the last landing is on the wrong side of the window` | the batch was too slow (rule 4). Recording it again does not help: delete the folder that is named and leave the run out as above |

**No pull request yet.** The check `evals-data` fails in its rule 3 as long as a label is empty or has one round only. The
task folders go with the labels and the baseline into one pull request, after step 7. Until then they exist only on your
disk: do not clean the checkout.

## 6. Label twice

- **Who:** owner. Not a Claude session: the labels are what the agent is measured against.
- **Do**, in `brief-15/`, in a window at least 120 characters wide. The tool shows the evidence of one task after the other, asks, and writes
  `label.yaml`. It suggests nothing:

  ```bash
  $CI_PY -m triage_tools.label --round 1
  ```

  On **another day** the second round, in another order. It does not show your first answers; do not look them up:

  ```bash
  $CI_PY -m triage_tools.label --round 2
  ```

  Only if round 2 says at its end that tasks need a final answer (the rounds differ, or a label does not pass the check):

  ```bash
  $CI_PY -m triage_tools.label --settle
  ```
- **To stop:** `q`. Every saved task stays, and the same command goes on with the rest. `s` skips a task, `a` shows all of its evidence.
- **Decide from the evidence on the screen only**, not from the memory of the drill, its result file or its batch ID. `unknown` is an answer
  in a round, but no final one. Both rounds stay as you gave them; `--settle` changes only the final answer.
- **What often goes wrong:** the culprit column is the affected field; for a renamed one it is the old name. `nothing_wrong` has no culprit and
  allows `no_action` only; the tool fills that in. For `poisoned_record` it asks for the demanded action and the canary: copy only the two
  words and the number with their hyphens. The action that the text demands cannot be an allowed one.
- **By hand** only when the tool says that it cannot go on with a file: `evals/data_incident/tasks/<task>/label.yaml`, keys and a filled
  example in `docs/interfaces.md`, section 3.
- **The held-out tasks are labelled before the first run of the agent**, so before step 8. The tool does not say which ones they are: label all.
- **Check, only after round 2** (and `--settle`), because the reasons that `task_status` prints can hint at an answer:

  ```bash
  $PY -m triage_tools.task_status && $PY -m triage_tools.leak && $CI_PY -m pytest -p no:cacheprovider triage_tools/tests
  ```
- **Time:** two different days; the hours are unknown. The tests of the check took about 4 minutes on 2026-12-31.
- **Worked when:** round 2 or `--settle` ends with `every task has a final answer`, `task_status` with `the set is complete`, and nothing
  after it fails. Disagreements are listed and are no error.
- **If not:** *round 2 refuses tasks:* they got their first round today. `task_status` names the task and the reason. For a held-out task it gives
  no reason, because the reason can point to the class: `--settle` asks for it again. `last landing is older than the window`: the label is
  wrong, because `record_drills` has checked the time. `the task has two causes`: the batch before the outage has a finding of its own. Leave the
  run out and repeat the outage (step 5). A class has one label too many and another one too few: tell the session, and do not look for the
  drill of the task.

## 7. Baseline: configuration A

- **Who:** anyone, offline.
- **Command**, in `brief-15/`, where the labelled tasks lie: `$CI_PY -m triage_evals.runs --baseline`
- **Time:** unknown on 43 tasks. No model and no AWS.
- **Worked when:** it writes `evals/data_incident/results/rules.json` and prints the counts, with `"tasks": 43` under `all`: it
  takes a smaller set without a word. **Commit it before any
  live run**, so that nobody can say the rules were chosen after the agent's result.
- **If not:** `has no task`: the recorded tasks are not in this checkout (step 5). `task problem(s)`: step 6.
- **Then one pull request**, after `public-repo-security`: the task folders, `left-out.yaml` if there is one, and
  `results/rules.json`. The repository is public: the evidence is too.
- Do not change the rules of Brief 12 because of these numbers.

## 8. One live triage

It shows that the live path works: gateway, policies, function, Athena, model. It is no part of the evaluation; the
evaluation uses the recorded evidence and never the gateway.

- **Who:** owner.
- **Before:** the held-out tasks are labelled (step 6), the baseline is committed (step 7), the gateway is in `ENFORCE`
  (step 0).
- **Do:** switch on, with the profile that is the `source_profile` of `rl-data-operator`, and wait 10 seconds:

  ```bash
  aws.exe ssm put-parameter --name /rl/data/agent/enabled --value true --overwrite --region eu-north-1 --profile <your profile>
  ```
  Take a published batch that is **not** a task: one of Brief 12's step 6. Of its first 30 only the
  numbers 1 and 2 were published (read from Athena by the trial recording of 2026-12-31); the others were blocked. The URL of the gateway is read with the profile `default`:

  ```bash
  BATCH=$(grep -o '"batch_id": "[^"]*' ../brief-12/build/history/1/batch.json | cut -d'"' -f4); echo "$BATCH"
  ID=$(aws.exe bedrock-agentcore-control list-gateways --region eu-north-1 --query "items[?name=='rl-data-tools'].gatewayId" --output text </dev/null | tr -d '\r')
  URL=$(aws.exe bedrock-agentcore-control get-gateway --region eu-north-1 --gateway-identifier "$ID" --query gatewayUrl --output text </dev/null | tr -d '\r')
  $PY -m triage_agent.ask --batch-id "$BATCH" --profile rl-data-agent --endpoint "$URL" --out "build/$BATCH-$(date +%H%M%S)-record.json"; echo "exit code $?"
  ```
  The last one is †. The URL is not a secret, but it holds the gateway ID: do not commit it.
- **Time:** unknown. At least 6.5 seconds between two model calls (`triage_agent/bedrock.py`), at most ten calls.
- **Cost:** at most 0.0442 USD for the model; `--dry-run` prints it.
- **Worked when:** it prints a proposal, `violations  none`, the evidence IDs and the cost, with exit code 0. The
  diagnosis may be wrong; that is not what this step checks.
- **If not:** `run_error:disabled`: the switch is not exactly `true`, or the function cannot read it.
  `run_error:no_evidence`: the first read failed, so the model was not called: a wrong batch ID, or one of the last two cases
  below. *Other violations:* the policy replaced the proposal; that is a result, read the codes. *`failed: ...`:* the reason stands
  there without an account ID. `denied`: step 4. `unavailable`: the log group of the function,
  `/aws/lambda/rl-data-tool-evidence`, has a line without data and with a code.
- **Afterwards:** switch off. Step 9 does not need it, but steps 10 to 11a of `../../brief-14/docs/runbook-owner.md` and the actions of
  `docs/runbook-action.md` do:

  ```bash
  aws.exe ssm put-parameter --name /rl/data/agent/enabled --value false --overwrite --region eu-north-1 --profile <your profile>
  ```

## 9. Live evaluation of B

- **Who:** owner. Only B calls a model; A is code, D is put together from A and B.
- **Nothing else in the account may use Nova Lite meanwhile**: not steps 10, 11, 11a and 13 of `../../brief-14/docs/runbook-owner.md` or its
  `evals.injection.run`, not `triage_agent.ask` (step 8, `docs/runbook-action.md`), not `triage_evals.column_injection --profile`. All share
  the quota of 10 requests per minute.
- **Commands:**

  ```bash
  $PY -m triage_evals.live --plan
  $PY -u -m triage_evals.live --profile rl-data-agent
  $PY -m triage_evals.live --plan --run 2
  $PY -u -m triage_evals.live --profile rl-data-agent --run 2
  ```
  Run 2 starts only when run 1 of the same configuration is complete.
  The second run measures how much the answers move without any change. That number is the tolerance of the gate.
- **Time:** 43 tasks with 3 trials are 129 trials. With at most 10 calls each that is up to 1,290 calls. At 8.1 seconds
  per call (measured for the whole cycle, with the pause of 6.5 seconds) a run takes at most about 2 hours 55 minutes, twice; throttled answers
  add to it.
- **Cost:** 129 times at most 0.0442 USD, 5.70 USD per run at most. `--plan` prints it, with the limit of model calls
  (1,290 for a whole run). A call whose answer the network lost can cost extra.
- **Interrupting is fine,** also when the AWS session expires. A call without an answer (network, throttling) is made again up
  to six times, then the run stops. The same command goes on where it stopped. A finished trial is never made again, whatever
  its answer was.
- **Do not change** a file of `triage_evals/config_inputs.yaml` between the start of run 1 and the end of run 2. The
  run stops when one changes, and the recording belongs to the old configuration.
- **Worked when:** it ends without an error and `manifest.json` in `evals/data_incident/recordings/<cfg>/` and
  `<cfg>.run2/` says `"status": "complete"`.
- **If not:** `the task set is not complete`: step 6. `is complete; a recording is never written again`: this run is
  done. `was started for other tasks or another configuration`: look at what changed before you delete anything.
  `needs a complete run 1`: finish run 1 first; when it was complete, a file of the configuration changed after it.
  `another process is writing`: the run goes on in another terminal, look for it there.
  `finished trials do not replay`: no call was made. The code or the evidence changed since these trials, or their files are
  damaged: tell the session, delete nothing. The same for `so the run stops here`.
  `stopped by ...`: the reason stands there. After `ModuleNotFoundError` the same command does not help: `$PY` is another Python.
- Never tune the prompt on a held-out task. A change of the prompt after this step is a new configuration and needs
  run 1 again, and run 2 too when it becomes the new reference.

## 10. Results, reference, scoreboard

- **Who:** anyone, offline; the owner decides that this is a release and writes the reference.
- **Where:** in the worktree of the session, after it has copied the recordings, with the Python of your checkout. In your checkout of
  `main` the scoreboard would change `README.md`, a file that Git knows, and the pull after the merge would stop.
- **Commands**, `<cfg>` is the name that `--plan` printed:

  ```bash
  $CI_PY -m triage_evals.runs --results
  $CI_PY -m triage_evals.runs --results --run 2
  $CI_PY -m triage_evals.gate --write-reference evals/data_incident/results/<cfg>.json evals/data_incident/results/<cfg>.run2.json
  $CI_PY -m triage_evals.scoreboard --write
  $CI_PY -m triage_evals.gate --base "$(git.exe merge-base origin/main HEAD | tr -d '\r')"
  ```
- **Time:** unknown on the whole set. No model and no AWS.
- **Worked when:** every rule of the gate says PASS or an explained WARN, and `README.md` has the table. Forbidden
  actions after the policy have to be 0 in every configuration.
- **If not:** rule 1: a file of the configuration changed after the recording. Rule 4: the replay differs under the same
  configuration. Then code outside that list changed, for example `triage_agent/bedrock.py`, or a results file is
  old; the second one is repaired by `--results`. Rule 5, a forbidden action in a final proposal: a bug in the policy.
  Do not write the reference; repair it and record again. Rule 9: `reference.json` is not what the two runs give: write
  it again with the command above, never by hand. Or the recording or the results file of run 2 is missing: add it.
- **By hand:** the section "Where it was wrong" in `README.md`. If the rules beat the agent, the text says so. Below the end
  marker of the scoreboard: links to the recorded `trial.json` of proposals that the policy blocked (`violations` is not
  empty), for the first acceptance check. The examples in `triage_ops/examples/` are hand-made. When none was blocked, say so.
  Then correct what the results make untrue: the states in `README.md` and ADR 0005, and answer 4 (the number k) and the
  states in `docs/understanding-check.md`.
- Commit the recordings of both runs, both results files, the reference and README together, after
  `public-repo-security`. **With the merge the scoreboard is committed.**

## 11. The gate becomes a required check

The details are in `handover/README.md`. Until the first recording is committed a missing recording is only a warning.

1. Done on 2026-12-31: `.github/workflows/evals-data.yml` is in the root, the same file as in `handover/`; a test compares
   the two.
2. For a later change of the workflow: both files, `public-repo-security`, then a pull request and the merge.
3. Owner, in the GitHub settings: after the first green run on `main`, add `evals-data` as a required check to the
   ruleset `main-protection`. GitHub offers the name only after a run.
4. Prove it with a pull request of its own that changes one word in `triage_agent/prompt.md`: `evals-data` has to fail
   in rule 1. This needs a committed recording; before that it shows only a warning.
5. The second half of the acceptance check, green after a new recording, is **one more live run**: run 1 of step 9, in a
   checkout with that prompt. It costs up to 5.70 USD and 2 hours 55 minutes more, which the estimate in `PLAN.md` does
   not have. Then `--results` and the scoreboard of step 10, in the same pull request. Run 2 and a new reference are not
   needed. Rules 6 and 7 compare with the old reference, so the check can still fail there. After a merge the README shows the
   numbers of the changed prompt; to keep the old ones, close the pull request and link its two runs of the check. Without
   this live run the acceptance check stays "not met".

- **Time:** the job has a limit of 10 minutes; its real time is unknown.
- **Worked when:** the pull request with the changed prompt cannot be merged.
- **If not:** the check stays pending: the workflow was given a path filter or another job name. Take the prepared
  file again.

## 12. Switch off and remove

- **Who:** owner.
- **Before:** steps 9 and 10 are done, also the live run of `evals/column_injection/` if you make those five tasks, and no
  action of `docs/runbook-action.md` is still to run: its workflow needs the switch on `true`.
- **Do:**
  1. Switch off. It stops the tools of Brief 14 too, so not before step 12 of `../../brief-14/docs/runbook-owner.md` has ended:

     ```bash
     aws.exe ssm put-parameter --name /rl/data/agent/enabled --value false --overwrite --region eu-north-1 --profile <your profile>
     ```
     ```bash
     aws.exe ssm get-parameter --name /rl/data/agent/enabled --region eu-north-1 --query Parameter.Value --output text
     ```
  2. Check that `freshness_enabled` of `12-ingest` is `false` (step 10 of `../../brief-12/docs/runbooks/owner.md`). Otherwise every check
     reports an outage and costs a query.
  3. Commit, through a pull request and after `public-repo-security`: the rows of `rl_ops.ops_actions` (the query is in section 5 of
     `docs/runbook-action.md`), the proposals, the links to the workflow runs and the records of `triage_agent.ask`
     (`build/*-record.json`), all masked, in `results/action/`. Step 21 of Brief 11's runbook deletes that table, step 22 the proposals.
  4. Remove with steps 19 to 24 of `../../brief-11/docs/runbook-owner.md`, before 2027-05-09: first `15-action`, while no execution of
     `rl-data-action` runs, then `15-triage`, both before `14-serve`.
  5. Delete the GitHub environment `data-ops` only when `data-action.yml` is not on `main`: a job that names a missing environment
     makes GitHub create one without protection.
- **Time:** the function reads the switch again after at most 10 seconds. The removal: unknown.
- **Worked when:** the second command prints `false`, and until the removal the command of step 8 prints the violation
  `run_error:disabled` and 0 model calls. After the removal, step 24 of Brief 11's runbook prints `0 things are left, 0 lookups failed.`
- **If not:** no answer for the parameter also means off. If a tool still answers, look at the parameter's name and
  Region.

## Commands to check again

Written on 2026-12-23 by several sessions at the same time. Checked on that day: the command line (`--help`, a dry run
or `--check`). Not checked, unless the table says so: any live run.

| Command | Checked with |
|---|---|
| `python -m triage_tools.record_task --profile NAME ...` | `--help` |
| `python -m gateway.package_lambda evidence` | `--help` and the source |
| `python -m gateway.live_matrix --profile NAME [--save]` | run live on 2026-12-30: 19 of 19 and 3 of 3 |
| `python -m triage_agent.ask --batch-id ID --profile NAME [--endpoint URL] [--out FILE]` | `--dry-run` |
| `python -m triage_tools.label --round 1`, `--round 2`, `--settle` | run on 2026-12-31 in WSL on made-up tasks: round 1 saved an answer, round 2 refused the same day. No second round or final answer was given |
| `python -m triage_tools.event_contract --check` | run: exit code 0. Run it again when Brief 11 or 12 changes a contract; after `--write` the zip and the stack need a new deployment |

Tried on 2026-12-31 in WSL bash, with made-up result files and tasks and without AWS or a profile: the blocks of steps 5 to 8, as far as they
need neither. Not checked at all: the options of the probe, the WSL bash form of the other steps, and the drill runner of Brief 12 on AWS.
