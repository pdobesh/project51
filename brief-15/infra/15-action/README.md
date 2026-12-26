# Stack 15-action

The approved action of the data incident triage: the state machine `rl-data-action`. Contract: `brief-15/docs/interfaces.md`,
section 9. Plan: `brief-15/PLAN.md`, B5. Settings: `docs/lab-settings.md`.

Nothing has been deployed yet. What is below was checked with a mocked provider and an interpreter in Python only.

## What it creates

| Resource | Name | Why it is like this |
|---|---|---|
| State machine | `rl-data-action` | Standard: AWS refuses a second execution with the same name for 90 days, so one approval cannot act twice. |

It is separate from `15-triage`: either can be deployed or removed without the other. The role comes from the shared
bootstrap (`bootstrap/policies/ACTION_ROLES.md`), the table from `ops/migrations/0002_ops_actions.sql`.

## What the machine does

1. **Check the input.** All eight values are texts without a single quote. Athena reads an execution parameter as an SQL
   literal, so a quote could end the literal. The statements are fixed files in `sql/`; no text of them comes from the input.
2. **Write `started`.** If that fails, nothing runs.
3. **Read the status of the batch again** in `rl_ops.v_batch_status`. Only `published` goes on.
4. **One fixed action.** `unpublish_batch` starts Brief 12's `rl-data-unpublish`, which holds the lock, and asks every 20
   seconds how it goes, for at most an hour. `rebuild_marts` builds nothing: the owner then starts `dbt-deploy`.
5. **Write the end.**

| Row | `detail` | Execution ends as |
|---|---|---|
| `succeeded` | `unpublished`, `checked` | succeeded |
| `refused` | `not_published`, `unknown_action` | failed, `ActionRefused` |
| `failed` | `start_not_recorded`, `status_not_read`, `unpublish_failed`, `unpublish_not_confirmed` | failed, `ActionFailed` |
| none | the end row could not be written | failed, `EndNotRecorded` |
| none, also no `started` | the input is not usable | failed, `InvalidInput` |

A green execution means that the action was done and is recorded. `unpublish_not_confirmed` means that this machine does not
know: the other execution has the same name, and `rl_ops.v_batch_status` has the truth.

**The machine does not read the switch.** `start_action.py` reads it after the approval, seconds before the start, and only
that job may start the machine. The switch stops the agent. A removal that the owner approved should not depend on it a
second time, and the machine would need one more right.

**Not `.sync`:** see `bootstrap/policies/ACTION_ROLES.md`.

## What it needs first

1. The bootstrap of Brief 11 with the two roles and the two statements for the CI roles (`ACTION_ROLES.md`).
2. `12-ingest`, applied: `rl-data-unpublish` and the workgroup `rl-data-ingest`.
3. For a run, not for the apply: both migrations. Not by hand: the `migrate` step of `dbt-deploy.yml` runs them
   (`brief-11/ci/dbt_deploy.sh`). That workflow is still a draft.
4. For a start through GitHub: the environment `data-ops`, `data-action.yml` in the root, and the switch of `14-serve`.

## Inputs

No variables. The backend comes from `backend.hcl` (copy `backend.hcl.example`), state key
`project51/brief-15/15-action/terraform.tfstate`.

## Check

In `brief-15/infra/15-action`, without AWS access:

```
terraform fmt -check -recursive
terraform init -backend=false -lockfile=readonly
terraform validate
terraform test
```

In `brief-15/`: `python -m pytest infra/15-action/tests ops/tests`. The tests load three files of Brief 12 by path:
`tools/migrate.py` and `ops/migrations/0001_ops_tables.sql` here, and the names in `infra/12-ingest/*.tf` in Terraform.

## Deploy

The shared `terraform.yml` of Brief 11 is to deploy it, after the owner's approval in the environment `data`, after
`12-ingest`. That workflow is **planned, not present**: only a draft in `brief-11/docs/drafts/root/.github/workflows/`.
In the draft `apply-15-triage` follows `apply-14-serve` and `apply-15-action` follows `apply-15-triage`. The owner rejects
`apply-15-triage` until brief-14's `ENFORCE` step is done, checks that the gateway mode is `ENFORCE` before approving it,
and later uses "Re-run all jobs" (`brief-15/docs/runbook.md`, step 3). So in the draft this stack waits for
`15-triage`, although it needs only `12-ingest`.

The plan adds one resource. Deploying starts nothing.

## Remove

Any time, before `12-ingest` and before the roles; the order towards `15-triage` does not matter. Wait until no execution
runs: AWS ends the executions of a deleted machine, but not the `rl-data-unpublish` it started. The table `rl_ops.ops_actions` stays,
because the stack does not own it. To block the action without removing anything, set the switch to `false`.

## Cost

Nothing runs all the time. Prices as in `brief-12/PLAN.md` (US East, 2026-12-23; not checked for `eu-north-1`):

| Part | Per action | USD |
|---|---|---|
| Step Functions, 0.000025 USD per transition, 4,000 free each month | about 45 for a removal of 2 minutes | 0.001 |
| Athena, 5 USD per TB, at least 10 MB per query | 3 queries | 0.00015 |

Brief 12's own machine comes on top. The most one action can cost is about 0.025 USD: an hour of asking (about 900
transitions) and three queries at the workgroup's limit of 200 MB each.

## What only a live run will show

- Whether Athena accepts the insert with parameters as it is written: DuckDB ran a translation of it.
- Whether the validation by AWS accepts the definition. The provider asks for it in the first plan.
- Whether the role misses a right (`ACTION_ROLES.md`, last section).
- How long an action takes, and whether 20 seconds is a good interval.
