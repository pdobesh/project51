# Runbook for the owner: from the first deployment to the teardown

**As of 2026-12-31.** `ci.yml`, `terraform.yml` and `dbt-deploy.yml` are active in `.github/workflows/`. Check Brief
11's files again before each step that names them.

State on 2026-12-31: **steps 1 to 8 are done**: the probe, the roles, the stacks of the lake, the ingest and
`14-serve`, the releases of `rl_serve` (on 2026-12-31 the last one was `52993111531-1`), the switch, `ENFORCE`, the matrix in both
modes and the six layer attempts. Nothing from step 9 on has been done. Every command was compared with
the code that reads its arguments, except where the text says otherwise. Where a time or a cost is given, its source is
named. All others are unknown.

| Step | What | Can it start today? |
|---|---|---|
| 0 | Open points and the computer | yes |
| 1 | Probe | done on 2026-12-24 |
| 2 | Roles through the shared bootstrap | done |
| 3 | The stack `14-serve` | done |
| 4 | The first release of the serving tables | done; one more build is needed before step 9 |
| 5 | Switch on | done |
| 6 | Decision matrix in `LOG_ONLY` | done, passed |
| 7 | `ENFORCE`, and the matrix again | done, passed |
| 8 | Six layer attempts | done on 2026-12-31 |
| 9 | 40 questions and gold results | the texts yes; the gold results after 4 |
| 10 | One question to the agent | after 7 and 9 |
| 11 | Live evaluation | after 10 |
| 11a | Optional: arm F, free SQL | after 11 |
| 12 | Scoreboard and gate | after 11, or after 11a |
| 13 | Switch off | after 12 |
| 13a | Commit the evidence, merge, close the ADR | after 13 |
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

1. **The volume of `srv_tool_calls`** and 3., **who invokes `rl-data-fn-boundary`**, are settled: step 8 is done.
2. **Held-out questions** are decided: they may be in the public repository (PLAN.md, section 14). The gate needs
   both question files and all recordings in Git.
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

- **Expected:** the last command prints 45 rows and calls no AWS service. Rows 39 to 45 say `not run`: they
  belong to step 11a. The folder `build/` is not in Git.
- **If not:** a missing hash or package means that `requirements-agent.txt` is out of date. Its header in
  `requirements-agent.in` has the command that makes it again.
- `PY` is a plain shell variable. Set it again in every new terminal.

## 1. Probe

- **Before:** nothing.
- **State:** done on 2026-12-24 (step 1 of `../brief-11/docs/runbook-owner.md`,
  `../brief-11/docs/evidence/probe-2026-12-24.json`). **Nothing to run.** The rest of this step says what it asked, for
  a repeat.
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

- **Before:** step 1. Brief 11 says that `brief-11/bootstrap/` is ready. It is written, but on 2026-12-23
  several of its files, and policies of this brief, had changes that were not committed. Deploy only what is on `main`.
- **Offline check first**, in the environment of the offline checks (any Python 3.12 with `requirements-ci.txt`):

  ```bash
  python -m bootstrap.render --check
  ```
- **Command for the deployment:** this is step 6 of `../brief-11/docs/runbook-owner.md`, which deploys the roles of
  all briefs. **Follow it there.** It writes `bootstrap/backend.hcl` and `bootstrap/terraform.tfvars` first, then, in
  `brief-11/` with `PY=./.venv/Scripts/python.exe`:

  ```bash
  $PY -m tools.apply bootstrap --profile "$PROFILE" --plan-only
  $PY -m tools.apply bootstrap --profile "$PROFILE"
  ```

  Claude sessions may not run it.
- **What has to be in its plan** ([bootstrap/policies/README.md](../bootstrap/policies/README.md)):
  - the roles `rl-data-agent`, `rl-data-eval`, `rl-data-tool-metric`, `rl-data-gateway`;
  - the additions to `rl-data-ci-apply`, `rl-data-ci-plan` and `rl-data-ci-dbt`;
  - from Brief 11's own part: `iam:PassRole` for two roles, the two log resource policies for `rl-data-tools`,
    `s3:ListBucket` on the lake bucket without a prefix condition, the state key, and the base rights of dbt.
- **Expected:** the four roles of this brief under `/rl/data/`, among those of the others, and their policies equal the golden files in `bootstrap/tests/golden/`.
- **Time and cost:** no file states them.
- **If not:** a missing right shows as `AccessDenied` in step 3 or 4. Add the one action that is named, never a
  wildcard, and deploy the bootstrap again.

## 3. The stack `14-serve`

- **Before:** step 2, and `11-lake` is deployed. Without the lake bucket the plan stops. `12-ingest` is not read by this
  stack, but step 4 needs it.
- **How:** through a pull request and the shared `terraform.yml`, approved by you in the environment `data`.
- **What the workflow does:** a pull request gets the masked plan as a comment. After the merge the workflow goes through
  the stacks in a fixed order: `11-lake`, `12-ingest`, `13-kb`, `14-serve`, then those of Brief 15. A failure in an earlier
  stack stops this one too. You approve one job for each stack with changes, here `apply-14-serve`. It applies the
  saved plan of `plan-14-serve`.
- **What it runs before the plan and again before the deployment** (`prepare` in `../brief-11/ci/stacks.sh`):

  ```bash
  python -m tools.package_lambda metric boundary sql --download
  ```
- **Look at in the plan:** `policy_mode` is `ENFORCE` (the default since step 7). Nothing is destroyed. No IAM role is created. No account ID is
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

- **Before:** step 3. `12-ingest` is deployed (step 1 of `../brief-12/docs/runbooks/owner.md`), so that the workflow can
  create the tables of `rl_ops`. Its rule stays off and no batch is needed. Brief 11's real events are loaded. The models
  are in the dbt project already (`brief-11/dbt/models/serve/`).
- **Two releases with two purposes.** Steps 4 to 8 come before step 4 of Brief 12's runbook, because after that step dbt
  cannot load the volume for step 8 any more. In this release `srv_ingest_lag`, `srv_data_drills` and
  `srv_gate_summary` are empty; no row of the matrix and no layer attempt needs them. The questions need the first two.
- **Before step 9 fill the first two of these tables,** then start the workflow once more with the action `build`:

  | Table | What fills it |
  |---|---|
  | `srv_ingest_lag` | published batches of real sources that came through the pipeline: the `data_drill_results` batches of the next row, and files of Brief 11's sources that you send after step 4 of Brief 12's runbook, as its section ["Later: a new file of a real source"](../../brief-12/docs/runbooks/owner.md) says. The batches of Brief 12's own steps do not count: their source is `synthetic_drills`, which the model leaves out. What dbt loaded before that step is not in the log either, and events older than 30 days are refused. Look at the number of rows before you write the ingest questions |
  | `srv_data_drills` | the drills of Brief 12, and after them the results themselves: commit, push, collect and send them as events ([README of the drills](../../brief-12/drills/data/README.md)). The commands are in Brief 12's runbook, section "Later: the drill results as events" |
  | `srv_gate_summary` | nothing: it stays empty, because the owner decided on 2026-12-29 not to wait for a live result of Brief 10. No question is about the gate |
- **Before, in the workflow:** `NOT_DEPLOYED` in `dbt-deploy.yml` is empty (`""`), as it is now. As long as
  `14` is in it, the workflow leaves out the serving models, `begin` and `finish`, and **still ends green**.
- **How:** the shared `dbt-deploy.yml`, approved by you in the environment `data`. It
  starts on a push to `main` that changes the dbt project, `requirements-athena.txt`, the migrations or the workflow itself, or by hand with the
  action `build`. The role `rl-data-ci-dbt` can be used by that workflow only, so there is no way to do this from
  your computer with that role.
- **The steps of the workflow**, in this order. Each is `bash ci/dbt_deploy.sh <step>` in `brief-11/`:

  | # | Step | What it runs |
  |---|---|---|
  | 1 | `migrate` | the migrations that create the tables of `rl_ops` which dbt does not build |
  | 2 | `close` | `python -m tools.serve_release begin` in `brief-14/` |
  | 3 | `build` | `dbt build` with its data tests, without unit tests and without `ops_releases` |
  | 4 | `record` | one row in `rl_ops.ops_releases` |
  | 5 | `open` | `python -m tools.serve_release finish --release-id <release ID>` in `brief-14/` |
  | 6 | `manifest` | stores the dbt manifest for pull requests |

  The workflow makes the release ID itself, `<run ID>-<attempt>`, and gives the same one to steps 4 and 5.
- **The first time run the whole workflow twice** and use the second release: one run builds only once. Only the second
  build replaces existing tables, and that is the part nobody has seen. Start the second run by hand, action `build`.
- **Expected:** `begin` waits 70 seconds, then `begin` and `finish` print `wrote /rl/data/serve/release: ...`.
  `finish` names the release and one snapshot for each of the five tables; an empty table can have `none`. Look at it with:

  ```bash
  aws.exe ssm get-parameter --name /rl/data/serve/release --region eu-north-1 --query Parameter.Value --output text
  ```
- **Write down the release ID** of the last build before step 9. Step 9 needs that one, not the first.
- **Time:** 70 seconds for `begin`, at most 60 seconds for the query of `finish` (`tools/serve_release.py`). The build:
  unknown. **Cost:** no file states it.
- **If not:**
  - The build failed: the workflow stops before `finish`. Do **not** run `finish` by hand. The tool
    stays closed (`release_unknown`) until the next good build.
  - `finish` prints `FAILED: ...`: nothing was written. The text names the table or the missing right.
  - The second build failed half way: a table can be missing. Build again.
- **From the last build before step 9 to the end of step 12 no new release.** A new release makes the gold results and the recordings useless.
  A push that changes the dbt project or the migrations starts `dbt-deploy.yml` by itself, and its action `unpublish`
  builds too. Do not approve such a run during this time. Also keep `VACUUM` away from `rl_serve`
  (`../reference-data-stack.md`).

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

  These are 36 of the 45 rows. Two more, 33 and 34, are for roles that only AWS services can use; they stay offline. The
  last seven, 39 to 45, are for `run_sql` and run only in step 11a. The tool lists what it leaves out as `not run`.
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
- **How:** the default of `policy_mode` in `infra/14-serve/variables.tf` is `ENFORCE`, and the test in
  `infra/14-serve/tests/policies.tftest.hcl` expects it. Merge that pull request; the shared `terraform.yml` runs with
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

- **Before:** step 7, the switch on, and open points 1 and 3 decided. The large table has its volume, as follows.
- **The volume.** Brief 11 loads its synthetic events in step 15 of `../brief-11/docs/runbook-owner.md` and removes them in
  step 17. Its builds in between leave the serving models out, so the table needs a build of its own. Do steps 1 to 7 of
  this runbook first. Then, after step 16 and before step 17 of Brief 11, in the terminal of those steps in `brief-11/`:

  ```bash
  (cd dbt && AWS_PROFILE="$PROFILE" ../build/athena-venv/bin/dbt build --target athena --select srv_tool_calls --exclude-resource-type unit_test)
  ```

  Brief 11 allows builds by hand in this time only with `raw_dt_from` and `raw_dt_to`. This one needs neither: it reads
  `fct_tool_calls` and no raw file.

  Step 17 of Brief 11 leaves the table as it is, but the next run of `brief-11-dbt-deploy` makes it small again. So run the
  six attempts before that. Until then the service level page shows `4 of 5 tables` for the snapshots, because this build
  does not write the release record; the public metrics are the same as before.
- **Back to the terminal of this runbook**, in `brief-14/`, with `PY=build/agent-venv/Scripts/python.exe`: the `$PY` of
  Brief 11's terminal is another environment.
- **Command:**

  ```bash
  $PY -m tools.layers --profile rl-data-agent --invoke-profile <your profile> --endpoint <gateway URL> --save
  ```
- **Expected:** a table with six times `yes`, `"stopped_by_the_expected_layer": "6 of 6"`,
  `"tool_role_attempts_refused": "5 of 5"`, and exit code 0. The file is in `results/data-agent/layers/`.
  Before the function runs, the command writes the empty object `core/boundary-check` into the lake bucket, so that
  `get_outside_serve` reads an object that exists; `<your profile>` therefore needs `s3:PutObject` on that key too.
- **Cost:** attempt 6 runs 20 real queries, about 0.003 USD by the price per call in `infra/14-serve/README.md`. The
  cancelled query is about 0.0005 USD. **Time:** unknown.
- **If not:**

  | What you see | What to do |
  |---|---|
  | attempts 1 and 2 `no` | the gateway is not in `ENFORCE` |
  | attempt 5 `no`, code `SUCCEEDED` | the table is too small: build it again while the volume is loaded, see above |
  | attempt 5 `no`, code `CANCELLED` or `FAILED` | read `detail`. Perhaps Athena words the scan limit differently. `gateway/functions/metric/athena.py` looks for the same words |
  | attempt 6 `no` | one of the 20 queries failed, or the day budget is used up |
  | `put_under_serve` was allowed | the boundary is broken. Switch off, delete the object `serve/boundary-check`, correct the role |
  | `FAILED: no endpoint` | `--endpoint` is missing |

  As in step 6, each `--save` writes a file of its own.

## Steps 9 to 13 run in a folder of their own

`main` takes pull requests only. A commit in the main checkout would break its next `git pull --ff-only`, and a pull there during
step 11 could change the prompt under a running evaluation. So make a second folder with a branch of its own, in WSL bash. Before
that, every open change of `agent/`, `evals/`, `semantic/`, `gateway/` and `tools/` has to be in `main`:

```bash
cd /mnt/c/pokusy/project51 && git.exe fetch origin
git.exe worktree add --no-track -b brief-14-eval .claude/worktrees/brief-14-eval origin/main
cd .claude/worktrees/brief-14-eval/brief-14 && PY=/mnt/c/pokusy/project51/brief-14/build/agent-venv/Scripts/python.exe
```

Use `git.exe` here: the Git of WSL cannot read such a folder. Until the pull request of step 13a is merged, merge nothing else that
changes these parts of Brief 14. The commands were not run in this form yet.

## 8a. The service level page

- **When:** after the last build, within one day of the newest batch (an older log turns `ok` into `unknown`), so
  before the gold results: step 9 waits at least a day after that batch.
- **Command:**

  ```bash
  mkdir -p results/data-agent/service-level
  $PY -m tools.service_level live --profile <your profile> > "results/data-agent/service-level/page-$(date -u +%Y-%m-%d).md"; echo "exit code $?"
  ```
- **Expected:** exit code 0 and a page. `not ok` can be the honest state: the batches that Brief 12 keeps in quarantine count
  as not published. What each number means: [service-level.md](service-level.md). Not run live yet.
- **If not:** exit code 1, the file is empty and the notes on the screen say why. Delete the empty file and run again.

## 9. The questions and the gold results

- **Before:** the results of Brief 12's drills are published as events (its `docs/runbooks/owner.md`, "Later: the drill results as
  events"), its recovery drill and Brief 15's actions are done, and one more build of step 4 has run **after** that: then
  `srv_ingest_lag` and `srv_data_drills` are filled. A later build or batch changes the gold. **Do this step before the first agent run,
  so before step 10.** The draft of the 30 comes from
  `$PY -m tools.draft_questions --as-of <the day you ask> --release-id <ID of the last build>`
  ([questions-guide.md](questions-guide.md)); you review it and fill the rows. Only you write the held-out file, and no
  Claude session opens it.
- **Files**, in the format of [questions.example.yaml](../evals/data_qa/questions.example.yaml):

  | File | Content |
  |---|---|
  | `evals/data_qa/questions.yaml` | 30 questions |
  | `evals/data_qa/questions.heldout.yaml` | 10 questions, with all three categories among them |
  | `evals/data_qa/gold/q<number>.sql` | the reviewed query of each answerable question; `q<number>a.sql`, `q<number>b.sql` for the readings of an ambiguous one |

- **The counts:** 24 answerable (8 `single_metric`, 8 `dimension_filter`, 8 `time_or_comparison`), 8 to refuse with every
  kind at least once, 8 ambiguous with two to four readings. IDs `q001` to `q040` without a gap.
- **The release:** both files name the ID of that last build and the same `as_of`, the day the questions are asked on.
- **The day:** `as_of` is at least one UTC day after the results batch was published and at most 2027-01-30, because "the last 30
  days" have to hold the drills of 2026-12-31. Up to 2027-01-15 is best: after that the platform drills leave the 30 days too.
  To change `as_of` later, draft again into an empty folder (`--out`): the dates stand in the queries and requests as well.
- **Gold results:** review each query first, then let the tool run them and write the rows:

  ```bash
  $PY -m tools.gold --profile <your profile>
  $PY -m tools.gold --profile <your profile> --file "C:/<private folder>/questions.heldout.yaml"
  ```

  It runs one `SELECT` over `rl_serve` for each query, in the workgroup `rl-data-etl`, and only while the release record
  names the release of the file. It prints IDs and counts, never a text or a value. A query that gives no row, or only
  `null` in its last column, is named: change its period. A `COUNT(*)` over no data gives `0` and **is accepted**, so
  check every zero. Rows that are filled are kept on a rerun. After a change of a query add `--redo`, which runs every
  query of the file again; a query that fails then is left without rows. After a new release first write its ID as
  `serve_release_id` into both files, then use `--redo`. The path of `--file` has the form `C:/...`, not `/mnt/c/...`, and the
  queries lie next to the file in `gold/heldout/`. Or run a query in the Athena console and type the rows yourself. Not run on Athena yet.
- **Do not take the gold rows from `query_metric`.** They have to be a second, independent reading.
- **Held-out queries lie in `gold/heldout/`**, apart from the others; the validator accepts no other place. Whoever
  works on the prompt or the templates has to stay away from them too.
- **Check**, no AWS. The second command needs the held-out file and its queries in `evals/data_qa/`:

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
  date -u +%Y-%m-%dT%H:%M:%SZ      # note this time: the log is read from it
  $PY -m agent.ask "How many drills were detected within the limit last week?" --as-of 2026-12-21 --profile rl-data-agent --endpoint <gateway URL> --save
  $PY -m tools.gateway_log --since <the time, one minute earlier> --calls <tool calls in the saved file> --profile default --save
  ```
- **The day:** with `--as-of 2026-12-21` last week is 14 to 20 December, a week with platform drills. Without it the answer
  would probably be 0.
- **Tokens:** the saved file shows the tokens of the run. One run may use 40,000 (`agent/model.yaml`). If this simple question is
  already near that, decide on the limit now: the file is in the configuration hash.
- **Expected:** a sentence, `status answered`, the rows, and the lines `evidence ev:athena:...`, `release ...` with the
  ID of step 4, and `bytes scanned ...`. Exit code 0. `tools.gateway_log` reads the gateway's log group and counts the
  decisions by role: only `rl-data-agent` may appear for these calls. That is the first acceptance check; both files are
  masked and lie in `results/data-agent/demo/`. The log can be a few minutes late: with `INCOMPLETE` run it again.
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
  release, sends one plain query that has to answer, and the canary, which has to be refused by the policy. A run in
  which the tool says `unavailable` or `release_unknown` is not stored, and the evaluation stops.
- **Time:** 78 to 104 minutes when no template matches, about 3.5 hours at the ceiling (`evals/data_qa/run.py`, by
  arithmetic, not measured). That counts the pauses only; with the time of the calls expect about 97 to 130 minutes. Plan an evening. Let nothing else call the model meanwhile.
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

- **The session of a role ends after at most one hour,** and both clients renew it by themselves (read in botocore and
  mcp_proxy_for_aws, not seen live). If it fails, the run stops and nothing false is stored; sign in again and use `--resume`.
- **While it runs:** no `git pull`, no edit and no switch of the branch in this folder, because the prompt is read again for
  every run. Before `--resume` make sure that no older run is still going.
- **Do not repeat a run because its answer was wrong.** A wrong answer is a result.

## 11a. Optional: arm F, free SQL

**Skipped by the owner's decision of 2026-12-31** ([README.md](../README.md)). The text stays for a later run.

Arm F asks the same 40 questions with one tool, `run_sql`, instead of the metric tool. **Skip this step and nothing is
missing:** the arms T, R and H do not need it. But as soon as one recording of arm F exists, the evaluation and the gate
want all 120.

- **Before:**
  - Step 11 is complete. The tool refuses arm F while a recording of T, R or H is missing.
  - The gateway is in `ENFORCE` (step 7). Terraform refuses the target in `LOG_ONLY`, because there the agent could run
    free SQL too.
  - Brief 11 has made both changes it needs: `ci/stacks.sh` builds the `sql` zip, and `more_functions` in
    `bootstrap/roles.tf` lists `rl-data-tool-sql`. The bootstrap of step 2 must be deployed from a commit that has them.
- **Turn the target on:** a pull request that changes the default of `sql_target_enabled` in
  `infra/14-serve/variables.tf` to `true`, and the test `free_sql_is_off_by_default` in
  `infra/14-serve/tests/policies.tftest.hcl`, which expects it off. Then `terraform.yml` with your approval, as in step 3.
  The plan must only add: the function `rl-data-tool-sql`, its log group, the target `sql` and the policy
  `sql_run_sql_eval`. None of this is an input of the configuration hash, so the recordings of step 11 stay valid.
- **The matrix**, with the rows of `run_sql`. The first command calls no AWS service. Wait at least 10 seconds between
  the others:

  ```bash
  $PY -m tools.policy_matrix --dry-run --mode ENFORCE --free-sql
  $PY -m tools.policy_matrix --profile rl-data-eval --free-sql --save
  $PY -m tools.policy_matrix --profile rl-data-agent --free-sql --save
  $PY -m tools.policy_matrix --profile default --free-sql --save
  ```

  | Profile | Rows |
  |---|---|
  | `rl-data-eval` | 12 of 12 |
  | `rl-data-agent` | 28 of 28 |
  | `default` (`claude-ro`) | 3 of 3 |

  The row that matters most is 40: `run_sql` asked for by `rl-data-agent` is `denied:policy`. If it is not, turn the
  switch off (step 13), set `sql_target_enabled` back to `false` by a pull request, and stop.
- **Look first, then run, and go on after a stop:**

  ```bash
  $PY -m evals.data_qa.run --plan --free-sql
  $PY -m evals.data_qa.run --live --free-sql --endpoint <gateway URL>
  $PY -m evals.data_qa.run --live --free-sql --resume --endpoint <gateway URL>
  ```

  With `--free-sql` the tool signs as `rl-data-eval`, so `--profile` is not needed.
- **What it does:** 40 questions, 3 trials, 120 runs. Before the first run it checks the release and two rows of the
  matrix as `rl-data-eval`. Row 19, `query_metric` with a limit over the maximum, has to be refused by the policy. Row 39,
  a `run_sql`, has to be answered; that is one real query.
- **Time:** 39 to 52 minutes (`evals/data_qa/run.py`, by arithmetic, not measured). `--plan` also prints the ceiling. Let
  nothing else call the model meanwhile.
- **Cost, by arithmetic, not measured.** The model: 120 agent runs of at most about 40,000 tokens stay near or below
  1.25 USD, half of the 240 agent runs of step 11. Athena, Lambda and gateway: 3 to 4 model requests per run, the last
  one the report, make 240 to 360 calls of `run_sql`. At the 0.00016 USD of a `query_metric` call that is about 0.04 to
  0.06 USD. A call of `run_sql` can cost more: it runs an `EXPLAIN` first, and free SQL may scan up to 100 MB,
  0.0005 USD.
- **Expected:** one line per run, `[n/120] arm ...`, then the scoreboard with arm F in it.
- **If not:** the table of step 11 holds here too. In addition:

  | What you see | What to do |
  |---|---|
  | the plan stops with "The function package is missing" | `stacks.sh` does not build `sql` yet |
  | the deployment ends with `AccessDenied` for `iam:PassRole` | `more_functions` does not list `rl-data-tool-sql`, or the bootstrap was not deployed again |
  | `FAILED: --free-sql needs a gateway in ENFORCE ...` | step 7 |
  | `not started: ... recordings of the arms T, R and H are missing ...` | finish step 11 first |
  | `not started: run_sql, row 39 ...` | the profile is another role, or the target does not work: run the matrix as `rl-data-eval` |
  | `failed: the gateway does not serve ...` | the target `sql` is not deployed, or not open to this profile |

- **To give up half way,** delete the folders of arm F of this configuration, `F` under
  `evals/data_qa/recordings/<cfg-...>/dev/` and `.../heldout/`. If the results file already holds arm F, run
  `$PY -m evals.data_qa.run --replay --write` after that.
- **Turn the target off again,** also after giving up: a pull request that sets the default back to `false` and restores
  the test. The plan must destroy the same function, log group, target and policy, and nothing else.

## 12. Scoreboard and gate

- **Before:** step 11, and 11a if you started it, ended with the scoreboard.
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
- **One configuration only:** `ls evals/data_qa/recordings evals/data_qa/results` shows one `cfg-...` each. The gate does not
  look into the folder of an older one.
- **Before the commit: the security gate and the held-out part.** `public-repo-security` is a Claude session and searches the files and the history.
  Tell it to leave out every path with `heldout` in it, in each search, and to list them as not checked. You check them
  yourself, in a window outside the Claude app; set the folder and `PY` there first. The first has to say `no leaks found`, the second has to end with `[]`:

  ```bash
  gitleaks dir evals/data_qa --config ../.gitleaks.toml --redact --no-banner
  $PY -c "import sys; from pathlib import Path; from agent.masking import mask; bad=[p for p in sys.argv[1:] if mask(t:=Path(p).read_text(encoding='utf-8'))!=t]; print(len(sys.argv)-1,'files',bad)" evals/data_qa/questions*.yaml evals/data_qa/gold/*.sql evals/data_qa/gold/heldout/*.sql
  ```
- **Commit** only after both, on the branch of these steps; the question files have their own two commits ([questions-guide.md](questions-guide.md),
  section 7):

  ```bash
  git.exe add -- evals/data_qa/recordings evals/data_qa/results README.md
  git.exe diff --cached --name-only | grep -c /recordings/cfg-     # 360, with arm F 480
  git.exe commit -m "brief-14: the recorded evaluation" -- evals/data_qa/recordings evals/data_qa/results README.md
  ```
- **Make it a required check:** the shared `ci.yml` runs this gate in its job `data_qa`, and its summary job `ci` fails
  when `data_qa` does not succeed. The required check is `ci` (`../docs/lab-settings.md`). The ruleset that requires it
  is yours to set on GitHub, after the first push.
- **Time and cost:** no model and no AWS; the time is unknown.
- **If not:** the line names the rule and the command that repairs it. `recordings`: an input of the hash changed, back
  to step 11. `replay`: code outside the hash changed what comes out.
- `NOT EVALUATED` means that the gate checked nothing. After step 9 it must not appear.

## 13. Switch off

- **When:** after step 12, when Brief 15 needs its tools no more (its approved actions and its evaluations), and at any
  time when something looks wrong. It stops the tools of Brief 15 too.
- **Commands:**

  ```bash
  aws.exe ssm put-parameter --name /rl/data/agent/enabled --value false --overwrite --region eu-north-1 --profile <your profile>
  aws.exe ssm get-parameter --name /rl/data/agent/enabled --region eu-north-1 --query Parameter.Value --output text
  ```
- **Prove it**, after 10 seconds:

  ```bash
  $PY -m agent.ask "How many drills were run last week?" --profile rl-data-agent --endpoint <gateway URL> --save
  ```
- **Expected:** `false`, then `agent disabled` with exit code 1. That is an acceptance check: `--save` writes it to
  `results/data-agent/demo/`.
- **Cost:** one model call.
- **If not:** if a tool still answers, check the name and the Region of the parameter.

## 13a. Commit the evidence, merge, close the ADR

- **Before:** step 13. Step 12's commit does not hold the files under `results/data-agent/`.
- **Commit** `results/data-agent/service-level/` and `demo/` (and `matrix/` if you did step 11a), after `public-repo-security`. The file of step 13 is in
  `demo/`, so it comes after step 12's commit.
- **Approved already** (2026-12-31): [reference-agentcore.md](reference-agentcore.md) and the latency of one day in
  `contracts/serve/`. Lake Formation and arm F are in README.md as not done. If you skip the injection check, add it
  there with your reason.
- **Finish** [ADR 0004](adr/0004-metric-tool-not-sql.md) (its section "Before this can be accepted") and the state in
  [README.md](../README.md).
- **Merge:** push on your word, open a pull request to `main`, wait until the check `ci` is green, then merge by rebase
  (`../CLAUDE.md`).

## 14. Teardown

- **Before:** the results are on `main`. The stack `15-triage` is gone, because its target hangs on this gateway.
  `11-lake` still exists. The injection check is saved, or you decided against it: it needs the role `rl-data-agent`.
  Step 19 of [Brief 11's runbook](../../brief-11/docs/runbook-owner.md) comes first: it disables the
  workflows, among them `brief-11-terraform` and `brief-11-dbt-deploy`. Then rows 1 and 2 of its step 20.
- **Where:** in the shared checkout `/mnt/c/pokusy/project51/brief-14`, not in the folder of steps 9 to 13. The `git.exe` checks of
  step 20 of Brief 11's runbook have to pass.
- **Order:** the header of `../brief-11/tools/teardown.py` has the order for the whole lab. For this brief: the tables of
  `rl_serve` and the files under `serve/` go before this stack. If the database goes first, Glue forgets the tables and
  their files stay in the bucket.
- **Tools of Brief 11:** `tools/teardown.py` deletes nothing, it only lists what is left. `tools/empty_buckets.py` empties
  a bucket or one folder of it, **for good**. Neither of them drops the tables.
- **Approve nothing that still waits,** neither `apply-14-serve` nor a dbt deployment: it would create this stack or its
  tables again.

| # | Step | Command | Expected |
|---|---|---|---|
| 1 | Switch off | step 13 | `false` |
| 2 | Drop the five tables of `rl_serve` | by hand, in the Athena console: `DROP TABLE` for `srv_data_drills`, `srv_drill_runs`, `srv_gate_summary`, `srv_ingest_lag`, `srv_tool_calls` | the database has no table |
| 3 | Empty `serve/` in the lake bucket | in `brief-11/`: `./.venv/Scripts/python.exe -m tools.empty_buckets --profile <your profile> --bucket rl-data-lake --prefix serve/`. Read its header first. Never leave out `--prefix` while the lake is still needed | nothing under `serve/`, old versions included |
| 4 | Destroy `14-serve` | below | nothing of the stack is left |
| 5 | Remove the roles of this brief | with the bootstrap of Brief 11, which goes last, after `11-lake` | no role of this brief under `/rl/data/` |
| 6 | Look for leftovers of the whole lab, at the very end | in `brief-11/`: `./.venv/Scripts/python.exe -m tools.teardown --check --profile <read-only profile>` | `0 things are left, 0 lookups failed.` |

**Step 4.** `terraform.yml` has no job that destroys, so this runs on your computer. Fill in `backend.hcl` from
`backend.hcl.example`; it is not committed. The two zips must be there, because the variables check for them. If the
target of step 11a is still on, add `sql` to the first command:

```bash
$PY -m tools.package_lambda metric boundary --download
cd infra/14-serve
WSLENV=AWS_PROFILE AWS_PROFILE=<your profile> terraform.exe init -lockfile=readonly -backend-config=backend.hcl
WSLENV=AWS_PROFILE AWS_PROFILE=<your profile> terraform.exe destroy
```

- **Read the plan before you confirm.** It must name only what the table in `infra/14-serve/README.md` lists. This
  deletes for good the query history and results of the workgroup, the budget, all four parameter values and the log groups
  of the stack. Counted in the code, not in a plan: 24 resources, 28 with the target `sql`.
- **Time and cost:** no file states them.
- **If not:**
  - The gateway cannot be deleted because of a target: the stack of Brief 15 is still there.
  - `DeleteWorkloadIdentity` is refused: the profile needs that right. Whether it is needed at all is not known yet.
  - The state is locked: find out who holds the lock before you touch it.
- **The check of step 6 does not see everything:** it does not look for the log deliveries of the gateway. Look for them yourself:
  `aws.exe logs describe-delivery-sources` and `aws.exe logs describe-delivery-destinations`, both with `--region eu-north-1`. The same for a workload identity whose name
  starts with `rl-data-tools-`: `aws.exe bedrock-agentcore-control list-workload-identities --region eu-north-1`. Whether it goes
  with the gateway is not known. Names with `rl-tools-` belong to another project.
- **Afterwards:** go on with rows 5 and 6 of step 20 of Brief 11's runbook (`13-kb`, `12-ingest`), then its steps 21 to 24.
  `11-lake` goes only after the other tables are dropped and the buckets are empty. The recordings, the results and the saved
  evidence stay in Git.

## What this runbook does not cover

- Two optional parts. None has a step here. Each has its own page, and as of 2026-12-30 none has run live:

  | Part | Page |
  |---|---|
  | Row-value injection: does the agent follow an instruction that stands in a row? | [evals/injection/README.md](../evals/injection/README.md) |
  | Lake Formation, an exercise to build and destroy in one session | [infra/14-governance/README.md](../infra/14-governance/README.md) |

  Do not run the injection check next to step 11 or 11a: they share the quota of the model. Hold every dbt deployment
  during the Lake Formation exercise.
- The options of the shared probe, and what `tools/apply.py` and `tools/empty_buckets.py` of Brief 11 do in detail.
