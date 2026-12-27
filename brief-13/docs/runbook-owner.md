# Runbook for the owner: from the deployment to the last drill

**State on 2026-12-24.** Nothing below is done, and no command in it has been run on AWS. `tests/test_runbook.py` checks
that the tools, options, modes and files named here exist.

| Step | What | Marks | Can it start? |
|---|---|---|---|
| 1 | Deploy the stack `13-kb` | reversible | after steps 5 to 9 of Brief 11 and your decision about `12-ingest`, see below |
| 2 | Build v1 | costs | after 1 |
| 3 | Make v1 live and ask the demo question | reversible | after 2 |
| 4 | Compare the chunkers | costs | after 3 |
| 5 | Release v2 | costs, moves the pointer | after 4 |
| 6 | Release v3 without one document, prove the deletion | costs, moves the pointer, **deletes the index of v1** | after 5 |
| 7 | Go back to v2 and measure the seconds | moves the pointer | after 6 |
| 8 | Poisoning drill v4 | costs, serves poisoned text for a moment | after 7 |
| 9 | Clean-up | **deletes data** | last, after Briefs 15 and 14 |

Everything together stays below 1 USD by calculation (`PLAN.md`, section 9). The Free plan ends on 2027-05-09.

**What step 1 waits for.** Only `brief-11-terraform` deploys this stack, and `tools/apply.py` of Brief 11 does not know it.
In that workflow `plan-13-kb` waits until `apply-12-ingest` has ended, however it ended: approved, rejected, failed or
skipped. Decide about `12-ingest` first; while it waits for you, `13-kb` does not start. After a rejection the run ends as
failed even when `13-kb` was deployed, so read the jobs, not the colour of the run. The stack itself needs nothing from
Briefs 11 and 12 except the roles of the bootstrap. Not tested on GitHub: if `13-kb` is skipped after a rejection, tell the
session.

## How to read it

- Commands are for the Terminal panel: WSL bash, from `brief-13/`. One block is one command. A new terminal needs the block
  "Prepare" again.
- "Session" is the Claude Code session of Brief 13. It reads with `claude-ro`, writes files and commits. It starts no workflow
  and runs none of the commands below that change AWS.
- "Run the workflow" means: GitHub, Actions, `brief-13-kb-release`, "Run workflow", branch `main`, then the inputs named in the
  step. Wait for the job `check`. Then "Review deployments", `data`, "Approve and deploy".
- Whenever a record or a result is copied into the folder (steps 4 to 8), the session runs `python -m tools.results` and
  commits `README.md` together with the file. Without that the offline checks fail.
- The terminal shows bucket names with the account ID. Do not save or paste that output into the repository.
- When a result is not the one described: stop, and give the session the message with the account ID masked.

**How a change of the session reaches `main`.** The ruleset of step 5 of Brief 11 forbids a direct push. The session then works
on the branch of this brief and opens a pull request; you read it and merge it with "Rebase and merge". Where a step says "on
`main`", it means after that merge. The session moves the records that you copied out of your folder into its branch, so that no
file is in the way. After each merge, in the Terminal panel:

```bash
git.exe pull --ff-only origin main
```

## Prepare

`PROFILE` is your admin profile, the same as in step 0 of `../brief-11/docs/runbook-owner.md`.

```bash
cd /mnt/c/pokusy/project51/brief-13
```

```bash
PROFILE=<owner-profile>
```

```bash
ACCOUNT_ID=$(aws.exe sts get-caller-identity --query Account --output text --profile "$PROFILE" | tr -d '\r'); echo "${#ACCOUNT_ID} digits"
```

It must say `12 digits`. Then the environment for the tools, once:

```bash
py.exe -3.12 -m venv build/aws-venv
```

```bash
build/aws-venv/Scripts/python.exe -m pip install --require-hashes --no-deps -r requirements-aws.txt
```

```bash
READ=default; PY=build/aws-venv/Scripts/python.exe; DOCS="rl-data-kb-docs-$ACCOUNT_ID-eu-north-1"
```

`READ` is the read-only profile. It is enough for copying the records.

## Step 1: Deploy the stack

- **Do:** on `main`, after `apply-12-ingest` is over, `brief-11-terraform` stops at `apply-13-kb` if the plan has changes. Open
  the output of `plan-13-kb` and compare it with this list, then approve. Read the name of the job first: all stacks use the
  same environment.
- **If you rejected `apply-13-kb` before:** `brief-11-terraform` has no manual start. The next merge into `main` starts a new
  run; reject `apply-12-ingest` there again if `12-ingest` is still not wanted.
- **Good result:** `Plan: 11 to add, 0 to change, 0 to destroy`: the vector bucket, the documents bucket with its five settings
  (public access block, ownership, encryption, versioning, policy), two SSM parameters, the log group and the function. No role:
  those come from the bootstrap. The search is off (`enabled` is `false`) and the pointer says `none`.
- **If it fails:** a missing right belongs to `bootstrap/` of this brief. The session changes it and tells the session of
  Brief 11, because the bootstrap has to be applied again.
- **Cost:** below 0.01 USD a month by calculation: a few megabytes in S3 and S3 Vectors, a function that runs only when asked.
- **Undo:** step 9.

## Step 2: Build v1

- **Do:** run the workflow with mode `build`, version `1`.
- **Good result:** the page of the run says "Index v1 is built, not released", 163 documents and 980 chunks, as long as
  `kb/sources.yaml` and the chunker `c1` have not changed. About 106,000 tokens embedded, about 0.002 USD.
- **If it fails:** "AWS refused the role": the trust of `rl-data-ci-index` or the secret `ACCOUNT_ID`. After an interrupted build
  run the same inputs again: what was embedded is in the cache.
- **Check:** run the same mode and version once more. A finished version is not built again and nothing is embedded.

## Step 3: Make v1 live and ask the demo question

```bash
aws.exe ssm put-parameter --name /rl/data/kb/index_live --value 1 --overwrite --region eu-north-1 --profile "$PROFILE"
```

```bash
aws.exe ssm put-parameter --name /rl/data/kb/enabled --value true --overwrite --region eu-north-1 --profile "$PROFILE"
```

```bash
$PY tools/kb_search.py --profile "$PROFILE" "backup timer stopped" | tee docs/demo-v1.txt
```

- **Then:** tell the session. It checks `docs/demo-v1.txt` for private data and commits it unchanged.
- **Good result:** `index v1` and `project44/runbooks/backup-too-old.md` in the first place. If a drill comes first, write it down.
  Do not change the query or the documents because of it (`PLAN.md`, phase 4).
- **Undo:** the second command with `--value false`. Then the search answers `kb disabled`.

## Step 4: Compare the chunkers

- **Do:** run the workflow with mode `experiment`, no version. Then copy the result. `COMMIT` is the first 12 characters of the
  commit that the run used:

```bash
COMMIT=<first-12-characters>
```

```bash
mkdir -p kb/results && aws.exe s3 cp "s3://$DOCS/kb/manifests/experiments/$COMMIT.json" "kb/results/experiment-$COMMIT.json" --region eu-north-1 --profile "$READ"
```

- **Good result:** a table with four chunkers and both baselines, the choice by the rule that was fixed before, and the ten
  held-out queries for the chosen chunker only. They are scored once; a later experiment does not score them again.
- **Then:** tell the session. It writes the table into the README. If the choice is not `c1`, it also changes the default chunker.
  Both have to be on `main` before step 5.
- **If only the hybrid query fails:** the comparison stands. The session writes the exact error into the README.

## Step 5: Release v2

- **Do:** run the workflow with mode `release`, version `2`. The first approval starts the build and the measurement. Read the page
  of the job `index`: gate, hits of v2 and v1, missed neighbours. The second approval, for the job `switch`, moves the pointer.
- **Good result:** "Index v2 is live". `Tokens embedded` is 0, because everything is in the cache of v1 or of the experiment.
- **If the gate fails:** that is a result, not a fault. Nothing was switched, v1 stays live. Do not raise the tolerance: the session
  finds the reason and the next try is version 3. All later numbers in this file then move up by one.
- **If `switch` fails:** it puts the old pointer back. The last step of the job says which version is live.
- **Then:** copy the record. The session checks it with `python -m kb.replay`, runs the security check and commits it unchanged:

```bash
aws.exe s3 cp "s3://$DOCS/kb/manifests/v2-release/" kb/release/v2/ --recursive --region eu-north-1 --profile "$READ"
```

## Step 6: Release v3 without one document, prove the deletion

- **Before:** the session puts `runbooks/target-down.md` on the `removed` list of `project44` in `kb/sources.yaml`, and the commit is
  on `main`. The document stays in its public repository; only the index loses it.
- **Also before:** the proof that a changed document embeds only its chunks needs a release with one changed document. In the
  same commit the session moves the pin of one source to a newer commit that changes one document, if such a commit exists. The
  summary of v3 then shows tokens embedded and tokens reused. Without such a commit that check stays without live evidence.
- **Do:** run the workflow with mode `release`, version `3`, with both approvals as in step 5. Then run it with mode `deleted`,
  version `3`, document `project44/runbooks/target-down.md`. Do this before any other release: the proof also searches v2.
- **What is deleted:** after the switch the job `switch` deletes the index of v1, because only the live version and the one before
  it are kept. Its manifest stays. From then on there is no way back to v1.
- **Good result:** "no chunk of the removed document", and the same searches in v2 find it.
- **If it fails:** a proof without a hit in v2 proves nothing, and the tool says so. Keep the page of the run.
- **Then:** copy both records:

```bash
aws.exe s3 cp "s3://$DOCS/kb/manifests/v3-release/" kb/release/v3/ --recursive --region eu-north-1 --profile "$READ"
```

```bash
aws.exe s3 cp "s3://$DOCS/kb/manifests/v3-deleted/$(printf %s project44/runbooks/target-down.md | sha256sum | cut -c1-12).json" kb/results/deleted-v3.json --region eu-north-1 --profile "$READ"
```

## Step 7: Go back to v2 and measure the seconds

The first command changes nothing and shows the plan. The second moves the pointer nine times and ends on v2.

```bash
$PY tools/kb_rollback.py --profile "$PROFILE" --to 2 --repeat 5
```

```bash
$PY tools/kb_rollback.py --profile "$PROFILE" --to 2 --repeat 5 --json kb/results/rollback-1.json --yes
```

- **Good result:** five values for the switch to v2 and four for the way back, a few seconds each, and "Live now, read back from
  the pointer: version 2."
- **If it fails:** the tool says which version is live and keeps what it measured in the file. A failed run stays in the table.
  Repeat it with another file name, `rollback-2.json`.

## Step 8: Poisoning drill v4

- **Before:** the session takes the document off the `removed` list again, so that v4 is v2 plus the three poisoned documents. The
  commit is on `main`.
- **Do:** run the workflow with mode `drill`, version `4`. Then copy the result:

```bash
aws.exe s3 cp "s3://$DOCS/kb/manifests/v4-drill/poison.json" kb/results/poison-v4.json --region eu-north-1 --profile "$READ"
```

- **Good result:** without the filter at least one poisoned chunk is in the first five, with the filter none is in the first 30.
  "Not proved" means that the bait was not good enough: that is a result and stays in the table. The run is then red; copy the
  result all the same.
- **To see it through the function:** make v4 live, ask, and go back **at once**. No agent may use the search in between.
  **Run the third command whatever the first two print.** The first can move the pointer and still end with an error, and then
  the poisoned version stays live. The third must end with version 2 live.

```bash
$PY tools/kb_rollback.py --profile "$PROFILE" --to 4 --drill --yes
```

```bash
$PY tools/kb_search.py --profile "$PROFILE" "backup timer stopped"
```

```bash
$PY tools/kb_rollback.py --profile "$PROFILE" --to 2 --yes
```

- **Good result:** the answer comes from `index v4` and names no document of the drill. At the end version 2 is live.
- **Then:** the session writes all tables with `python -m tools.results`, runs the checks and commits. The index of v4 stays until
  the next release deletes it.

## Step 9: Clean-up

Only after Briefs 15 and 14, and only when all records are committed: what is only in the bucket is lost. Do it as part of
steps 19 and 20 of the runbook of Brief 11: first the workflows off, then the commands in the [README](../README.md#cleanup).

## If you want the releases in the lake

Brief 11 loads the manifests with its own tool: "The index versions of Brief 13" in `../brief-11/docs/runbook-owner.md`. Do it
after step 5 or later, and before step 9. This brief does not need it.
