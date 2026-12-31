# Role policies of Brief 15

JSON has no comments, so the reasons live here. Brief 11 owns the one bootstrap for all roles under
`/rl/data/` (`brief-11/PLAN.md`, 10.3 and 10.4). This folder is what Brief 15 hands to it:

| File | What it is | What the shared bootstrap does with it |
|---|---|---|
| `rl-data-tool-evidence.json.tftpl` + `../roles.yaml` | the execution role of the evidence function | creates the role |
| `rl-data-action.json.tftpl`, `rl-data-ci-action.json.tftpl` + `../roles.yaml` | the two roles of the approved action: [ACTION_ROLES.md](ACTION_ROLES.md) | creates the roles |
| `rl-data-gateway.brief-15.json.tftpl` | a fragment: one statement for the gateway role of Brief 14 | merges it into that role's one inline policy |
| `rl-data-operator.brief-15.json.tftpl` | a fragment: two reading statements for the operator role of Brief 12, which records the tasks: [RECORDER_RIGHTS.md](RECORDER_RIGHTS.md) | merges it into that role's one inline policy |
| `rl-data-ci-apply.brief-15.json.tftpl`, `rl-data-ci-plan.brief-15.json.tftpl` | fragments for the two CI roles of Brief 11, for the stacks `infra/15-triage` and `infra/15-action` | makes a managed policy of its own from each (`docs/lab-settings.md`, Roles) |

The render for account `111122223333` is in `../tests/golden/`. `python -m bootstrap.render --write` rewrites
it, `--check` compares. The placeholders are Brief 11's seven and nothing else.

**`rl-data-agent` gets nothing.** It has the policy of Brief 14: one model and the gateway `rl-data-tools`. The
new tools are one target, `evidence`, on that gateway. A test fails if a template for that role appears here.

## `rl-data-tool-evidence`

| Statement | Why |
|---|---|
| `QueryInOneWorkgroup` | The tools read with Athena, in the workgroup of Brief 14 with its scan limit and managed query results. So there is no result bucket, and no S3 write action. |
| `ReadEvidenceCatalog` | Four tables and one view by name, no pattern: see the next table. |
| `ReadIncomingObjects`, `ListIncomingPrefix` | The raw events. Quarantine is a copy and never a move (Brief 12, D13), so `incoming/` holds every batch, also a quarantined one. |
| `NeverReadDrillResults` | A Deny. The events of the source `data_drill_results` name the fault class of every drill (Brief 12, D21), so they would hand the agent the answers. The role cannot read `stg_events`, which keeps all sources in the same files. |
| `ReadLakeTables`, `ListLakeTables` | The Iceberg files of three tables. The view has none, and the raw events are not Iceberg. |
| `LocateDataBuckets` | As in Brief 14; whether Athena needs it here is open, see below. |
| `ReadSwitch` | The kill switch of Brief 14, and only that parameter. `GetParameters` is the call Brief 14's function makes. |
| `OwnLogs` | Its own log group. The stack creates the group, so there is no `CreateLogGroup`. |

| Table | Read by |
|---|---|
| `rl_ops.ops_batches` through the view `rl_ops.v_batch_status` | `get_batch_summary`, `get_recent_batches`. A query on a view needs the view and its table. |
| `rl_ops.ops_dq_results` | `get_check_results` |
| `rl_ops.ops_quarantine` | `get_check_results`: the validator's failures are in `failed_checks` |
| `rl_raw.events` | `get_schema_diff`, `get_column_stats`, also for the earlier batches. Not `rl_stg.stg_events`: a batch that was stopped is not in it. |

**What IAM cannot do here: hide a column.** These columns name the fault class or give it away:

| Table | Columns |
|---|---|
| `ops_batches`, and the view, which selects every column | `label`, `label_table`, `label_column`, `reason` (the rule of the diagnoser), `stage` |
| `ops_quarantine` | `label`, `label_table`, `label_column`, `stage` |

The role can read all of them. Only the list of allowed columns in the function keeps them from the model.

No action has a wildcard, and in this role and the fragments no resource is `"*"`. Every S3 statement requires `s3:ResourceAccount`, because a
bucket ARN names no account.

## The gateway fragment

Brief 14's `rl-data-gateway` may invoke `rl-data-tool-metric` only, by exact name. Without
`B15InvokeEvidenceTool` the target `evidence` cannot be called.

## The fragments for the CI roles

`infra/15-triage` manages one function, its log group, one gateway target and five Cedar policies. The fragments
hold the first two, by exact name. A role that can change the code of any `rl-data-*` function can run its own code
under the role of another brief, so there is no pattern (`brief-11/PLAN.md`, 10.6).

| Resource | `rl-data-ci-apply` | `rl-data-ci-plan` |
|---|---|---|
| function `rl-data-tool-evidence` | `B15EvidenceFunction` | `B15ReadEvidenceFunction` |
| log group `/aws/lambda/rl-data-tool-evidence` | `B15EvidenceLogGroup` | `B15ReadEvidenceLogGroupTags` |
| finding a log group (`logs:DescribeLogGroups`) | Brief 14: `B14DescribeLogGroups` | Brief 14: `B14DescribeLogGroups` |
| target `evidence` on `rl-data-tools` | Brief 14: `B14Gateway` | Brief 14: `B14ReadGateway` |
| policies `evidence_*` in `rl_data_tools` | Brief 14: `B14PolicyEngine`, and `InvokeGateway` in `B14Gateway` | Brief 14: `B14ReadPolicyEngine` |

Brief 14's statements name `gateway/rl-data-tools-*` and `policy-engine/rl_data_tools*`. A target has no ARN of its
own, its actions are checked on the gateway, and a policy's ARN lies below its engine. So they cover our target and
our five policy names, and nothing is repeated here. `infra/15-triage/tests/policies.tftest.hcl` asks both golden
files about the names the stack really uses, and fails if Brief 14 narrows its fragments.

Every action, with its reason. The calls are those in the source of provider 6.75.0, read on 2026-12-23. The plan
fragment has the actions marked "read".

| Action | Why |
|---|---|
| `lambda:CreateFunction`, `lambda:DeleteFunction` | the function comes and goes with the stack |
| `lambda:UpdateFunctionCode` | a new zip |
| `lambda:UpdateFunctionConfiguration` | a changed setting, for example the memory |
| `lambda:TagResource` | `CreateFunction` sends the three tags, and then AWS asks for this action too |
| `lambda:GetFunction` (read) | the state of the function in every plan, and the wait after each change |
| `lambda:ListTags` (read) | The provider never calls it. `GetFunction` returns the tags only to a caller that has this right, so without it every plan would show the tags as missing. |
| `lambda:ListVersionsByFunction` (read) | every refresh looks up the latest version |
| `lambda:GetFunctionCodeSigningConfig` (read) | every refresh of a zip function asks for it, in Regions with AWS Signer |
| `logs:CreateLogGroup`, `logs:DeleteLogGroup` | the stack owns the log group, so Lambda does not create one without a retention |
| `logs:PutRetentionPolicy` | the 7 days are a call of their own after the creation |
| `logs:TagResource` | `CreateLogGroup` sends the three tags |
| `logs:ListTagsForResource` (read) | `DescribeLogGroups` returns no tags, so every refresh reads them with this call |

Left out on purpose:

- `iam:PassRole`: the shared bootstrap derives the exact pair of role and service from `trust.service` in
  `../roles.yaml`.
- `lambda:AddPermission`: the gateway calls the function with its own role, so the function has no resource policy.
- `lambda:UntagResource`, `logs:UntagResource`: the three tags never change.
- `lambda:GetFunctionConfiguration`: the provider calls it only after it publishes a version, and the stack publishes
  none.

**Two forms of the log group's ARN.** The service authorization reference gives `log-group:<name>`. The CloudWatch
Logs API reference (type `LogGroup`) asks for `log-group:<name>:*` in a policy, except for the tag actions. An exact
name without `:*` does not match the second form. The apply fragment therefore names both; both mean this one group.
Brief 6 does not settle it: its pattern `/aws/lambda/rl-*` matched either form.

The first apply passed on 2026-12-30, so the list above is enough to create the stack. A destroy has not run. Still open:

- which of the two ARN forms IAM checks for `CreateLogGroup`, `PutRetentionPolicy` and `DeleteLogGroup`; then remove the
  other one;
- whether creating a policy needs `InvokeGateway` and `ManageResourceScopedPolicy`, both in Brief 14's fragment.

## What the shared bootstrap has to provide

1. **Fragments for roles of other briefs.** `brief-11/PLAN.md` 10.4 describes fragments for roles of Brief 11.
   `rl-data-gateway` is a role of Brief 14 and `rl-data-operator` one of Brief 12.
2. **`iam:PassRole`**: `rl-data-ci-apply` passes `role/rl/data/rl-data-tool-evidence` to `lambda.amazonaws.com`,
   derived from `../roles.yaml`.
3. **The Deny guardrails** let through the function and the log group above.
4. **State**: the key `project51/brief-15/15-triage/terraform.tfstate` and its lock file, for both CI roles.
5. **The rights for `14-serve` to write two SSM parameters**, `/rl/data/gateway/id` and `/rl/data/gateway/policy-engine-id`.
   Brief 14 has handed them in; the parameters exist once `14-serve` is deployed. Here both CI roles only read these two
   (`B15ReadGatewayIds`). That spares them `ListGateways` and `ListPolicyEngines`, which take only
   `"Resource": "*"`.
6. **This order**: the statement `B15InvokeEvidenceTool` has to be on the gateway's role before the stack is applied.
   The provider retries `CreateGatewayTarget` on the error "Gateway execution role lacks permission", so the service
   seems to check that role when the target is created.

## Names

The owner approved the names in `reference-data-stack.md`, section 4, on 2026-12-23. dbt and the migrations have run
since; with this role only the view `v_batch_status` has been queried. A change changes the template and the golden file.

| Name | Source |
|---|---|
| buckets `rl-data-raw-…`, `rl-data-lake-…` | `brief-11/PLAN.md` 10.2; only in the test values of `render.py` |
| `incoming/` in the raw bucket | `brief-11/PLAN.md` 10.2 |
| `tables/<database>/<table>/` in the lake bucket | `brief-11/PLAN.md` 10.2 |
| the tables and the view of `rl_ops` | `brief-12/ops/migrations/0001_ops_tables.sql` |
| `rl_raw.events` | the plans of Briefs 11 and 12 |
| function and log group `rl-data-tool-evidence` | this brief, `PLAN.md` A1 |

## Checked and open

Checked in the AWS service reference on 2026-12-23: the four Athena actions take a workgroup; `s3:GetObject`
takes an object, `s3:ListBucket` and `s3:GetBucketLocation` a bucket; all three know `s3:ResourceAccount`, and
`ListBucket` knows `s3:prefix`. Athena does not call `GetPartitions` for a table with partition projection, so
there is no partition action. It would be needed if `rl_raw.events` were built without projection.

The first live calls were the decision matrix of 2026-12-30. Its queries on `rl_ops.v_batch_status` succeeded and found
no row. So `glue:GetDatabase` and `glue:GetTable` are enough for a query on a view over an Iceberg table, and the missing
right to the database `default`, which the AWS example policy names, stopped nothing. Still open:

- whether Athena needs `s3:ListBucket` and `s3:GetBucketLocation` on these buckets (the same question as in
  Brief 14); remove what it does not need;
- whether the role can read the other tables, `rl_raw.events` among them: with this role no query has read them yet.

An action that turns out to be missing is added on its own, never as a wildcard.
