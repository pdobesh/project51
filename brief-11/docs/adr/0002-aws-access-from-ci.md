# ADR 0002: AWS access from GitHub Actions

- Status: **accepted** by the owner on 2026-12-24. Only the jobs named here may have `id-token: write` because of it.
- Date: 2026-12-23
- Scope: the workflows of Briefs 11 to 15 in this repository. `brief-13/docs/adr/0003` covers `kb-release.yml`,
  `brief-15/docs/adr/0005` covers `data-action.yml`.

## Context

The repository is public, and one account serves all five briefs. `docs/lab-settings.md` allows `id-token: write` only on
a job that needs it and that an accepted ADR names. There is no stored AWS key. The only secret is `ACCOUNT_ID`.

## Decision

Only these jobs may have `id-token: write`:

| Workflow | Job | Role | Why it needs AWS |
|---|---|---|---|
| `terraform.yml` | `plan-<stack>` | `rl-data-ci-plan` | compares the code with the account, on pull requests of this repository and on `main` |
| `terraform.yml` | `apply-<stack>` | `rl-data-ci-apply` | applies the saved plan, on `main` in the environment `data` |
| `dbt-pr.yml` | `build` | `rl-data-ci-pr` | builds the changed models on Athena, in `rl_pr_<number>`; also the parity test |
| `dbt-pr.yml` | `cleanup` | `rl-data-ci-pr` | drops that database and its prefix when the pull request closes |
| `dbt-deploy.yml` | `build` | `rl-data-ci-dbt` | migrations, build, release record and manifest, on `main` in the environment `data` |
| `dbt-deploy.yml` | `unpublish` | `rl-data-ci-dbt` | starts `rl-data-unpublish` for one batch and builds again, same environment |

`ci.yml` and every other required check have no AWS access at all. A new job needs a change of this ADR. `data-action.yml`
of Brief 15 is not included: it needs its own accepted ADR (`brief-15/docs/adr/0005`) and the environment `data-ops`.

How a job gets its role:

- `aud`, one exact `sub` and the further claims are compared with `StringEquals`. On `main` and in an environment the
  workflow file and the ref are pinned. On a pull request only the workflow name can be pinned, because the branch
  brings its own file.
- The environment `data` has the owner as required reviewer and `main` as its only branch.
- Sessions last at most 3600 seconds.
- All roles come from `brief-11/bootstrap/`, which only the owner applies. No role of a workflow may write to IAM.

## Alternatives

- **No AWS in GitHub Actions**, as in Brief 10. Then the owner runs every plan, build and apply by hand, and the
  assignment asks for a pipeline.
- **One apply role per stack.** This would remove the first risk below. The assignment has one role, and five roles
  need five environments or five workflow files. Not chosen; it is the next step if the risk stops being acceptable.
- **A stored access key.** Never.

## Remaining risk

1. **The apply role is one for all six stacks.** It may change the code of every function that the parts name, whichever
   stack is being deployed, and that code then runs with the function's role. Changing code needs no `iam:PassRole`, so the
   exact `iam:PassRole` list does not prevent it. What prevents it: the binding to `terraform.yml` on `main`, the
   owner's approval in the environment `data`, and the comparison of the plan's SHA-256. The owner accepted this
   together with the design on 2026-12-23 (`brief-11/PLAN.md`, section 10.6).
   The same role also creates and changes the state machine `rl-data-action` of Brief 15 and passes its role. That goes
   through the approval in `data`; only starting the action goes through `data-ops`.
2. **A pull request can change the code that runs as `rl-data-ci-plan` or `rl-data-ci-pr`.** The policy of the role is the
   limit. The author can read what these roles read (state files of the six stacks, tables of `main`) and
   change the database of another pull request. Forks get no token; whoever can push a branch can do this.
3. **The apply role can change a bucket policy or a bucket's public access block.** IAM cannot check the content. The
   account-wide S3 public access block has to be on; the role may not turn it off. It was **not configured** on 2026-12-23
   (read-only check), so the owner turns it on before the first apply.
4. **The apply role can call the data tools of Brief 14.** `bedrock-agentcore:InvokeGateway` on `gateway/rl-data-tools-*`
   has to stay: AWS checks it when a policy of the gateway is created or changed
   ([documentation](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/policy-permissions.html), reported by Brief 14, not
   tried). In the mode `ENFORCE` the gateway's own policies refuse the role; in `LOG_ONLY` they do not.

## Consequences

- `tools/check_workflows.py` holds the same list of jobs and refuses any other one.
- The names `brief-11-terraform` and `brief-11-dbt-pr` belong to one workflow file each, because the trust policies use
  them.
- A renamed workflow file or environment needs a new apply of the bootstrap first.
