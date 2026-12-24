# Lab settings for Briefs 11 to 15

Owner's decision, 2026-12-23: all five briefs use the AWS, GitHub and Terraform settings of Brief 10
(`project50`). This file lists them with `project51` values. Where a plan differs, this file wins; a
brief that needs something else asks the owner and records it in its ADR.

Sources: `project50` (`CLAUDE.md`, `PLAN.md`, `bootstrap/`, `infra/`, `.github/`, the settings of the
GitHub repository). For AWS access from GitHub Actions, Brief 10 points to Briefs 5b and 7, so that
part comes from `project47` (`bootstrap/roles.tf`, `.github/workflows/terraform.yml`).

## AWS

| Setting | Value |
|---|---|
| Account | the lab account, AWS Free plan |
| Region | `eu-north-1` only; the account's SCP allows no other. No cross-Region inference profile |
| Tags on every resource that takes them | `Project = aws-reliability-lab`, `Repo = project51`, `ManagedBy = <root module>` |
| Claude's identity | `claude-ro` (profile `default`, read-only): checks and `terraform plan -lock=false` |
| Owner only | every `terraform apply` and `destroy`, `tools/apply.py`, probes, admin and operator profiles, `~/.aws/config`, the console |
| Account ID | never in Git. Templates use `${account_id}`, tests use `111122223333` |
| Bucket names | `<name>-<account>-<region>`; public access blocked, `BucketOwnerEnforced`, `force_destroy = false` |
| Roles | one policy template per role (`policies/<role>.json.tftpl`) with a golden file; session at most 3600 s; exclusive inline policies and attachments. Exception (owner, 2026-12-23): in `rl-data-ci-apply` and `rl-data-ci-plan` the base with every Deny stays inline and each brief's part is a managed policy of its own, because one role holds at most 10,240 characters of inline policy |

The roles of these briefs keep the path `/rl/data/` and the names from the assignments.

## Terraform

| Setting | Value |
|---|---|
| Terraform | `1.17.0` in `.terraform-version`, `required_version = "~> 1.17"` |
| AWS provider | `>= 6.75.0, < 7.0.0`, locked at `6.75.0`; `.terraform.lock.hcl` is committed |
| Backend | `backend "s3" {}`, values from the gitignored `backend.hcl` (commit only `backend.hcl.example`) |
| State bucket | `tfstate-<ACCOUNT_ID>-eu-north-1`, `encrypt = true`, `use_lockfile = true` |
| State key | `project51/brief-NN/<root>/terraform.tfstate` |
| Credentials | from the environment, never in a `.tf` file |
| Checks after every change | `fmt -check -recursive`, `init -backend=false -lockfile=readonly`, `validate`, `test` with a mocked provider and golden files |

## GitHub repository

| Setting | Value in `project50` | `project51` on 2026-12-23 |
|---|---|---|
| Visibility | public | public |
| Ruleset `main-protection` on the default branch, no bypass | no deletion, no force push, pull request required (0 approvals), rebase only, required check | **missing**, created after the first push |
| Merge methods | rebase only | same |
| Actions | GitHub-owned actions and `hashicorp/setup-terraform@*` only, SHA pinning required | same |
| Default workflow token | read, cannot approve pull requests | same |
| Secret scanning and push protection | on | same |

The owner changes repository settings, as in Brief 10. The required check here is the summary job `ci`
of the shared `ci.yml` (Brief 11), and later `evals-data` (Brief 15). A required check never has a path
filter, a matrix or a changed name. The ruleset is created after the first push, because it would
reject a direct push to `main`.

## GitHub Actions

- `runs-on: ubuntu-24.04`, a `timeout-minutes` on every job, `permissions: contents: read` at the top,
  `persist-credentials: false` on checkout.
- Actions pinned by commit SHA:
  - `actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1` (v7.0.1)
  - `actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0` (v7.1.0)
  - `hashicorp/setup-terraform@dfe3c3f87815947d99a8997f908cb6525fc44e9e` (v4.0.1)
- Python 3.12 from `.python-version`; `pip install --require-hashes --no-deps -r <requirements>.txt`.
- `concurrency` on every workflow. A run on `main` and a job that writes state are never cancelled.
- **Required checks have no AWS access:** no `id-token: write`, no secrets, no `AWS_*` variables, no
  `boto3`; the job fails if it finds one.
  Exception, accepted by the owner on 2026-12-24: the jobs `contracts-12` and `contracts-14` of `ci.yml` may install `boto3`, because `datacontract-cli` needs it. They lint the data contracts and look for breaking changes. They still have no ID token, no secret and no `AWS_*` variables.

### Jobs that need AWS

The IAM OIDC provider `token.actions.githubusercontent.com` exists in the account (checked
2026-12-23). `projekt41` owns it: read it as a data source, never create, change or delete it.
`project50/docs/adr/0001` says OIDC is impossible here; `project50/PLAN.md` marks that as out of date.

- No stored AWS key, ever. The only repository secret is `ACCOUNT_ID`, an identifier that GitHub masks.
- `id-token: write` only on the job that needs it, and only where an accepted ADR names that job.
- Roles are assumed with `tools/oidc_env.sh`, not with a third-party action.
- Trust uses `StringEquals` only, one statement per subject, `aud = sts.amazonaws.com`, and the subject
  with numeric IDs, prefix `repo:pdobesh@354404008/project51@1508367298:`.

| Statement | `sub` suffix | Also pinned |
|---|---|---|
| Pull request | `pull_request` | `workflow` |
| `main` | `ref:refs/heads/main` | `job_workflow_ref` (file at `refs/heads/main`) |
| Environment | `environment:data` or `environment:data-ops` | `job_workflow_ref`, `ref = refs/heads/main` |

- Environments: the owner is the required reviewer, `main` is the only branch, no admin bypass.
- Plan runs on pull requests of this repository (not forks) and on `main`; the comment is masked.
  Apply uses the saved plan after its SHA-256 is compared.

## Security gate

- The `public-repo-security` subagent runs before the first push, before every later push, before
  commits that touch workflows, bootstrap, infrastructure or policies, and after a change of the
  repository settings. BLOCK stops the push; WARN needs the owner's agreement.
- Never in Git: keys, tokens, state, plan files, `*.tfvars` (except `*.example`), `backend.hcl`, an
  account ID, a personal e-mail address, an absolute path with the Windows user name.
- Commits use the GitHub noreply address (set in the local git config on 2026-12-23). The older commits
  were rewritten the same day (confirmed by the owner); the check before the first push looks again.

## Open

- **Shared checkout.** Sessions now commit in one checkout on `main`. Decided 2026-12-23: after the first
  push and before the ruleset is created, each brief gets its own branch and git worktree. Still to do.
- **Lambda runtime.** Decided 2026-12-23: Python 3.12 for every function, as in CI. An exception needs an
  ADR.
- **AgentCore, EventBridge Scheduler and Bedrock access** on the Free plan are confirmed by the probe.
