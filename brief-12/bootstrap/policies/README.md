# Role policies of Brief 12

JSON has no comments, so the reasons live here. Brief 11 owns the one bootstrap for all roles under
`/rl/data/` (`brief-11/PLAN.md`, 10.3 and 10.4). This folder is what Brief 12 hands to it.

| File | What it is | What the shared bootstrap does with it |
|---|---|---|
| `<role>.json.tftpl` and `../roles.yaml` | a role of this brief: its policy, description and trust | creates the role, writes the golden file |
| `<role>.brief-12.json.tftpl` | statements this brief adds to a role of Brief 11 | `rl-data-ci-apply` and `rl-data-ci-plan`: attaches them as a managed policy of their own. `rl-data-ci-dbt`: merges them into the role's one inline policy |

The placeholders are Brief 11's and nothing else: `${partition}`, `${region}`, `${account_id}`,
`${raw_bucket}`, `${lake_bucket}`, `${results_bucket}`. `tests/test_policies.py` renders every file for
the account `111122223333` and checks the rules below.

## Rules

- Statements are `Allow` only. What a role must not do it does not have, and the test asserts the
  absence. The `Deny` guardrails live in Brief 11's base policies.
- No action contains a wildcard. Every S3 statement requires `s3:ResourceAccount`.
- `"Resource": "*"` only for `logs:DescribeLogGroups`, with the region condition. AWS defines no resource
  type for it.
- What this brief adds to `rl-data-ci-apply` and `rl-data-ci-plan` names every function, state machine, rule,
  schedule, table and log group exactly, never `rl-data-*`. A role that may change the code of any `rl-data-*`
  function can run its own code under the role of another brief, and it does not need `iam:PassRole` for that
  (`brief-11/PLAN.md`, 10.6). A new resource therefore needs a line here first.
- No `lambda:AddPermission`: it can open a function to another account, and nothing here needs it. Step
  Functions calls the two functions through its own role.
- A fragment stays under 4,096 characters. IAM allows 6,144 for a managed policy, and 10,240 for the inline
  policies of a role, which all briefs share.

## What the shared bootstrap has to provide

| Item | Why |
|---|---|
| `iam:PassRole` for the exact pairs below, each with `iam:PassedToService` | the stack hands its roles to these services. Brief 11 derives the pairs from `trust` in `../roles.yaml`. |
| `trust` as a list | `rl-data-events-ingest` is assumed by EventBridge and by Scheduler |
| The identity `owner_operator` | the owner's own identity, not the read-only one that Claude uses |
| `rl-data-ci-apply` and `rl-data-ci-plan` able to read the buckets and roles by name | the stack `12-ingest` finds them with data sources |

Roles that `rl-data-ci-apply` passes for the stack `12-ingest`:

| Service | Roles |
|---|---|
| `lambda.amazonaws.com` | `rl-data-fn-validate`, `rl-data-fn-diagnose` |
| `states.amazonaws.com` | `rl-data-sfn-ingest` |
| `events.amazonaws.com` | `rl-data-events-ingest` |
| `scheduler.amazonaws.com` | `rl-data-events-ingest` |

`rl-data-operator` is never passed: only the owner assumes it.

## Points to check at the first apply

- The log groups stand there twice, without and with `:*` at the end. AWS documents the first form for these
  actions; the second is a precaution. Both name one group.
- The rule `rl-data-freshness` exists only if the fallback of PLAN.md D14 is needed.

- `states:ValidateStateMachineDefinition`: the AWS provider calls it during every plan that changes the
  definition, and an access error fails the plan. Both roles have it from Brief 11's base policies, so it is
  not in the two files here.
- The trust of `rl-data-sfn-ingest` names the three state machines, and that of `rl-data-events-ingest`
  the two rules. The AWS example uses `stateMachine:*`. If creating a state machine fails on the role,
  compare this condition first.
- The prefixes `tables/rl_stg/` and `tables/rl_ops/` in the lake bucket are Brief 11's proposal
  (`brief-11/PLAN.md`, 10.2). A change there changes three files here.

## Who may start the removal of a batch

Two roles, both only after an approval by the owner (PLAN.md D17, approved 2026-12-23):

- `rl-data-ci-dbt`, which GitHub hands to `dbt-deploy.yml` after the approval in the environment `data`. It starts
  `rl-data-unpublish` and reads its status.
- The role of Brief 15's state machine `rl-data-action`, for a published batch with the diagnosis `poisoned_record`,
  after the approval in the environment `data-ops`. Its policy is in `brief-15/`, not here.

No other role may. `rl-data-operator` can read these executions, not start one, and `rl-data-events-ingest`
cannot start this machine: no event and no schedule may remove data.
