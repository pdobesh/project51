# Runbook for the owner: from the second probe to the clean-up

**State on 2026-12-31.** Steps 1 to 12 and 14 to 18 are done, step 11 except the count after the second load. Steps 15 to 17 were run a second time on 2026-12-30, for Brief 14. Step 13 is not run: on 2026-12-29 the owner decided not to wait for Brief 10. Every later step is **not done**. Tool options and file names are
checked by `tests/test_runbook.py`. The commands of the steps that are not done have not been run.

| Step | What | Marks | Can it start? |
|---|---|---|---|
| 0 | Prepare the terminal | | yes |
| 1 | Probe again | costs | **done on 2026-12-24** |
| 2 | Accept the ADRs, confirm the source commits | | ADRs **done on 2026-12-24**, commits **on 2026-12-26** |
| 3 | Block public S3 access for the whole account | reversible | **done on 2026-12-26** |
| 4 | GitHub: environments and the secret | reversible | **done on 2026-12-26** |
| 5 | First push, worktrees, ruleset | **not reversible** | **done on 2026-12-26** |
| 6 | Bootstrap: the roles | reversible | **done on 2026-12-26** |
| 7 | First deployment of `11-lake` | reversible, costs | after 3 and 6 |
| 8 | First load of raw files | costs | after 7 |
| 9 | Workflows with AWS access | reversible | after 8 |
| 10 | First dbt build | costs | after 9 |
| 11 | Second load, second build, measurement at 1x | costs | after 10 |
| 12 | Save the marts | costs | after 11 |
| 13 | Compare with the scoreboard of Brief 10 | | **not run**, the owner does not wait for Brief 10 |
| 14 | Parity and the pull request build | costs | after 10 |
| 15 | Load the synthetic volume | costs | after the check of O1 |
| 16 | Measurement at 100x and the cancelled query | costs | after 15; needs O1 |
| 17 | Remove the synthetic volume | **deletes data** | after 16; needs O1 |
| 18 | Table care, on and off again | switch reversible, **deletes old snapshots**, costs | after 10 |
| 19 | Clean-up: stop the pipelines | reversible | last session |
| 20 | Clean-up: the stacks of Briefs 12 to 15 | **deletes data** | after 19 |
| 21 | Clean-up: drop the tables | **deletes data** | after 20 |
| 22 | Clean-up: empty the buckets | **deletes data** | after 21 |
| 23 | Clean-up: destroy `11-lake` and the bootstrap | **deletes data** | after 22 |
| 24 | Final check | | after 23 |

Steps 11 to 18, except step 13, have to end before Brief 12 switches its EventBridge rule on (`PLAN.md`, 10.2, row 9). The Free plan ends on
2027-05-09: do everything live before it, the clean-up included.

## The order with Briefs 12 and 14

The large table of Brief 14, `srv_tool_calls`, needs the volume of step 15. Step 4 of Brief 12 ends the time in which the volume can be
loaded, and its dbt build makes the table small again. So the three runbooks go in this order (this one, `../brief-12/docs/runbooks/owner.md`
and `../brief-14/docs/runbook-owner.md`):

1. Steps 1 to 14 here, with the real events loaded. Steps 1 to 3 of Brief 12: `12-ingest` deployed, the tables of `rl_ops` made, the rule off.
   Then steps 1 to 7 of Brief 14. They need no batches of Brief 12 (Brief 14, from its code and offline tests, not run on Athena).
2. Steps 15 and 16 here, step 8 of Brief 14, step 17 here, all in one go. Then step 18.
3. Brief 12 from its step 4 on: the pipeline, the batches, the drills. Step 13 here waits for the live evaluation of Brief 10 and may come
   after it: the new file then goes through the pipeline ("Later: a new file of a real source" in the runbook of Brief 12).
4. A new run of `brief-11-dbt-deploy` with the action `build`. Steps 9 to 12 of Brief 14 use this release, and no other release is made
   before they end.

## The index versions of Brief 13

`mart_kb_releases` stays empty until the manifests of the index versions are loaded. No step below needs it. When a version is
committed in `../brief-13/kb/release/`:

1. **Before the first load:** a pull request moves the default of `events_first_day` in `infra/11-lake/variables.tf` to `2024-10-01`,
   the same value in `infra/11-lake/terraform.tfvars.example` (step 18 copies it) and its test, and `11-lake` is applied: the events carry the commit time of their document. The upload refuses an earlier day.
2. Load before step 4 of Brief 12. After it, its pipeline takes every new file of `incoming/`, does not know `kb_index` and would
   put events older than 30 days into quarantine.
3. `$PY -m tools.split_manifest ../brief-13/kb/release/v1/manifest.ndjson --out build/kb`, then `tools.load_raw` with
   `--folder build/kb`, as in step 8. Then dbt builds it as in step 10. Not tried on Athena: one build may write more than 100
   day partitions; then build `stg_events` in windows as in step 15.
4. Every later count of events in this runbook (540, 1000667) is then higher by the events of the loaded manifests.

## How to read it

- Commands are for the Terminal panel: WSL bash, from `brief-11/`. One block is one command. Paste it as it is, one block at a time,
  and wait for the prompt before the next: a Windows program (`aws.exe`, `gh.exe`) can swallow lines pasted after it. That is why
  those commands end their input with `</dev/null`.
- `PROFILE`, `PY`, `ACCOUNT_ID` and similar are plain shell variables. They are gone in a new terminal: do step 0 again. Never
  `export` a profile.
- "Session" is the Claude Code session of Brief 11. It writes files, reads with `claude-ro` and commits. It runs none of the
  commands below that change AWS or GitHub.
- The terminal shows bucket names with the account ID. Do not save or paste that output into the repository.
- A tool that asks accepts only the exact answer it names. Anything else changes nothing.
- When a result is not the one described: stop, and give the session the masked message.
- After every merged pull request, and before steps 15, 17, 18 and 20, bring your `main` up to date:

```bash
git.exe pull --ff-only origin main
```

- After step 5 nothing can be committed on your local `main` and pushed. A result or evidence file that a tool writes here goes to
  `main` through a pull request from the session's worktree: the session copies it there. Once it is merged, move your copy to `build/`,
  pull, and delete it only after a comparison with the pulled file.

## Open points

| # | What | Blocks |
|---|---|---|
| O1 | **dbt runs in Linux and gets credentials from the Windows profile through `credential_process`** (set up once in step 15). Not tried yet; the check there shows whether it works. No key is copied. | steps 15 and 17 and parity by hand, until the check passes |
| O2 | `dbt-deploy.yml` can only do a normal build. It has no input for a window of days or for a full refresh. Adding them is the other way around O1; it needs a change of the workflow. | the same |
| O4 | `15-triage` reads the IDs of the gateway and the policy engine from two SSM parameters. `14-serve` writes them, so the plan of `15-triage` in `terraform.yml` fails until `14-serve` is deployed (`ci/stacks.sh`). | Brief 15, not Brief 11 |
| O5 | Brief 12 has no clean-up instructions of its own. Step 20 is put together from `ci/stacks.sh` and `tools/teardown.py`; for Brief 15 also from step 12 of `../../brief-15/docs/runbook.md`. | step 20 |
| O6 | **Your decision:** a default window of days in the dbt code. Without one, a normal build reads all raw files: with the volume loaded about 989 MB by calculation, against the limit of 1 GB, and a pull request build of `stg_events` passes its 100 MB (`docs/what-changes-at-100x.md`). Until you decide, the rule in step 15 holds. | nothing, if step 17 follows step 16 with only the build of `srv_tool_calls` between them |

## Step 0: Prepare the terminal

- **Why:** the later commands use these variables.
- **Before:** you are signed in with the admin profile. `PLAN.md` calls it `tf-admin`; change the second line if yours has
  another name.
- **Do:**

```bash
cd /mnt/c/pokusy/project51/brief-11
```

```bash
PROFILE=tf-admin
```

```bash
PY=./.venv/Scripts/python.exe
```

```bash
ACCOUNT_ID=$(aws.exe sts get-caller-identity --query Account --output text --profile "$PROFILE" </dev/null | tr -d '\r')
```

```bash
echo "${#ACCOUNT_ID} digits"
```

- **Good result:** `12 digits`.
- **If it fails:** `0 digits` means that the sign-in has expired or the profile has another name.
- **Cost:** none.
- **Undo:** close the terminal.

## Step 1: Probe again

Marks: costs money; creates temporary things and deletes only those.

**Done on 2026-12-24:** everything as expected, nothing left behind, `glue.tf` stays as it is. Run it again only at the start of another
brief, because AWS changes the account policy without notice.

- **Why:** the two runs of 2026-12-23 stopped before the tests of Iceberg, because a check read the wrong field. The result of these
  tests also decides how `rl_raw.events` reads `payload` and broken lines
  (`infra/11-lake/glue.tf`).
- **Before:** the fix in `tools/probe_calls.py` is there (it is, in the working tree). Nothing named `rl-data-probe` or `rl_probe`
  exists that you want to keep.
- **Do:** answer `yes` when the tool has listed what it creates and what costs money.

```bash
$PY -m tools.probe_data --profile "$PROFILE"
```

- **Good result:** exit code 0 (`echo $?` right after it), nothing left behind, and a new file `docs/evidence/probe-*.json` with the
  tests C0 to C15 in it. The session reads it and commits it after the security check.
- **If it fails:** code 1: a call or test failed, or the file was not saved because it held private data. Stop: a failure of Glue, Athena
  or Iceberg stops the brief (`PLAN.md`, A0). Code 2: refused, for example the read-only identity. Code 3: something is still in the
  account; remove it with the next command. If C5, C6 or C15 is not as expected, the session changes `infra/11-lake/glue.tf` before step 7.

```bash
$PY -m tools.probe_data --profile "$PROFILE" --clean-up
```

- **Cost:** under 0.01 USD by calculation, plus two very small model calls (`../../reference-data-stack.md`, 5.4 and 5.5).
- **Undo:** the tool removes what it made. `--clean-up` removes the rest of an interrupted run.

## Step 2: Accept the ADRs, confirm the source commits

- **Why:** no job may ask for an ID token until ADR 0002 is accepted; `tools/check_workflows.py` checks that. The commits decide which
  data is loaded and are part of every `batch_id`.
- **Before:** read `docs/adr/0001-table-format-and-engine.md` and `docs/adr/0002-aws-access-from-ci.md`, above all "Remaining risk" in
  0002. Read the commits in `collectors/sources.yaml`.
**Done:** the owner confirmed the five commits on 2026-12-26.

- **Do:** both ADRs are accepted since 2026-12-24. Before a change of a commit, tell the session "the commits in sources.yaml are confirmed", or name
  the ones to change. The session edits and commits the files. To see that the commits are public on GitHub:

```bash
for PIN in project43:e38527147aa252bf2e23ff77c53b0c9bd0ff3d39 project44:7166c7a3e31e195a8784e40b87aba27f34d0308f project45:52795ded204d1c1bb8aeec3abb54106c61156360 project46:0e995df78d8e4ab6181e258ac7de442c4bd9fd51 project50:37c8ed54bdf00daa29014959b408d231b9b365f8; do echo "$PIN: $(git.exe -C "../../${PIN%%:*}" branch -r --contains "${PIN##*:}" | tr -d '\r\n')"; done
```

- **Good result:** every line names a branch of `origin`. Both ADRs say `accepted` with the date.
- **If it fails:** no branch after the colon: that commit is not pushed. Push it in its own repository, or choose another commit.
- **Cost:** none.
- **Undo:** before step 8, change the commit. After the load, a changed commit gives new batches; the loaded ones stay.

## Step 3: Block public S3 access for the whole account

Marks: reversible. It affects **every** bucket of the account, not only this project.

**Done on 2026-12-26:** all four settings are `true`, verified by reading.

- **Why:** the apply role of the pipeline can change a bucket policy, and IAM cannot look into it. This block is the guard
  (`docs/adr/0002-aws-access-from-ci.md`, risk 3). It was not set on 2026-12-23.
- **Before:** no other project needs a public bucket. The first command shows public policies, the second public ACLs.

```bash
for BUCKET in $(aws.exe s3api list-buckets --query "Buckets[].Name" --output text --profile "$PROFILE" </dev/null | tr -d '\r'); do echo "$BUCKET policy: $(aws.exe s3api get-bucket-policy-status --bucket "$BUCKET" --query PolicyStatus.IsPublic --output text --profile "$PROFILE" 2>&1 </dev/null | tr -d '\r\n')"; done
```

```bash
for BUCKET in $(aws.exe s3api list-buckets --query "Buckets[].Name" --output text --profile "$PROFILE" </dev/null | tr -d '\r'); do echo "$BUCKET ACL: $(aws.exe s3api get-bucket-acl --bucket "$BUCKET" --query "Grants[].Grantee.URI" --output text --profile "$PROFILE" 2>&1 </dev/null | tr -d '\r\n')"; done
```

  Fine: `False` or `NoSuchBucketPolicy` in the first list, nothing after `ACL:` in the second. `True`, or an address that ends in
  `AllUsers` or `AuthenticatedUsers`, is a public bucket: **stop** and find out who uses it. Any other error means that the bucket was
  not checked.
- **Do:**

```bash
aws.exe s3control put-public-access-block --account-id "$ACCOUNT_ID" --public-access-block-configuration BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true --region eu-north-1 --profile "$PROFILE" </dev/null
```

```bash
aws.exe s3control get-public-access-block --account-id "$ACCOUNT_ID" --region eu-north-1 --profile "$PROFILE" </dev/null
```

- **Good result:** the second command shows four times `true`.
- **If it fails:** `AccessDenied`: the profile or an SCP does not allow it. Do not go on to step 7.
- **Cost:** none.
- **Undo:** this opens the guard again, so only when another project really needs a public bucket, and never while the pipeline exists:
  S3 console, "Block Public Access settings for this account", Edit.

## Step 4: GitHub: environments and the secret

Marks: reversible.

**Done on 2026-12-26:** `data` and `data-ops` have the owner as reviewer, the branch `main` only and no bypass; the only secret is
`ACCOUNT_ID`. Verified by reading.

- **Why:** `data` is the approval before every apply and every production build. `data-ops` is the same for the approved action of
  Brief 15. If a workflow names a missing environment, GitHub creates it **without** protection. So both exist before the bootstrap
  gives roles to them and before any workflow that names them, or the secret, is on `main`.
- **Before:** step 0. On 2026-12-23 the environment `data` still let administrators bypass its rules.
- **Do:** on GitHub, `pdobesh/project51`, Settings, Environments. For `data`, then the same for `data-ops` ("New environment" if it is
  not there):
  1. "Required reviewers": on, you are the only one.
  2. "Prevent self-review": **off**. You start the runs and are the only reviewer.
  3. "Allow administrators to bypass configured protection rules": **off**.
  4. "Deployment branches and tags": "Selected branches and tags", one rule: the branch `main`.
  5. Save the protection rules.

  Then the only secret of the repository. It is a repository secret, because the plan jobs have no environment:

```bash
gh.exe secret set ACCOUNT_ID --repo pdobesh/project51 --body "$ACCOUNT_ID" </dev/null
```

- **Good result:** both environments show one reviewer, one branch and no bypass. Settings, Secrets and variables, Actions lists
  `ACCOUNT_ID` and nothing else. Tell the session: a change of repository settings needs the security check.
- **If it fails:** an empty `ACCOUNT_ID` makes every AWS job stop with "ACCOUNT_ID is empty or not 12 digits". Set it again.
- **Cost:** none.
- **Undo:** delete the secret and the environments on the same pages, after the workflows are off (step 19).

## Step 5: First push, worktrees, ruleset

Marks: **not reversible**. The repository is public; what is pushed stays published. The push takes the commits of **all** sessions.

**Done on 2026-12-26:** pushed, and the ruleset `main-protection` is active. The sessions work in their own worktrees, so later
changes reach `main` by pull request. The first run of `ci` was red (ShellCheck in `ci/`).

- **Why:** the bootstrap is applied only from code that is on `origin/main`, and the ruleset needs a finished run of `ci`.
- **Before:**
  - Steps 2, 3 and 4 are done. The pushed files say that the block of step 3 was missing on 2026-12-23.
  - You approved the root files `.github/workflows/ci.yml`, `tools/mask.py` and `tools/oidc_env.sh` (done on 2026-12-24), and
    the session committed them. `terraform.yml`, `dbt-pr.yml` and `dbt-deploy.yml` stay out until step 9: their roles do not exist yet.
    `.github/workflows/kb-release.yml` of Brief 13 is in Git and goes out with this push. It starts only by hand: do not start it
    before step 6. It names the environment `data`, so step 4 really has to be done first.
  - Every brief committed its folder.
  - The security check `public-repo-security` says PASS for exactly these commits, and no commit has a personal e-mail address.
- **Do:** see what goes out, then push.

```bash
git.exe log --oneline main
```

```bash
git.exe push origin main
```

  Wait for the run `brief-11-ci` under Actions. Then let each session move to its own branch and worktree. Only after that: Settings,
  Rules, Rulesets, "New branch ruleset":
  1. Name `main-protection`, enforcement "Active", empty bypass list, target "Default branch".
  2. "Restrict deletions" and "Block force pushes".
  3. "Require a pull request before merging": 0 approvals, only "Rebase" as merge method.
  4. "Require status checks to pass": the check `ci`.
- **Good result:** the job `ci` is green, and a direct push to `main` is refused from now on.
- **If it fails:** `ci` is red: do not create the ruleset yet; the session fixes the cause. If a secret was published, revoke it first,
  then talk about the history.
- **Cost:** none.
- **Undo:** the ruleset can be disabled on the same page. The push cannot be undone.

## Step 6: Bootstrap: the roles

Marks: reversible. This gives GitHub Actions access to the account.

**Done on 2026-12-26:** plan and apply: 92 resources created, none changed or destroyed; 20 roles and 10 managed policies seen by
reading.

- **Why:** all roles under `/rl/data/` for Briefs 11 to 15, the two of Brief 15's approved action (`rl-data-action`,
  `rl-data-ci-action`) included. Later stacks look the roles up.
- **Before:** steps 1, 4 and 5. **`data-ops` exists with its protection**, because `rl-data-ci-action` trusts it. The session ran
  `tools/check_golden.py` with `claude-ro` without findings. The checkout is on `main`, equal to `origin/main`, without changes.
- **Do:** the two files with your values. Git ignores both.

```bash
sed "s/<ACCOUNT_ID>/$ACCOUNT_ID/" bootstrap/backend.hcl.example > bootstrap/backend.hcl
```

```bash
READ_ONLY_ARN=$(aws.exe sts get-caller-identity --query Arn --output text --profile default </dev/null | tr -d '\r')
```

```bash
OPERATOR_ARN=$(aws.exe sts get-caller-identity --query Arn --output text --profile "$PROFILE" </dev/null | tr -d '\r')
```

```bash
sed -e "s|arn:aws:iam::<ACCOUNT_ID>:user/<read-only-user>|$READ_ONLY_ARN|" -e "s|arn:aws:iam::<ACCOUNT_ID>:user/<owner-user>|$OPERATOR_ARN|" bootstrap/terraform.tfvars.example > bootstrap/terraform.tfvars
```

```bash
tail -n 5 bootstrap/terraform.tfvars
```

  The first list must hold the read-only user `claude-ro`, the second your own user. An ARN with `assumed-role` in it is not accepted:
  write the ARN of the IAM role (`arn:aws:iam::...:role/...`) into the file instead. First only the plan:

```bash
$PY -m tools.apply bootstrap --profile "$PROFILE" --plan-only
```

  Give the output from the line `Plan:` down to the session for the summary; a line above it names your admin user. Then apply, and answer `yes`:

```bash
$PY -m tools.apply bootstrap --profile "$PROFILE"
```

- **Good result:** the plan only creates roles and policies under `/rl/data/` and the two resource policies
  `rl-data-tools-log-delivery` and `rl-data-tools-trace-delivery`; nothing is changed or destroyed. A second `--plan-only`
  shows no changes.
- **If it fails:** "not merged" or a Git message: bring the checkout to `origin/main`. Do not use `--skip-git-check` to get past it. A plan that
  destroys something is refused; do not add `--allow-destroy` for a first apply. After an error half-way, run the same command again.
- **Cost:** none for IAM.
- **Undo:** step 23, second half. Only while no stack exists that uses the roles.

## Step 7: First deployment of `11-lake`

Marks: reversible while the buckets are empty; costs money.

- **Why:** three buckets, five Glue databases, the table `rl_raw.events`, two workgroups with scan limits and the table care, switched
  off. The first time by hand, so that the pipeline later has to show zero changes (`PLAN.md`, R5).
- **Before:** steps 1, 3 and 6. The account block of step 3 shows four times `true`.
- **Do:**

```bash
sed "s/<ACCOUNT_ID>/$ACCOUNT_ID/" infra/11-lake/backend.hcl.example > infra/11-lake/backend.hcl
```

```bash
$PY -m tools.apply 11-lake --profile "$PROFILE" --plan-only
```

```bash
$PY -m tools.apply 11-lake --profile "$PROFILE"
```

- **Good result:** only new resources, and a second `--plan-only` shows no changes. The schedule `rl-data-table-care` is `DISABLED`.
  The session checks buckets, databases and workgroups with `claude-ro`.
- **If it fails:** a refused `CreateSchedule` or an unknown service is a limit of the Free plan: stop, the plan has a fallback (`PLAN.md`,
  10.2, row 10). After an error half-way, run the same command again; Terraform goes on from its state.
- **Cost:** below 1 USD a month for everything in this brief (`PLAN.md`, 9). An empty stack costs next to nothing.
- **Undo:** before the first load: step 23, first half. After it: steps 21 to 23.

## Step 8: First load of raw files

Marks: costs money. Not meant to be undone: a loaded event is final.

- **Why:** the events of Briefs 3 to 6 and the synthetic evaluations go to `incoming/` in the raw bucket.
- **Before:** step 7; the commits of step 2 are final. The rule of Brief 12 is not on. This holds for the first load: a later load of a new commit, after step
  4 of Brief 12, goes through its pipeline ("Later: a new file of a real source" there).
- **Do:** the collectors need a Linux Python with the pinned packages. The same environment serves dbt in steps 14, 15 and 17. Install
  it once, in this order:

```bash
python3.12 -m venv build/athena-venv
```

```bash
bash ci/install_dbt.sh build/athena-venv/bin/python requirements-athena.txt
```

```bash
bash ci/install_dbt.sh build/athena-venv/bin/python requirements-ci.txt
```

  Collect, and compare with the committed fixtures. `diff` must print nothing:

```bash
build/athena-venv/bin/python -m collectors.collect --clones /mnt/c/pokusy --out build/raw
```

```bash
diff -r -x README.md fixtures/raw build/raw
```

  Check the files without AWS, then upload and answer `yes`:

```bash
$PY -m tools.load_raw --check --folder build/raw
```

```bash
$PY -m tools.load_raw --profile "$PROFILE" --folder build/raw
```

- **Good result:** before the question the tool lists 540 events: 12 `drills_b03`, 7 `drills_b04`, 391 `agent_b05`, 4 `agent_b06` and
  126 `evals_b10`, only the last ones synthetic. Then every file is uploaded. Other commits give other numbers; then compare with
  `fixtures/raw/README.md`.
- **If it fails:** a bad file stops the run before AWS is called. "different" means that the key exists with other content: nothing is
  overwritten; a corrected source needs a higher `revision`. "apply 11-lake first" means that Athena does not know the source yet. After an
  interrupted upload, run the same command again; it skips what is there.
- **Cost:** less than 0.01 USD.
- **Undo:** only by emptying the bucket (step 22). For a wrong batch see `dbt/README.md`, "A corrected batch".

## Step 9: Workflows with AWS access

Marks: reversible. From here a merge into `main` can start a deployment, always with your approval.

- **Why:** the pipeline takes over what you did by hand.
- **Before:** steps 2, 4, 6, 7 and 8. The pull request of the session adds `terraform.yml`, `dbt-pr.yml` and `dbt-deploy.yml` to
  `.github/workflows/`. The security check says PASS.
- **Do:** read and merge the pull request with "Rebase and merge". Two runs start on `main`:
  1. `brief-11-terraform`: `plan-11-lake` must say "No changes". The workflow then goes on to the next stack. When `apply-12-ingest`
     waits for `data`: open "Review deployments" and **reject**, unless Brief 12 is ready to be deployed. The stacks of Briefs 14 and 15
     are then skipped and the run ends as failed. `13-kb` should still get its turn: if its plan has changes, `apply-13-kb` waits for its
     own review after that. **Reject** it, unless you do step 1 of `../brief-13/docs/runbook-owner.md` now; that step says what to
     compare before you approve and what it costs. GitHub was not tested here: if `13-kb` is skipped too, tell the session. A run that waits holds up all
     later ones. Read the name of the job every time: all stacks use the same environment.
  2. `brief-11-dbt-deploy` waits for `data`. That is step 10.
- **Good result:** zero changes for `11-lake`. The log shows `<account>` where the account ID was. The log also lists the token claims;
  the session compares them with the trust policies.
- **If it fails:** "AWS refused the role": the claims differ from the trust, or the bootstrap is missing. Red plans of later stacks on
  the pull request are expected, because their predecessors are not deployed; they are not required. If `11-lake` shows changes,
  reject it, reject `apply-13-kb` in the same run too, and let the session find out why.
- **Cost:** a few S3 requests.
- **Undo:** Actions, the workflow, "Disable workflow". Or revert the pull request.

## Step 10: First dbt build

Marks: costs money.

- **Why:** the first proof that dbt-athena 1.11.3 runs under dbt-core 1.12.8, and the first tables. It goes through the pipeline
  and not through your profile, because of O1.
- **Before:** steps 8 and 9. `NOT_DEPLOYED` in `dbt-deploy.yml` is `"12 14"`.
- **Do:** Actions, `brief-11-dbt-deploy`, the waiting run, "Review deployments", `data`, "Approve and deploy". If no run waits: "Run
  workflow", branch `main`, action `build`, then approve.
- **Good result:** the job `build` is green to its last step, "store the manifest for pull requests". In the Athena console, workgroup
  `rl-data-ci`, this returns 540, and no `event_id` twice:

```sql
SELECT count(*) AS events, count(DISTINCT event_id) AS ids FROM rl_stg.stg_events
```

- **If it fails:** the log names the model; the session reads it. A failed build writes no release record and no manifest, so a second
  run is safe. If the two dbt packages do not work together, the fallback is dbt-core 1.11 (`PLAN.md`, R4).
- **Cost:** dozens to hundreds of queries at 0.00005 USD or a little more: about a cent. Step 11 measures it.
- **Undo:** step 21. A later build replaces the tables anyway.

## Step 11: Second load, second build, measurement at 1x

Marks: costs money.

- **Why:** it proves that loading and building twice adds no rows, and it gives the numbers without the synthetic volume. The first
  build is not used for that: later builds do other work.
- **Before:** step 10. Nothing else may run in the workgroup `rl-data-etl`: no table care, no `measure mart`, no query by hand.
- **Do:** load the same files again:

```bash
$PY -m tools.load_raw --profile "$PROFILE" --folder build/raw
```

  Actions, `brief-11-dbt-deploy`, "Run workflow", `main`, `build`; approve; wait until it is green. Then in the Athena console,
  workgroup `rl-data-ci`:

```sql
SELECT started_at, finished_at FROM rl_ops.ops_releases ORDER BY finished_at DESC LIMIT 1
```

  Put these two times into the next two lines, in UTC, with `T` and `Z` as here. The values below are only examples:

```bash
SINCE=2027-01-04T10:00:00Z
```

```bash
UNTIL=2027-01-04T10:20:00Z
```

```bash
$PY -m tools.measure build --profile "$PROFILE" --since "$SINCE" --until "$UNTIL" --volume 1x
```

- **Good result:** the load says "Nothing to upload". The query of step 10 still returns 540. `results/lake/build-1x.json` exists. The
  session commits it.
- **If it fails:** code 2: nothing was measured, for example no query in the window; compare the times. "Not every query succeeded": something
  else ran, or the build had an error; build and measure again. Athena keeps the history for 45 days.
- **Cost:** about one more build. The measurement only reads the history.
- **Undo:** nothing to undo. Never edit the file; measure again.

## Step 12: Save the marts

Marks: costs money.

- **Why:** the results of the brief, for the README.
- **Before:** step 10. Not during a measured build.
- **Do:** answer `yes` both times.

```bash
$PY -m tools.measure mart --profile "$PROFILE" --mart mart_gate_summary
```

```bash
$PY -m tools.measure mart --profile "$PROFILE" --mart mart_drill_slo
```

- **Good result:** `results/lake/mart_gate_summary.json` and `results/lake/mart_drill_slo.json`. As long as Brief 10 has no live result,
  `count_real` of the first one is 0. The session compares the counts with DuckDB and fills the README.
- **If it fails:** code 2: nothing was written; the message is masked.
- **Cost:** two queries, about 0.0001 USD.
- **Undo:** nothing to undo. A new run keeps the earlier file under another name.

## Step 13: Compare with the scoreboard of Brief 10

**Not run: on 2026-12-29 the owner decided not to wait for Brief 10.** It has no live evaluation, so the tool ends with code 3, and the acceptance point is "not met". The step stays here for the case that a live result appears before the clean-up.

- **Why:** `mart_gate_summary` has to give the same numbers as Brief 10.
- **Before,** in this order:
  1. The live evaluation of Brief 10 is committed in `project50` and pushed.
  2. A pull request moves the commit of `evals_b10` in `collectors/sources.yaml` to it and removes the line `synthetic_input` there.
  3. The new files are collected and loaded (step 8), and dbt has built them (step 10, "Run workflow").
     After step 4 of Brief 12, do this as "Later: a new file of a real source" in `../brief-12/docs/runbooks/owner.md` says.
  4. `mart_gate_summary` is saved again (step 12).
  5. `project50` is checked out at exactly that commit, without changes.
- **Do:**

```bash
$PY -m tools.scoreboard --evals ../../project50/evals/results --mart results/lake/mart_gate_summary.json
```

- **Good result:** exit code 0, "EQUAL", and `results/lake/scoreboard.json`.
- **If it fails:** code 1: the file lists every difference; the README has to explain them. Code 2: could not compare (wrong path, broken
  file, checkout not at the commit, result not committed), nothing was written. Code 3: no live result.
- **Cost:** none, it reads two local files. The live evaluation belongs to Brief 10.
- **Undo:** nothing to undo.

## Step 14: Parity and the pull request build

Marks: costs money; creates a temporary database and deletes only that.

- **Why:** it proves that DuckDB and Athena build the same tables, and that a pull request builds only what it changes.
- **Before:** step 10, because the slim build needs the manifest. The synthetic volume is not loaded.
- **Do:** the session prepares a branch that changes one model. Say yes to its push and open the pull request. `brief-11-dbt-pr` needs no
  approval. Read the comment and the summary of the run, then close or merge the pull request and wait for the job `cleanup`.
- **Good result:** the comment names the changed model and the models below it, the queries, the bytes and the cost. The parity table
  shows equal counts and hashes for every table. After closing, `cleanup` is green: `rl_pr_` with the number is gone.
- **If it fails:** a different hash is a finding, not an accident: the session looks for the function that differs. If `cleanup` is red, run it
  again under Actions. By hand, after the set-up of O1 in step 15, the parity test and the removal of its rest are below. Run the
  first one also when the pull request passed: it writes `results/lake/parity.md`, which the README needs.

```bash
build/athena-venv/bin/python -m tools.parity --number 0 --profile "$PROFILE" --output results/lake/parity.md
```

```bash
build/athena-venv/bin/python -m tools.parity --number 0 --profile "$PROFILE" --clean
```

- **Cost:** each query at least 0.00005 USD; about a cent.
- **Undo:** closing the pull request removes everything it made.

- **Evidence to keep:** the session writes into the README the links of the pull request comment and of the green `cleanup` run,
  and the result of the count query after the second load (step 11).
- **The red run of CI:** the acceptance check also wants CI to fail on a broken fixture. The session prepares a branch that
  breaks one fixture; say yes to its push, open the pull request, wait for the red `ci`, close it **without merging**. The
  session writes the links of the red and a green run into the README.

## Step 15: Load the synthetic volume

Marks: costs money. **Needs O1.** Do not upload anything before the check below prints `custom-process`: without dbt you could neither build
nor remove the volume.

- **Why:** the measurements of step 16 need a large set: 1,000,127 generated `tool_call` events, 60 files, one per day from 2026-10-01 to
  2026-11-29, all with `synthetic = true` and the source `synthetic_volume`.
- **Before:** steps 11, 12 and 14, steps 1 to 7 of `../brief-14/docs/runbook-owner.md` (for the build between steps 16 and 17), and enough
  time to do steps 15 to 17 in one go. **From the upload to the end of step 17: no run of
  `brief-11-dbt-deploy`, no merge into `main` that changes `brief-11/dbt/`, no pull request with dbt changes, and by hand only builds
  with `raw_dt_from` and `raw_dt_to`** (O6), except the one of `srv_tool_calls` after step 16, which reads no raw file. Brief 12's rule is off. The environment `build/athena-venv` of step 8 exists.
  `main` is up to date ("How to read it").
- **dbt's credentials (O1):** once, write a profile of the same name into the WSL file `~/.aws/config`. It holds no key, only the
  command that asks `aws.exe` for credentials when dbt needs them. **Never run that command by hand:** it prints the secrets, and
  sessions can read the Terminal panel.

```bash
mkdir -p -m 700 ~/.aws
```

  This must print `0`, or say that there is no such file. Otherwise do not add the profile again:

```bash
grep -cF "[profile $PROFILE]" ~/.aws/config
```

```bash
printf '\n[profile %s]\nregion = eu-north-1\ncredential_process = "%s" configure export-credentials --profile=%s --format process\n' "$PROFILE" "$(command -v aws.exe)" "$PROFILE" >> ~/.aws/config
```

```bash
AWS_PROFILE="$PROFILE" build/athena-venv/bin/python -c 'import boto3; c = boto3.Session().get_credentials(); print(c.method if c else None)'
```

  The check must print `custom-process`. `ProfileNotFound`, `None`, an error or another word: stop and give the session the masked
  message. A profile that asks for an MFA code may hang here. To undo, delete the section from `~/.aws/config` in WSL with an editor.
- **Do:** generate the files. The last line must be "same as tools/make_volume.json":

```bash
build/athena-venv/bin/python -m tools.make_volume --out build/volume
```

  Upload them. One file is one day and one batch:

```bash
$PY -m tools.load_raw --profile "$PROFILE" --folder build/volume
```

  Tell dbt the buckets and folders. None of these is a credential:

```bash
export DBT_PROFILES_DIR=. DBT_TARGET_PATH="$PWD/build/dbt-target" DBT_LOG_PATH="$PWD/build/dbt-logs" RL_LAKE_BUCKET="rl-data-lake-$ACCOUNT_ID-eu-north-1" RL_RESULTS_BUCKET="rl-data-athena-results-$ACCOUNT_ID-eu-north-1"
```

  Build `stg_events` in six windows of ten days, so that every query stays below 1 GB and 100 partitions. The loop stops at the first
  error:

```bash
for WINDOW in 2026-10-01:2026-10-10 2026-10-11:2026-10-20 2026-10-21:2026-10-30 2026-10-31:2026-11-09 2026-11-10:2026-11-19 2026-11-20:2026-11-29; do (cd dbt && AWS_PROFILE="$PROFILE" ../build/athena-venv/bin/dbt build --target athena --select stg_events --exclude-resource-type unit_test --vars "{raw_dt_from: '${WINDOW%%:*}', raw_dt_to: '${WINDOW##*:}'}") || break; done
```

- **Good result:** 60 files uploaded, six green builds. `SELECT count(*) FROM rl_stg.stg_events WHERE source = 'synthetic_volume'` returns
  1000127, and the query of step 10 returns 1000667.
- **If it fails:** `Bytes scanned limit was exceeded`: halve the windows. The loop can run again from the start: loaded events are left out.
- **Cost:** 953 MB in S3, about 0.02 USD a month. The builds scan a few GB by estimate, a few cents; not measured.
- **Undo:** step 17.

## Step 16: Measurement at 100x and the cancelled query

Marks: costs money.

- **Why:** what a build costs with the volume, and the proof that the workgroup stops a query without a partition filter.
- **Before:** step 15, in the same terminal, because its variables are used here. During the build nothing else runs in `rl-data-etl`:
  no table care, no `measure mart`, no query by hand. Do **not** use the pipeline for this build (O6).
- **Do:** note the start, build every model with a window that holds only the real days, note the end:

```bash
SINCE=$(date -u +%Y-%m-%dT%H:%M:%SZ)
```

```bash
(cd dbt && AWS_PROFILE="$PROFILE" ../build/athena-venv/bin/dbt build --target athena --exclude tag:release source:rl_ops+ path:models/serve --exclude-resource-type unit_test --vars "{raw_dt_from: '2026-12-01', raw_dt_to: '2026-12-31'}")
```

```bash
UNTIL=$(date -u +%Y-%m-%dT%H:%M:%SZ)
```

```bash
$PY -m tools.measure build --profile "$PROFILE" --since "$SINCE" --until "$UNTIL" --volume 100x
```

  Only now, with the volume loaded, the query that has to be cancelled; answer `yes`:

```bash
$PY -m tools.measure limit --profile "$PROFILE"
```

- **Good result:** `results/lake/build-100x.json`, and `results/lake/scan-limit.json` with the query ID and `cancelled_by_limit` `true`
  (exit code 0). The query of step 10 still returns 1000667. The build makes the core tables and marts over the whole volume, but it
  does not read the raw files of the volume: the README has to say so next to the comparison with 1x.
- **If it fails:** `measure build` with code 2: the window ends in the future (the clock of WSL is ahead), a query of the window still runs, or
  there was none. Wait and measure again with the same two values. `measure limit` with code 1: the limit did not cancel the query; is
  the volume really there?
- **Cost:** by estimate a few cents for the build. The cancelled query is billed for what it scanned, about 0.0005 USD.
- **Undo:** nothing to undo.
- **Before step 17:** build the large table of Brief 14, `srv_tool_calls`, as step 8 of `../brief-14/docs/runbook-owner.md` says. Steps 16
  and 17 leave the serving models out, so it needs a build of its own, and that works only while the volume is loaded. If you skip it, you
  have to load the volume again. It needs `14-serve` and steps 1 to 7 of that runbook, in the order given at the top. Then go on with
  step 17 at once.

## Step 17: Remove the synthetic volume

Marks: **deletes data, for ever.** Target: everything below `incoming/source=synthetic_volume/` in the raw bucket, old versions
included, and the rows of that source in the tables, except the copies in `rl_serve.srv_tool_calls`: they stay until the next
`brief-11-dbt-deploy`.

- **Why:** as long as it is there, normal builds come close to their limit and pull request builds pass theirs (O6).
- **Before:** `build-100x.json` and `scan-limit.json` are there and good. `srv_tool_calls` is built with the volume (end of step 16). O1 is solved. Brief 12 does not write `stg_events` yet: afterwards dbt
  cannot rebuild it. The files can be made again, byte for byte, with `tools/make_volume.py`. Look at the target first; it must be 60:

```bash
aws.exe s3api list-objects-v2 --bucket "rl-data-raw-$ACCOUNT_ID-eu-north-1" --prefix "incoming/source=synthetic_volume/" --query "length(Contents)" --region eu-north-1 --profile "$PROFILE" </dev/null
```

- **Do:** first the files, or the next build loads them again. The tool shows the count and asks for the sentence
  `empty rl-data-raw incoming/source=synthetic_volume/`. **Never leave `--prefix` out here**: that would empty the whole bucket.

```bash
$PY -m tools.empty_buckets --profile "$PROFILE" --bucket rl-data-raw --prefix "incoming/source=synthetic_volume/"
```

  Then rebuild `stg_events` and everything below it from the files that are left. In a new terminal, do step 0 and the `export` of step 15
  first.

```bash
(cd dbt && AWS_PROFILE="$PROFILE" ../build/athena-venv/bin/dbt build --target athena --full-refresh --select stg_events+ --exclude tag:release source:rl_ops+ path:models/serve --exclude-resource-type unit_test)
```

- **Good result:** the tool says how many versions it deleted. The query of step 10 returns 540 again.
- **If it fails:** the tool refuses the prefix: nothing was deleted; stop and tell the session. The build fails after the deletion:
  run it again; the raw files of the real sources are untouched.
- **Cost:** about one build.
- **Undo:** none. Step 15 makes the same data again.

## Step 18: Table care, on and off again

Marks: the schedule is reversible; costs money. `VACUUM` deletes snapshots of `rl_core` that are older than 5 days, for ever.

- **Why:** one run of `OPTIMIZE` and `VACUUM` proves the state machine; the schedule may be on for a session only.
- **Before:** step 10. No build and no measurement runs. The checkout is on `main`, equal to `origin/main`.
- **Do:** switch the schedule on. The file is ignored by Git:

```bash
sed "s/^care_schedule_enabled = false/care_schedule_enabled = true/" infra/11-lake/terraform.tfvars.example > infra/11-lake/terraform.tfvars
```

```bash
$PY -m tools.apply 11-lake --profile "$PROFILE"
```

  The plan must change one thing: the schedule, `DISABLED` to `ENABLED`. It would run on Sunday at 03:00 UTC, so start one run yourself:
  Step Functions console, `eu-north-1`, `rl-data-table-care`, "Start execution", without changing the input. When it has ended, switch the schedule
  off **in the same session**:

```bash
rm infra/11-lake/terraform.tfvars
```

```bash
$PY -m tools.apply 11-lake --profile "$PROFILE"
```

```bash
aws.exe scheduler get-schedule --name rl-data-table-care --query State --output text --region eu-north-1 --profile "$PROFILE" </dev/null
```

- **Good result:** the execution is "Succeeded", and the last command prints `DISABLED`.
- **If it fails:** `TableCareFailed`: the output of `EachTable` in the execution names the table. Switch the schedule off anyway. Every merge
  into `main` also plans it back to `DISABLED`, because the pipeline does not see your file.
- **Cost:** twelve statements at 0.00005 USD or a little more, and a few state transitions: below a cent.
- **Undo:** the second half of the step. Deleted snapshots do not come back.

## Step 19: Clean-up: stop the pipelines

Marks: reversible. From here to step 23 the order matters (`PLAN.md`, 10.2, row 2; `tools/teardown.py`).

- **Why:** a run on `main` would build again what you remove.
- **Before:** every result, recording and evidence file you want to keep is on `main`. **What is only in a bucket is lost.** All five
  briefs are finished. Brief 15 first: items 1 to 3 of step 12 of `../../brief-15/docs/runbook.md`. Its records of the approved
  actions are only in the account until then.
- **Do:**
  1. Close every open pull request and wait for each `cleanup` job. It drops the databases `rl_pr_`. A pull request with a conflict
     starts no `cleanup`: resolve the conflict first.
  2. Actions: "Disable workflow" for `brief-11-terraform`, `brief-11-dbt-deploy`, then `brief-11-dbt-pr`, `brief-13-kb-release` and
     `brief-15-data-action`, where they exist. Never `ci` or `evals-data`: they stay on, and a required check that is disabled blocks
     every pull request.
  3. No run is active or waiting for an approval.
  4. No workflow can switch a schedule off after this. `rl-data-freshness` and `rl-data-table-care` are `DISABLED`, in EventBridge
     Scheduler or, for `rl-data-freshness`, in EventBridge rules.
- **Good result:** this shows no database that starts with `rl_pr_`:

```bash
aws.exe glue get-databases --query "DatabaseList[].Name" --output text --region eu-north-1 --profile "$PROFILE" </dev/null
```

- **If it fails:** if a `rl_pr_` database is left, run the `cleanup` job again before you disable `brief-11-dbt-pr`.
- **Cost:** none.
- **Undo:** "Enable workflow".

## Step 20: Clean-up: the stacks of Briefs 12 to 15

Marks: **deletes data, for ever:** Lambda functions, state machines, the lock and budget tables, the vector index, the gateway.

- **Why:** they stand on `11-lake` and on the roles, so they go first. Skip a stack that was never deployed.
- **Before:** step 19. No execution of `rl-data-action`, `rl-data-ingest` or `rl-data-unpublish` runs. The switches of Briefs 13 and 14 are
  off (`../../brief-13/README.md`, `../../brief-14/docs/runbook-owner.md`, steps 13 and 14). If `14-governance` was built, remove it first
  as its `../../brief-14/infra/14-governance/README.md` says.

  Terraform runs here with your admin profile straight from the folder that all sessions share. So first make sure that it holds exactly
  what is on GitHub. The first command must print nothing, the last two must print the same commit. Otherwise stop:

```bash
git.exe status --porcelain
```

```bash
git.exe fetch origin main
```

```bash
git.exe rev-parse HEAD
```

```bash
git.exe rev-parse origin/main
```

- **Do:** the order, and what each stack needs before its destroy:

| # | Stack | First |
|---|---|---|
| 1 | `../brief-15/infra/15-action` | Brief 15's runbook, step 12, items 1 to 3: steps 21 and 22 delete the only record of the approved actions |
| 2 | `../brief-15/infra/15-triage` | its zip. `14-serve` still has to exist: the plan reads two SSM parameters of it (O4) |
| 3 | tables of `rl_serve`, then `serve/` in the lake bucket | the two commands below |
| 4 | `../brief-14/infra/14-serve` | its zips, below |
| 5 | `../brief-13/infra/13-kb` | empty its buckets with its own tool, `../../brief-13/README.md` |
| 6 | `../brief-12/infra/12-ingest` | its zips |

  The backends of all five, once:

```bash
for STACK in brief-15/infra/15-action brief-15/infra/15-triage brief-14/infra/14-serve brief-13/infra/13-kb brief-12/infra/12-ingest; do sed "s/<ACCOUNT_ID>/$ACCOUNT_ID/" "../$STACK/backend.hcl.example" > "../$STACK/backend.hcl"; done
```

  The zips for rows 2, 4, 5 and 6 (row 4 also needs `sql` in that command if its SQL target is on):

```bash
(cd ../brief-15 && py.exe -3.12 -m gateway.package_lambda evidence)
```

```bash
(cd ../brief-12 && py.exe -3.12 tools/package_lambda.py --contracts ../brief-11/contracts)
```

```bash
(cd ../brief-13 && py.exe -3.12 tools/package_lambda.py)
```

```bash
(cd ../brief-14 && build/agent-venv/Scripts/python.exe -m tools.package_lambda metric boundary --download)
```

  For each stack: set the name, `init`, then `destroy`. Change the first line for the next row. Read the plan before you type `yes`: it
  must name only things of that stack.

```bash
STACK=../brief-15/infra/15-action
```

```bash
WSLENV=AWS_PROFILE AWS_PROFILE="$PROFILE" terraform.exe -chdir="$STACK" init -lockfile=readonly -backend-config=backend.hcl
```

```bash
WSLENV=AWS_PROFILE AWS_PROFILE="$PROFILE" terraform.exe -chdir="$STACK" destroy
```

  Row 3, between `15-triage` and `14-serve`. The sentence is `empty rl-data-lake serve/`:

```bash
for TABLE in rl_serve.srv_data_drills rl_serve.srv_drill_runs rl_serve.srv_gate_summary rl_serve.srv_ingest_lag rl_serve.srv_tool_calls; do aws.exe athena start-query-execution --query-string "DROP TABLE IF EXISTS $TABLE" --work-group rl-data-etl --output text --region eu-north-1 --profile "$PROFILE" </dev/null; done
```

```bash
$PY -m tools.empty_buckets --profile "$PROFILE" --bucket rl-data-lake --prefix serve/
```

- **Good result:** each destroy ends with "Destroy complete!".
- **If it fails:** run the same destroy again. A bucket that is not empty: row 5 was skipped. If the state is locked, find out who holds the lock
  first. The tool refuses `serve/` while a table is still there: the drops run in the background, wait a minute.
- **Cost:** none; `DROP TABLE` is free.
- **Undo:** none for the data. The stacks can be deployed again from Git.

## Step 21: Clean-up: drop the tables

Marks: **deletes data, for ever.** Targets: exactly the tables and views in the two commands.

- **Why:** dbt made the tables, so Terraform does not know them. `DROP TABLE` in Athena also removes the files of an Iceberg table.
- **Before:** step 20. Look at what is there. A name that is not in the commands below (for example a `__dbt_tmp` left by a stopped
  build) needs its own `DROP TABLE` in the Athena console:

```bash
for DATABASE in rl_raw rl_stg rl_core rl_mart rl_ops; do aws.exe glue get-tables --database-name "$DATABASE" --query "TableList[].[DatabaseName, Name]" --output text --region eu-north-1 --profile "$PROFILE" </dev/null; done
```

- **Do:** first the views, then the tables. Names that do not exist are skipped.

```bash
for VIEW in rl_stg.stg_data_drill_runs rl_stg.stg_kb_chunks rl_stg.stg_tool_calls rl_ops.v_batch_status; do aws.exe athena start-query-execution --query-string "DROP VIEW IF EXISTS $VIEW" --work-group rl-data-etl --output text --region eu-north-1 --profile "$PROFILE" </dev/null; done
```

```bash
for TABLE in rl_stg.stg_events rl_stg.stg_agent_runs rl_stg.stg_drill_runs rl_stg.stg_eval_results rl_core.case_map rl_core.dim_config rl_core.dim_task rl_core.fct_agent_runs rl_core.fct_drill_runs rl_core.fct_eval_results rl_core.fct_tool_calls rl_mart.mart_drill_slo rl_mart.mart_gate_summary rl_mart.mart_ingest_lag rl_mart.mart_kb_releases rl_ops.ops_releases rl_ops.ops_batches rl_ops.ops_dq_results rl_ops.ops_quarantine rl_ops.ops_actions; do aws.exe athena start-query-execution --query-string "DROP TABLE IF EXISTS $TABLE" --work-group rl-data-etl --output text --region eu-north-1 --profile "$PROFILE" </dev/null; done
```

- **Good result:** each command prints one query ID per name. After a minute the list of the first command shows only `rl_raw events`, which
  Terraform removes.
- **If it fails:** the query ID says only that the statement started. The Athena console, "Recent queries", workgroup `rl-data-etl`, has the
  error.
- **Cost:** none, DDL is free.
- **Undo:** none. While the raw bucket is full, dbt can build everything but the tables of `rl_ops` again.

## Step 22: Clean-up: empty the buckets

Marks: **deletes data, for ever.** Targets: all objects and all old versions in `rl-data-raw`, `rl-data-lake` and
`rl-data-athena-results`.

- **Why:** the buckets have `force_destroy = false`, so Terraform cannot delete a full one.
- **Before:** step 21. Last look: the results in `results/` are on `main`, and the pinned source commits still exist on GitHub. The raw
  files of Brief 12's drills are nowhere else.
  Do the four `git.exe` checks of step 20 again: the tool runs from the shared folder with your admin profile.
- **Do:** one bucket at a time. The tool shows the count and asks for a sentence such as `empty rl-data-raw`.

```bash
$PY -m tools.empty_buckets --profile "$PROFILE" --bucket rl-data-raw
```

```bash
$PY -m tools.empty_buckets --profile "$PROFILE" --bucket rl-data-lake
```

```bash
$PY -m tools.empty_buckets --profile "$PROFILE" --bucket rl-data-athena-results
```

- **Good result:** a second run of each says that the bucket is empty.
- **If it fails:** a refused lake bucket names a table that still points into it: back to step 21. After an error half-way, run it again.
- **Cost:** a few list requests.
- **Undo:** none.

## Step 23: Clean-up: destroy `11-lake` and the bootstrap

Marks: **deletes** the buckets, databases, workgroups with their query history, and then all roles under `/rl/data/`.

- **Why:** nothing of the project stays in the account.
- **Before:** step 22. For the bootstrap: every stack of step 20 is gone, or nobody can remove it with its role any more.
  Do the four `git.exe` checks of step 20 again: this step also uses your admin profile straight from the shared folder.
- **Do:** read each plan before you type `yes`. The first one names only `11-lake`:

```bash
WSLENV=AWS_PROFILE AWS_PROFILE="$PROFILE" terraform.exe -chdir=infra/11-lake init -lockfile=readonly -backend-config=backend.hcl
```

```bash
WSLENV=AWS_PROFILE AWS_PROFILE="$PROFILE" terraform.exe -chdir=infra/11-lake destroy
```

  The second one names only roles and policies under `/rl/data/` and the two `rl-data-tools-*-delivery` resource policies. The OIDC provider belongs to `projekt41` and must **not** be in it.

```bash
WSLENV=AWS_PROFILE AWS_PROFILE="$PROFILE" terraform.exe -chdir=bootstrap init -lockfile=readonly -backend-config=backend.hcl
```

```bash
WSLENV=AWS_PROFILE AWS_PROFILE="$PROFILE" terraform.exe -chdir=bootstrap destroy
```

- **Good result:** twice "Destroy complete!".
- **If it fails:** `BucketNotEmpty`: a file arrived after step 22; empty that bucket again. Then run the same destroy again.
- **After both:** the workflow `terraform.yml` deletes a saved plan only after its apply, so every rejected one is still under
  `project51/plans/` in the shared state bucket. Delete the objects under that prefix only, never anything else in the bucket. Old
  versions stay there for 90 days.
- **Cost:** none.
- **Undo:** none for the data. Steps 6 and 7 create the empty stacks again.

## Step 24: Final check

- **Why:** the acceptance point "`terraform destroy` leaves nothing behind".
- **Before:** step 23. The read-only profile is enough, so the session can run this too.
- **Do:**

```bash
$PY -m tools.teardown --check --profile default
```

- **Good result:** `0 things are left, 0 lookups failed.` and exit code 0. The session saves the masked output as evidence.
- **If it fails:** code 1: each line that starts with `left:` names one thing; go back to the step that removes it. Code 2: a lookup failed, so
  nothing is proven; run it again.
- **What the tool does not look for:** the log and trace delivery of the gateway (delivery sources and delivery destinations
  `rl-data-tools-logs` and `rl-data-tools-traces`), the resource policies `rl-data-tools-log-delivery` (CloudWatch Logs) and
  `rl-data-tools-trace-delivery` (X-Ray), the workload identity that AWS named after the gateway, and what `14-governance` leaves in
  Lake Formation. Look for them by hand before you call the account empty.
- **Cost:** none.
- **Undo:** nothing to undo; it only reads.

**What stays on purpose:** the state files in the shared state bucket, the block of public S3 access (step 3) and the OIDC provider. On
GitHub the environments and the secret `ACCOUNT_ID` stay until you delete them.
