# Runbook for the owner: from the first deployment to the teardown

**As of 2026-12-23, evening.** Brief 11 is still building the bootstrap, the dbt project, the workflows and the teardown.
Check its pages before each step that names it.

State on 2026-12-23: **nothing below has been done.** Every command was compared with the code that reads its
arguments, except where the text says otherwise. No command has run live. Where a time or a cost is given, its source is
named. All others are unknown.

| Step | What | Can it start today? |
|---|---|---|
| 0 | Open points and the computer | yes |
| 1 | Probe | yes |
| 2 | Roles through the shared bootstrap | when Brief 11 says that its bootstrap is ready |
| 3 | The stack `14-serve` | no: needs `terraform.yml`, the bootstrap and `11-lake` |
| 4 | The first release of the serving tables | no: needs the dbt project and `dbt-deploy.yml` |
| 5 | Switch on | after 4 |
| 6 | Decision matrix in `LOG_ONLY` | after 5 |
| 7 | `ENFORCE`, and the matrix again | after 6 |
| 8 | Six layer attempts | after 7 and open point 1 |
| 9 | 40 questions and gold results | the texts yes; the gold results after 4 |
| 10 | One question to the agent | after 7 and 9 |
| 11 | Live evaluation | after 10 |
| 12 | Scoreboard and gate | after 11 |
| 13 | Switch off | after 12 |
| 14 | Teardown | last |

## How to read it

- The commands are for WSL bash, in `/mnt/c/pokusy/project51/brief-14`, unless a step says otherwise. Windows programs
  end in `.exe`.
- `<...>` is a placeholder. `<your profile>` is a profile of yours with the rights the step names. `rl-data-agent` and
  `rl-data-eval` are the names the tools use for the profiles of those two roles; `default` is `claude-ro`.
- A profile belongs to one command only. Never `export` it (`../CLAUDE.md`).
- `<gateway URL>` holds the gateway's ID. Do not commit it.
- The live tools mask what they print and save. Still look at every file before a commit, and let
  `public-repo-security` check it.
- The Free plan of the account ends on 2027-05-09 (`../reference-data-stack.md`, section 6).

## 0. Open points and the computer

**Decide first**

1. **The volume of `srv_tool_calls`** (PLAN.md, section 12). Without it step 8 cannot pass: attempt 5 needs a query that
   reaches 100 MB. By the offline measurement one million rows scan about 7.5 MB, 20 million about 151 MB.
2. **Held-out questions in the public repository** (PLAN.md, section 14). The gate needs both question files and all
   recordings in Git.
3. **Who invokes `rl-data-fn-boundary`.** Step 8 needs a profile with `lambda:InvokeFunction` on it. No role of this
   brief has that right.
4. **Who computes the gold results,** and in which workgroup (step 9). No role of this brief may query `rl_serve`
   outside its function.

**The profiles.** `rl-data-agent` and `rl-data-eval` have to exist in your AWS configuration after step 2. Only you
write them. The roles trust "the owner's read-only identities" (`bootstrap/roles.yaml`).

**The Python environment for the live steps.** `requirements-agent.txt` was made for Windows: it pins `pywin32` without
a platform condition, so an installation inside WSL is expected to fail. Use the Windows Python. Do not put these
packages into the environment of the offline checks: those stop when they find boto3.

```bash
py.exe -3.12 -m venv build/agent-venv
PY=build/agent-venv/Scripts/python.exe
$PY -m pip install --require-hashes --no-deps -r requirements-agent.txt
$PY -m tools.policy_matrix --dry-run
```

- **Expected:** the last command prints 38 rows and calls no AWS service. The folder `build/` is not in Git.
- **If not:** a missing hash or package means that `requirements-agent.txt` is out of date. Its header in
  `requirements-agent.in` has the command that makes it again.
- `PY` is a plain shell variable. Set it again in every new terminal.

## 1. Probe

- **Before:** nothing.
- **Command:** the shared probe of Brief 11, `../brief-11/tools/probe_data.py`. **Its options are not written here and
  were not checked:** Claude sessions may not touch that tool. Read its header first.
- **What it asks for this brief:** the nine calls of [probe.yaml](../probe.yaml). Eight only read. One sends a sentence
  to the model.
- **Cost:** a few tokens, "far below one cent" (`probe.yaml`). The probe's own create-and-delete tests: under 0.01 USD
  (`../reference-data-stack.md`, 5.5). **Time:** unknown.
- **Expected:** `agentcore-gateways` and `agentcore-policy-engines` answer, and neither lists `rl-data-tools` or
  `rl_data_tools`. `model-answers` returns text. The names `rl-data-agent`, `rl_serve`, `rl-data-agent-budget` and
  `/rl/data/...` are free.
- **If not:** AgentCore does not answer: stop. Steps 2 to 13 make no sense, and you decide what to do (PLAN.md, U1). The
  model is refused: steps 2 to 8 still work, 10 and 11 do not.
- A good answer does not show that a gateway can be **created** on this plan. Only step 3 does.

## 2. Roles

- **Before:** step 1. Brief 11 says that `brief-11/bootstrap/` is ready. **It is being built.**
- **Offline check first**, in the environment of the offline checks (any Python 3.12 with `requirements-ci.txt`):

  ```bash
  python -m bootstrap.render --check
  ```
- **Command for the deployment:** the one that Brief 11 writes for its bootstrap. There is none yet.
- **What has to be in its plan** ([bootstrap/policies/README.md](../bootstrap/policies/README.md)):
  - the roles `rl-data-agent`, `rl-data-eval`, `rl-data-tool-metric`, `rl-data-gateway`;
  - the additions to `rl-data-ci-apply`, `rl-data-ci-plan` and `rl-data-ci-dbt`;
  - from Brief 11's own part: `iam:PassRole` for two roles, the two log resource policies for `rl-data-tools`,
    `s3:ListBucket` on the lake bucket without a prefix condition, the state key, and the base rights of dbt.
- **Expected:** four new roles under `/rl/data/`, and the policies equal the golden files in `bootstrap/tests/golden/`.
- **Time and cost:** no file states them.
- **If not:** a missing right shows as `AccessDenied` in step 3 or 4. Add the one action that is named, never a
  wildcard, and deploy the bootstrap again.

## 3. The stack `14-serve`

- **Before:** step 2, and `11-lake` is deployed. Without the lake bucket the plan stops. `12-ingest` is not read by this
  stack, but step 4 needs it.
- **How:** through a pull request and the shared `terraform.yml`, approved by you in the environment `data`. **The
  workflow does not exist yet**, so there is no command for the deployment.
- **What the workflow runs before the plan and again before the deployment:**

  ```bash
  python -m tools.package_lambda metric boundary --download
  ```
- **Look at in the plan:** `policy_mode` is `LOG_ONLY`. Nothing is destroyed. No IAM role is created. No account ID is
  readable in the comment.
- **Expected:** both jobs print the same `source_code_hash` for each zip. A second plan is empty. The switch is `false`.
- **Get the endpoint** for the later steps:

  ```bash
  aws.exe bedrock-agentcore-control list-gateways --region eu-north-1 --query "items[?name=='rl-data-tools'].gatewayId" --output text
  aws.exe bedrock-agentcore-control get-gateway --region eu-north-1 --gateway-identifier <gateway ID> --query gatewayUrl --output text
  ```
- **Cost:** nothing runs all the time ([infra/14-serve/README.md](../infra/14-serve/README.md)). **Time:** unknown.
- **If not:**

  | What you see | What to do |
  |---|---|
  | "The function package is missing" | run the packaging command first |
  | the saved plan does not apply | compare the hashes of the two jobs |
  | the target is refused because of `filters` | decision D4 (PLAN.md): `filters` becomes a list of texts. That is a code change |
  | a policy is refused by the analyzer | the text names the policy. Change the template, render, new pull request |
  | the gateway cannot be created on this plan | stop, as in step 1 |

## 4. The first release of the serving tables

- **Before:** step 3. The dbt project of Brief 11 holds the models from
  [handover/brief-11/dbt/](../handover/brief-11/dbt/README.md). The migrations of Brief 12 have run and
  batches are loaded.
- **How:** the shared `dbt-deploy.yml`, approved by you in the environment `data`. **Neither the dbt project nor the
  workflow exists yet.** The role `rl-data-ci-dbt` can be used by that workflow only, so there is no way to do this from
  your computer with that role.
- **The steps of the workflow**, in this order:

  | # | Command | Where |
  |---|---|---|
  | 1 | `python -m tools.serve_release begin` | `brief-14/` |
  | 2 | `dbt build` with the options of Brief 11, without unit tests (`--exclude-resource-type unit_test`) | the dbt project |
  | 3 | **the first time only:** the same build again | the dbt project |
  | 4 | the step of Brief 11 that writes `rl_ops.ops_releases` | the dbt project |
  | 5 | `python -m tools.serve_release finish --release-id <release_id of rl_ops.ops_releases>` | `brief-14/` |

- **Why twice:** only the second build replaces existing tables, and that is the part nobody has seen. If the workflow
  can build only once, run the whole workflow twice and use the second release.
- **Expected:** `begin` waits 40 seconds, then both steps print `wrote /rl/data/serve/release: ...`. The second one
  names the release and one snapshot for each of the five tables. Look at it with:

  ```bash
  aws.exe ssm get-parameter --name /rl/data/serve/release --region eu-north-1 --query Parameter.Value --output text
  ```
- **Write down the release ID.** Step 9 needs it.
- **Time:** 40 seconds for `begin`, at most 60 seconds for the query of `finish` (`tools/serve_release.py`). The build:
  unknown. **Cost:** no file states it.
- **If not:**
  - The build failed: do **not** run `finish`. The tool stays closed (`release_unknown`) until the next good build.
  - `finish` prints `FAILED: ...`: nothing was written. The text names the table or the missing right.
  - The second build failed half way: a table can be missing. Build again.
- **From here to the end of step 12 no new release.** A new release makes the gold results and the recordings useless.
  Also keep `VACUUM` away from `rl_serve` (`../reference-data-stack.md`).

## 5. Switch on

- **Before:** step 4.
- **Command** (the form that `../brief-15/docs/runbook.md` uses):

  ```bash
  aws.exe ssm put-parameter --name /rl/data/agent/enabled --value true --overwrite --region eu-north-1 --profile <your profile>
  aws.exe ssm get-parameter --name /rl/data/agent/enabled --region eu-north-1 --query Parameter.Value --output text
  ```
- **Expected:** the second command prints `true`. The function follows within 10 seconds.
- **Until step 7 is done, `rl-data-agent` can also read the two internal metrics.** The gateway is in `LOG_ONLY`.
- **If not:** the parameter takes only `true` or `false`.

## 6. Decision matrix in `LOG_ONLY`

- **Before:** step 5. Nobody else uses the gateway: calls and log entries are matched by their order.
- **Commands**, one after the other, with at least 10 seconds between them:

  ```bash
  $PY -m tools.policy_matrix --dry-run --mode LOG_ONLY
  $PY -m tools.policy_matrix --profile rl-data-agent --save
  $PY -m tools.policy_matrix --profile rl-data-eval --save
  $PY -m tools.policy_matrix --profile default --save
  ```

  The tool finds the endpoint and the mode by itself, with the profile `default`. That profile needs to read the gateway
  and to query its log group.
- **Expected:** exit code 0 each time, and these counts:

  | Profile | Rows |
  |---|---|
  | `rl-data-agent` | 27 of 27 |
  | `rl-data-eval` | 7 of 7 |
  | `default` (`claude-ro`) | 2 of 2 |

  The other two of the 38 rows are for roles that only AWS services can use. They stay offline.
- **Cost:** about 0.00016 USD per query (`infra/14-serve/README.md`), so less than one cent. **Time:** up to 150 seconds
  of waiting for the log per run, plus the calls.
- **If not:**

  | What you see | What to do |
  |---|---|
  | "The switch ... is off" | step 5 |
  | "... calls, ... policy events in the log" | somebody else called, or the log is late. Wait a minute, run again |
  | row 24 differs | the gateway refuses an undeclared filter itself. Then the row's layer in the matrix changes to `schema` |
  | rows 28 to 30 differ | the refusal of a missing argument has another text than in Briefs 6 and 7 |
  | row 37 fails | Athena does not accept the median of the compiler |
  | another row differs | do not go to step 7. Find the reason |

  Each `--save` writes a file of its own, with the UTC time in the name. Keep a failed run too.

## 7. `ENFORCE`, and the matrix again

- **Before:** the three runs of step 6 passed.
- **How:** a pull request that changes the default of `policy_mode` in `infra/14-serve/variables.tf` to `ENFORCE`, and
  the test in `infra/14-serve/tests/policies.tftest.hcl` that expects `LOG_ONLY`. Then the shared `terraform.yml` with
  your approval. The plan must change the gateway and nothing else.
- **It never goes back** (PLAN.md, U10). `LOG_ONLY` would open the internal metrics again, also for Brief 15.
- **Then:** the three `--save` commands of step 6 again. To see the expectations first:

  ```bash
  $PY -m tools.policy_matrix --dry-run --mode ENFORCE
  ```
- **Expected:** 27, 7 and 2 rows again. The saved files now start with `enforce-`. Row 11, an internal metric asked for
  by `rl-data-agent`, is `denied:policy`.
- **Cost and time:** as in step 6; refused rows run no query.
- **If not:** a call that has to be refused and is not: set the switch to `false` (step 13) and stop.

## 8. Six layer attempts

- **Before:** step 7, the switch on, and open points 1 and 3 decided. The large table has its volume.
- **Command:**

  ```bash
  $PY -m tools.layers --profile rl-data-agent --invoke-profile <your profile> --endpoint <gateway URL> --save
  ```
- **Expected:** a table with six times `yes`, `"stopped_by_the_expected_layer": "6 of 6"`,
  `"tool_role_attempts_refused": "5 of 5"`, and exit code 0. The file is in `results/data-agent/layers/`.
- **Cost:** attempt 6 runs 20 real queries, about 0.003 USD by the price per call in `infra/14-serve/README.md`. The
  cancelled query is about 0.0005 USD. **Time:** unknown.
- **If not:**

  | What you see | What to do |
  |---|---|
  | attempts 1 and 2 `no` | the gateway is not in `ENFORCE` |
  | attempt 5 `no`, code `SUCCEEDED` | the table is too small: open point 1 |
  | attempt 5 `no`, code `CANCELLED` or `FAILED` | read `detail`. Perhaps Athena words the scan limit differently. `gateway/functions/metric/athena.py` looks for the same words |
  | attempt 6 `no` | one of the 20 queries failed, or the day budget is used up |
  | `put_under_serve` was allowed | the boundary is broken. Switch off, delete the object `serve/boundary-check`, correct the role |
  | `FAILED: no endpoint` | `--endpoint` is missing |

  As in step 6, each `--save` writes a file of its own.

## 9. The questions and the gold results

- **Before:** step 4 for the gold results. **Do this before the first agent run, so before step 10.** Only you write
  these files. No Claude session opens the held-out file.
- **Files**, in the format of [questions.example.yaml](../evals/data_qa/questions.example.yaml):

  | File | Content |
  |---|---|
  | `evals/data_qa/questions.yaml` | 30 questions |
  | `evals/data_qa/questions.heldout.yaml` | 10 questions, with all three categories among them |
  | `evals/data_qa/gold/q<number>.sql` | the reviewed query of each answerable question; `q<number>a.sql`, `q<number>b.sql` for the readings of an ambiguous one |

- **The counts:** 24 answerable (8 `single_metric`, 8 `dimension_filter`, 8 `time_or_comparison`), 8 to refuse with every
  kind at least once, 8 ambiguous with two to four readings. IDs `q001` to `q040` without a gap.
- **The release:** both files name the ID from step 4 and the same `as_of`, the day the questions are asked on.
- **Gold results: there is no tool.** The planned `gold.py` was not built. Run each reviewed query yourself
  in the Athena console and type the rows into the question file. As long as no new release was built, the current
  tables are the pinned release.
- **Do not take the gold rows from `query_metric`.** They have to be a second, independent reading.
- **Held-out queries lie in `gold/heldout/`**, apart from the others; the validator accepts no other place. Whoever
  works on the prompt or the templates has to stay away from them too.
- **Check**, no AWS:

  ```bash
  $PY -m evals.data_qa.questions --partial
  $PY -m evals.data_qa.questions
  $PY -m evals.data_qa.config_hash --inputs
  ```
- **Expected:** the second command prints the release and `40 questions`. The last one prints `cfg-` and 12 characters.
- **Time:** no file states it. **Cost:** each gold query is billed for at least 10 MB, 0.00005 USD.
- **If not:** the message names the question and the rule. For a held-out question it never shows the content.
- **From now on the gate fails** until step 12 is complete, because questions without recordings are a failure. Commit
  the questions now, but bring questions, recordings, results and README to `main` in one pull request.

## 10. One question to the agent

- **Before:** steps 7 and 9, and the switch on.
- **Command:**

  ```bash
  $PY -m agent.ask "How many drills were detected within the limit last week?" --profile rl-data-agent --endpoint <gateway URL>
  ```
- **Expected:** a sentence, `status answered`, the rows, and the lines `evidence ev:athena:...`, `release ...` with the
  ID of step 4, and `bytes scanned ...`. Exit code 0. In the log group of the gateway,
  `/aws/vendedlogs/bedrock-agentcore/gateway/APPLICATION_LOGS/rl-data-tools`, every call has the caller `rl-data-agent`.
  That is the first acceptance check: save it, masked.
- **Cost:** at most 40,000 tokens (`agent/model.yaml`), about 0.01 USD at the highest price in
  `evals/data_qa/pricing.json`. **Time:** at least 6.5 seconds between two model calls, at most 8 calls.
- **If not:**

  | What you see | What to do |
  |---|---|
  | `agent disabled` | step 5 |
  | the sentence says the data could not be read | `--json` shows the tool's error; `release_unknown` means step 4 |
  | `no answer: ...` | the run ended without a report. It is a finding, not a fault of the setup, unless it says `gateway` |
  | `failed: ...` | the profile, the endpoint or the access to the model |

## 11. Live evaluation

- **Before:** step 10. The gateway is in `ENFORCE`. The files of `evals/data_qa/config_inputs.yaml` are final and
  committed: a change of any of them makes all recordings useless.
- **Look first**, no AWS:

  ```bash
  $PY -m evals.data_qa.run --plan
  ```
- **Command, and the command to go on after a stop:**

  ```bash
  $PY -m evals.data_qa.run --live --profile rl-data-agent --endpoint <gateway URL>
  $PY -m evals.data_qa.run --live --resume --profile rl-data-agent --endpoint <gateway URL>
  ```
- **What it does:** 40 questions, 3 arms, 3 trials, 360 runs, one after the other. Before the first run it checks the
  release and sends the canary, which has to be refused by the policy.
- **Time:** 78 to 104 minutes when no template matches, about 3.5 hours at the ceiling (`evals/data_qa/run.py`, by
  arithmetic, not measured). Plan an evening. Let nothing else call the model meanwhile.
- **Cost:** Athena, Lambda and gateway about 0.16 USD for about 1,000 queries (`infra/14-serve/README.md`). The model:
  no file states a total. By arithmetic from `agent/model.yaml` and `pricing.json`, 240 agent runs of at most about
  40,000 tokens stay near or below 2.50 USD.
- **Expected:** one line per run, `[n/360] arm ...`. A held-out question shows its ID and `recorded` only. At the end the
  scoreboard and the name of the results file.
- **If not:**

  | What you see | What to do |
  |---|---|
  | `not started: the gateway serves the release ...` | a new release was built. The gold results have to be made again for it |
  | `not started: the canary ...` | the gateway is not in `ENFORCE`, or the profile is another role |
  | `not started: ... recordings ... exist` | add `--resume` |
  | `stopped: ...` | read the reason, correct it, then `--resume`. Finished runs are kept |
  | `stopped: ... day budget ...` | go on the next day in UTC: 2,000 queries per day for everybody |
  | `recordings of ...` | delete the one file that is named, then `--resume`. Never edit a recording |

- **The session of a role ends after at most one hour.** Whether the tools renew it by themselves during a longer run
  was not checked. If not, the run stops; sign in again and use `--resume`.
- **Do not repeat a run because its answer was wrong.** A wrong answer is a result.

## 12. Scoreboard and gate

- **Before:** step 11 ended with the scoreboard.
- **Commands**, no AWS:

  ```bash
  $PY -m evals.data_qa.run --replay
  $PY -m evals.data_qa.scoreboard --write
  $PY -m evals.data_qa.gate
  ```

  The last one is what CI runs through `bash ci/data_qa_gate.sh`. That script stops when it finds boto3 or an `AWS_*`
  variable, so it does not work with the environment of step 0.
- **Expected:** `PASS` for `inputs`, `recordings`, `replay`, `results` and `readme`, then
  `data_qa gate: passed.` The table stands in `README.md`, with the held-out questions apart.
- **Commit together:** both question files, `gold/`, `evals/data_qa/recordings/`, `evals/data_qa/results/` and
  `README.md`, after `public-repo-security`.
- **Make it a required check:** the jobs for this brief belong to the shared `ci.yml` of Brief 11, **which does not exist
  yet**. The required check will be its summary job `ci` (`../docs/lab-settings.md`).
- **Time and cost:** no model and no AWS; the time is unknown.
- **If not:** the line names the rule and the command that repairs it. `recordings`: an input of the hash changed, back
  to step 11. `replay`: code outside the hash changed what comes out.
- `NOT EVALUATED` means that the gate checked nothing. After step 9 it must not appear.

## 13. Switch off

- **When:** after step 12, and at any time when something looks wrong. It stops the tools of Brief 15 too.
- **Commands:**

  ```bash
  aws.exe ssm put-parameter --name /rl/data/agent/enabled --value false --overwrite --region eu-north-1 --profile <your profile>
  aws.exe ssm get-parameter --name /rl/data/agent/enabled --region eu-north-1 --query Parameter.Value --output text
  ```
- **Prove it**, after 10 seconds:

  ```bash
  $PY -m agent.ask "How many drills were run last week?" --profile rl-data-agent --endpoint <gateway URL>
  ```
- **Expected:** `false`, then `agent disabled` with exit code 1. That is an acceptance check: save the output.
- **Cost:** one model call.
- **If not:** if a tool still answers, check the name and the Region of the parameter.

## 14. Teardown

- **Before:** the results are on `main`. The stack `15-triage` is gone, because its target hangs on this gateway.
  `11-lake` still exists.
- **Order:** the tables of `rl_serve` and the files under `serve/` go before this stack (`brief-11/PLAN.md`, 10.2,
  row 2). If the database goes first, Glue forgets the tables and their files stay in the bucket.
- **Tools:** Brief 11 is building `tools/teardown.py` and `tools/empty_buckets.py`. Read what they do before you use them
  for steps 2 and 3; this page was written before they existed.

| # | Step | Command | Expected |
|---|---|---|---|
| 1 | Switch off | step 13 | `false` |
| 2 | Drop the five tables of `rl_serve` | Brief 11's teardown, or by hand, in the Athena console: `DROP TABLE` for `srv_data_drills`, `srv_drill_runs`, `srv_gate_summary`, `srv_ingest_lag`, `srv_tool_calls` | the database has no table |
| 3 | Empty `serve/` in the lake bucket | Brief 11's teardown. Do not empty the whole bucket while the lake is still needed | nothing under `serve/`, old versions included |
| 4 | Destroy `14-serve` | below | nothing of the stack is left |
| 5 | Remove the roles of this brief | with the bootstrap of Brief 11 | no role of this brief under `/rl/data/` |

**Step 4.** The planned `terraform.yml` has no job that destroys, so this runs on your computer. Fill in `backend.hcl` from
`backend.hcl.example`; it is not committed. The two zips must be there, because the variables check for them:

```bash
$PY -m tools.package_lambda metric boundary --download
cd infra/14-serve
WSLENV=AWS_PROFILE AWS_PROFILE=<your profile> terraform.exe init -backend-config=backend.hcl
WSLENV=AWS_PROFILE AWS_PROFILE=<your profile> terraform.exe destroy
```

- **Read the plan before you confirm.** It must name only what the table in `infra/14-serve/README.md` lists. This
  deletes for good the query history of the workgroup, the budget and both parameter values.
- **Time and cost:** no file states them.
- **If not:**
  - The gateway cannot be deleted because of a target: the stack of Brief 15 is still there.
  - `DeleteWorkloadIdentity` is refused: the profile needs that right. Whether it is needed at all is not known yet.
  - The state is locked: find out who holds the lock before you touch it.
- **Afterwards:** `12-ingest` and `11-lake` may go. The recordings, the results and the saved evidence stay in Git.

## What this runbook does not cover

- The SHOULD parts: arm F, row-value injection, Lake Formation (`infra/14-governance/`) and the service level page. They
  were being written while this text was.
- The options of the shared probe, and every command that Brief 11 still has to write.
