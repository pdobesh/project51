# project51

Briefs 11 to 15 of the lab series (Brief 10 is `project50`): agent telemetry lakehouse, data ingestion
and drills, knowledge index, metric tool for an agent, data incident triage. One shared repository, one
folder and one Claude Code session per brief.

The repository is **public**. Every pushed commit is published and stays in history.

## Where to look

| What | Where |
|---|---|
| Assignment and plan of a brief | `brief-NN/BRIEF.md` (kept unchanged), `brief-NN/PLAN.md` |
| AWS, GitHub and Terraform settings, binding for all briefs | `docs/lab-settings.md` |
| Event envelope, event types, fields | `data-interfaces-v1.md` |
| Versions, limits, probes, table of names | `reference-data-stack.md` |
| Shared files and how to hand in a part | `brief-11/PLAN.md`, sections 10.3 and 10.4 |

- Where a plan differs from `docs/lab-settings.md`, the settings win. A brief that needs something else
  asks the owner and records it in its ADR.
- A name or field that is only in a draft or a plan is a proposal until the owner approves it.

## Shared checkout

All sessions work in one checkout on `main` and share one Git index.

- Edit, stage and commit only paths under your own `brief-NN/` (the only exceptions are under "Shared
  files"). Never `git add -A` or `git commit -a`.
- A session may commit its own folder without asking, except files under the security gate. Commit by
  explicit path (`git commit -m "..." -- <paths>`), so that files another session staged stay out.
- Do not switch branches, stash, reset, rebase or clean. Rewriting history is the owner's decision.
- To change something in another brief's folder, ask that brief's session or the owner.
- Commits use the GitHub noreply address from the local Git config. Do not change it.
- **Nobody pushes without the owner's word.** A push of `main` publishes the commits of all sessions.
  `.claude/settings.json` asks before every `git push`.
- After the first push and before the ruleset, every brief gets its own branch and worktree. Changes then
  reach `main` only by pull request, merged by rebase on the owner's word.
- The first push also waits for the masking check (account ID, ARNs, e-mail addresses) and until no
  commit carries a personal e-mail address. Never print that address, not even in a report.

## Shared files

| File | Who writes it |
|---|---|
| `.github/workflows/ci.yml`, `terraform.yml`, `dbt-deploy.yml` (planned) | Brief 11 |
| `brief-11/bootstrap/` (planned), the only bootstrap for roles under `/rl/data/` | Brief 11 |
| `brief-11/tools/probe_data.py`, the probe for all briefs | Brief 11 |
| Table of names in `reference-data-stack.md` | Brief 11 |
| `CLAUDE.md`, `data-interfaces-v1.md`, `README.md`, `.gitignore`, `.gitattributes`, `.gitleaks.toml`, `.pre-commit-config.yaml`, version files, `.claude/`, `docs/`, `review/` | Brief 11 |
| A workflow only one brief uses, for example `kb-release.yml` | that brief; it tells Brief 11 |

Every change of a file outside the `brief-NN/` folders needs the owner's approval first.

Other briefs hand in their parts from their own folder. The shared files read them there; nothing is
copied.

| Part | Where | Rules |
|---|---|---|
| Offline tests | `brief-NN/ci/offline.sh` | Runs from `brief-NN/` on `ubuntu-24.04`, Python 3.12. No AWS, `boto3`, secrets or `AWS_*` variables |
| New role | `brief-NN/bootstrap/policies/<role>.json.tftpl` and an entry in `brief-NN/bootstrap/roles.yaml` | The entry has the name, a description and who may assume the role |
| More rights for a Brief 11 role | `brief-NN/bootstrap/policies/<role>.brief-NN.json.tftpl` | Allow statements only, with the exact names of the brief's functions, state machines, rules and schedules, never `rl-data-*`, and no `iam:PassRole` (`brief-11/PLAN.md`, section 10.6). For `rl-data-ci-apply` and `rl-data-ci-plan` the part becomes a managed policy of its own (6,144 characters); for other roles it is merged into the one inline policy |
| Terraform stack | `brief-NN/infra/<stack>/` | Partial backend, committed lock file, tests with a mocked provider |
| dbt model, event contract | `brief-NN/handover/<destination path>` | Brief 11 reviews it and puts it in place |
| Probe calls | `brief-NN/probe.yaml` | Service, operation, parameters; mark a call that writes or costs money |
| Deployment step, resource name, new template variable | message to the Brief 11 session | Existing variables: `partition`, `region`, `account_id`, `raw_bucket`, `lake_bucket`, `results_bucket`, `state_bucket` |

## Only the owner does this

- **AWS:** `terraform apply` and `destroy`, changes to state, `tools/apply.py`, the probe, loading or
  emptying buckets, `dbt` with the target `athena`, live drills and live evaluations, every admin,
  apply or operator profile, `~/.aws/config`, the console.
- **GitHub:** repository settings, rulesets, environments, secrets, variables, approving a deployment,
  starting a workflow by hand, releases.
- **Any step a plan lists as the owner's**, also when no permission rule names it.

`.claude/settings.json` denies many of these commands. A pattern matches the whole command line, so it
can also stop a harmless command that only names such a tool. Never work around a denial with another
tool, shell or spelling: tell the owner, and propose a narrower pattern to the Brief 11 session.

Write commands for the owner for the shell they will run in. The Terminal panel of the Claude app opens
WSL bash: call Windows tools with `.exe`, use `/mnt/c/...` paths, and set a profile for one command only
(`WSLENV=AWS_PROFILE AWS_PROFILE=<profile> terraform.exe ...`), never with `export`.

## Claude on AWS

- Claude's identity is `claude-ro` (profile `default`, read-only), for checks and for
  `terraform plan -lock=false`. Never use another profile or assume a role.
- After every Terraform change: `fmt -check -recursive`, `init -backend=false -lockfile=readonly`,
  `validate`, `test`. Before an apply, give the owner a summary of the plan (created, changed,
  destroyed) and an estimate of the monthly cost.
- Never read AWS credentials or the SSO and CLI caches, never print credential variables, never edit
  anything under `~/.aws/`.

## Never in Git

- AWS keys, tokens, passwords, private keys.
- Terraform state, plan files, `*.tfvars` (except `*.example`), `backend.hcl`.
- An AWS account ID, also inside an ARN, a bucket name, plan output or an Athena error. Templates use
  `${account_id}`, tests use `111122223333`. Mask evidence before you save it.
- A personal e-mail address, or an absolute path with the Windows user name.
- dbt `target/` and `logs/`: compiled SQL can hold bucket names with the account ID.

## Security gate

The subagent `public-repo-security` (`.claude/agents/public-repo-security.md`, adapted from
`project50`) runs:

- before every push, on the commits being pushed and the working tree;
- before a commit that touches `.github/workflows/`, `.claude/`, `.gitignore`, this file or docs with
  commands, or in a brief `bootstrap/`, `infra/`, `handover/`, `gateway/`, `agent/`, `evals/`, `kb/`,
  policies, recordings, fixtures or results, and code that the owner runs with a stronger profile
  (`tools/`, `ops/`, `probe.yaml`);
- after a change of the GitHub repository settings.

BLOCK: do not commit or push; tell the owner every finding and propose the fix. WARN: tell the owner and
go on only with the owner's agreement. PASS: say so in one line. If a secret is already on GitHub, it is
revoked or rotated first. If the agent file is missing, the gate has not passed: ask the owner.

## Data and evidence

- Synthetic events carry `synthetic = true`; marts and reports keep them apart from real ones. A folder
  of generated test fixtures says so in its README or generator.
- Committed data is synthetic or comes from the lab's public repositories at a pinned commit. No secret,
  personal data or public IP address.
- Report counts ("31 of 40"), not percentages. An interval or limit that a brief asks for stands next to
  the count.
- Core tables hold no prompt or response text: only counts, names, status, times, cost and hashes.
- Never publish the credit balance of the account, only the end date of the Free plan.
- Results, recordings and evidence are written by the tool that measured them. Never edit them by hand;
  run again instead. A failed run or a false alarm stays in the table.
- Nothing a model or a diagnoser reads (key, file name, batch ID, event, alert) may name the expected
  label or fault class.
- Say what was not run or not verified. An acceptance check without evidence is "not met", with the
  reason.

## Conventions

- Repository files are in English. Plans may be in Czech, because the owner approves them.
- LF line endings (`.gitattributes`). Run dbt, the collectors and the data tools in WSL: with CRLF the
  hashes differ.
- Python 3.12 (`.python-version`) for CI, tools and Lambda functions. CI installs dependencies pinned with hashes
  (`pip install --require-hashes --no-deps`).
- Terraform and provider versions, Region, tags, state keys and pinned actions: `docs/lab-settings.md`.
- ADRs live in `brief-NN/docs/adr/`. Cite them with the path; the numbers repeat between briefs.
