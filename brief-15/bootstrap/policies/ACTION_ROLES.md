# The two roles of the approved action

For `README.md` in this folder, which describes the other templates. JSON has no comments, so the reasons live here.
Contract: `docs/interfaces.md`, section 9. The stack is `infra/15-action`.

| File | Role | Who assumes it |
|---|---|---|
| `rl-data-action.json.tftpl` | execution role of the state machine `rl-data-action` | Step Functions, for this one machine |
| `rl-data-ci-action.json.tftpl` | the job of `data-action.yml` | GitHub OIDC: environment `data-ops`, that file, `main` |

## The trust

`rl-data-action`: principal `states.amazonaws.com`, `sts:AssumeRole`, with `aws:SourceAccount` = this account and
`aws:SourceArn` = the machine. Without them another state machine of this account could be given the role.

`rl-data-ci-action`: one statement, `sts:AssumeRoleWithWebIdentity`, principal the account's existing provider
`token.actions.githubusercontent.com`, `StringEquals` only (`docs/lab-settings.md`, "Jobs that need AWS"):

| Key | Value |
|---|---|
| `aud` | `sts.amazonaws.com` |
| `sub` | `repo:pdobesh@354404008/project51@1508367298:environment:data-ops` |
| `job_workflow_ref` | `pdobesh/project51/.github/workflows/data-action.yml@refs/heads/main` |
| `ref` | `refs/heads/main` |

**What Brief 11 has to write.** This brief hands in the two entries above; the shared bootstrap makes the statements:

1. the statement for `github`, as for Brief 13's `rl-data-ci-index`, now with the environment `data-ops`;
2. the statement for `service` with `source_arn`, as for Brief 12's `rl-data-sfn-ingest`;
3. `iam:PassRole` for `rl-data-ci-apply`: `rl-data-action` to `states.amazonaws.com`, derived from `trust.service`. Never
   `rl-data-ci-action`;
4. `rl-data-ci-action` in the exact list of roles in `tools/oidc_env.sh`;
5. `rl-data-action` in `reference-data-stack.md` 4.5 (it is not there yet) and the stack `15-action` with its state key in 4.6.

The environment `data-ops` with the owner as required reviewer and `main` as the only branch is the owner's step on GitHub.
It has to exist **before** the role: GitHub creates a missing environment without any protection when a job names it.

## `rl-data-action`

| Statement | Why |
|---|---|
| `QueryInTheWorkgroupOfThePipeline` | Brief 12's workgroup `rl-data-ingest`: every other row of `rl_ops` is written there. The five actions are those of Brief 12's `rl-data-sfn-ingest`, which uses the same integration. Not `rl-data-agent`: that one is for the agent's reading. |
| `ReadActionCatalog` | the view, its table and our table, by name |
| `CommitActionRows` | an Iceberg commit is an update of the table in Glue; only `ops_actions` |
| `ReadBatchFiles` | the view reads the files of `ops_batches`; no write |
| `ReadAndAddActionFiles` | the files of `ops_actions`; no `DeleteObject`, the table is append-only |
| `ListActionTables`, `LocateActionBuckets` | as in Briefs 12 and 14; whether Athena needs all of it shows the first run |
| `QueryResults`, `ListQueryResults` | the workgroup enforces `ingest/` in the results bucket |
| `StartUnpublish` | Brief 12's machine, the only way to remove rows |
| `SeeHowUnpublishEnded` | Executions have their own ARN, `execution:<machine>:<name>`. The machine is exact, the name differs each time. |

It cannot delete an object, change `ops_batches`, touch the lock table, call a function or read the switch.

**Not `.sync`.** `states:startExecution.sync` would also need `states:StopExecution` and `events:PutRule`, `events:PutTargets`
and `events:DescribeRule` on `rule/StepFunctionsGetEventsForStepFunctionsExecutionRule`. That rule is one name for the
whole account, so this role could change what tells every other nested machine that its child has ended. And stopping our
execution would stop a removal half-way. So the machine asks every 20 seconds, with `DescribeExecution` only.

**No logging.** Step Functions needs log delivery actions on `"Resource": "*"` for it
([Step Functions, logging](https://docs.aws.amazon.com/step-functions/latest/dg/cw-logs.html)), among them
`logs:PutResourcePolicy`, which can change who may write to the log groups of the account. That is too much for a log of errors:
the record of an action is `rl_ops.ops_actions` and the execution history, which AWS keeps for 90 days.

## `rl-data-ci-action`

| Statement | Why |
|---|---|
| `ReadStoredProposals` | `GetObject` only. Without `s3:ListBucket` a missing proposal answers "access denied", and the job says so in one code. |
| `ReadActionSwitch` | `GetParameters` is the call that `triage_ops/start_action.py` makes, through the switch of the evidence function |
| `StartApprovedAction` | this one machine |

It cannot see how the action ended: the owner looks at the table or the execution.

## Waiting for the owner: the rights of the CI roles

The shared bootstrap merges a fragment as a whole, and it holds both roles back until the owner approves the action. So these
two statements are **not** in the fragments yet; the stack `infra/15-action` cannot be deployed without them. After the
approval each goes back as the last statement of its file, with the golden files and the exact lists in
`../tests/test_role_policies.py`.

`rl-data-ci-apply.brief-15.json.tftpl`:

```json
{
  "Sid": "B15ActionStateMachine",
  "Effect": "Allow",
  "Action": [
    "states:CreateStateMachine",
    "states:UpdateStateMachine",
    "states:DeleteStateMachine",
    "states:DescribeStateMachine",
    "states:ListStateMachineVersions",
    "states:TagResource",
    "states:ListTagsForResource"
  ],
  "Resource": "arn:${partition}:states:${region}:${account_id}:stateMachine:rl-data-action"
}
```

`rl-data-ci-plan.brief-15.json.tftpl`:

```json
{
  "Sid": "B15ReadActionStateMachine",
  "Effect": "Allow",
  "Action": [
    "states:DescribeStateMachine",
    "states:ListStateMachineVersions",
    "states:ListTagsForResource"
  ],
  "Resource": "arn:${partition}:states:${region}:${account_id}:stateMachine:rl-data-action"
}
```

The state machine actions are Brief 12's list without `UntagResource`: our three tags never change. Not repeated here:
`states:ValidateStateMachineDefinition`, only on `"*"`. The provider needs it in every
plan; it comes from Brief 11's base or, until then, from the fragment of Brief 12 on the same two roles.

The migration needs no right of ours: `rl-data-ci-dbt` creates tables in `rl_ops` with Brief 12's fragment.

## What only the first apply and the first run will show

- whether creating the machine needs more of the deploying role than the list above;
- whether Step Functions sends `aws:SourceArn` in the form of the trust when the machine is created (Brief 12 asks the same);
- whether Athena needs one more action for the first insert. It is then added on its own, never as a wildcard.
