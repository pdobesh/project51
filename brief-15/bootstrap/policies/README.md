# Role policies of Brief 15

JSON has no comments, so the reasons live here. Brief 11 owns the one bootstrap for all roles under
`/rl/data/` (`brief-11/PLAN.md`, 10.3 and 10.4). This folder is what Brief 15 hands to it:

| File | What it is | What the shared bootstrap does with it |
|---|---|---|
| `rl-data-tool-evidence.json.tftpl` + `../roles.yaml` | the one role of this brief: the execution role of the evidence function | creates the role |
| `rl-data-gateway.brief-15.json.tftpl` | a fragment: one statement for the gateway role of Brief 14 | merges it into that role's one inline policy |

The render for account `111122223333` is in `../tests/golden/`. `python -m bootstrap.render --write` rewrites
it, `--check` compares. The placeholders are Brief 11's seven and nothing else.

**`rl-data-agent` gets nothing.** It has the policy of Brief 14: one model and the gateway `rl-data-tools`. The
new tools are targets on that gateway. A test fails if a template for that role appears here.

## `rl-data-tool-evidence`

| Statement | Why |
|---|---|
| `QueryInOneWorkgroup` | The tools read with Athena, in the workgroup of Brief 14 with its scan limit and managed query results. So there is no result bucket, and no S3 write action. |
| `ReadEvidenceCatalog` | Six tables by name, no pattern: see the next table. |
| `ReadIncomingObjects`, `ListIncomingPrefix` | The raw events. Quarantine is a copy and never a move (Brief 12, D13), so `incoming/` holds every batch, also a quarantined one. |
| `NeverReadDrillResults` | A Deny. The events of the source `data_drill_results` name the fault class of every drill (Brief 12, D21), so they would hand the agent the answers. It covers the raw files only: `stg_events` keeps all sources in the same files, so there the `source` condition of each query is the only barrier. |
| `ReadLakeTables`, `ListLakeTables` | The Iceberg files of four tables. The view has none. |
| `LocateDataBuckets` | As in Brief 14; whether Athena needs it here is open, see below. |
| `ReadSwitch` | The kill switch of Brief 14, and only that parameter. `GetParameters` is the call Brief 14's function makes. |
| `OwnLogs` | Its own log group. The stack creates the group, so there is no `CreateLogGroup`. |

| Table | Read by |
|---|---|
| `rl_ops.ops_batches` through the view `rl_ops.v_batch_status` | `get_batch_summary`, `get_recent_batches`. A query on a view needs the view and its table. |
| `rl_ops.ops_dq_results` | `get_check_results` |
| `rl_ops.ops_quarantine` | `get_check_results`: the validator's failures are in `failed_checks` |
| `rl_raw.events` | `get_schema_diff`, `get_column_stats` |
| `rl_stg.stg_events` | `get_column_stats`: the last published batches. The query is not written yet. If it reads `rl_raw.events` instead, remove this table, its database and its prefix. |

**What IAM cannot do here: hide a column.** These columns name the fault class or give it away:

| Table | Columns |
|---|---|
| `ops_batches`, and the view, which selects every column | `label`, `label_table`, `label_column`, `reason` (the rule of the diagnoser), `stage` |
| `ops_quarantine` | `label`, `label_table`, `label_column`, `stage` |

The role can read all of them. Only the list of allowed columns in the function keeps them from the model.

No action has a wildcard and no resource is `"*"`. Every S3 statement requires `s3:ResourceAccount`, because a
bucket ARN names no account.

## The gateway fragment

Brief 14's `rl-data-gateway` may invoke `rl-data-tool-metric` only, by exact name. Without
`B15InvokeEvidenceTool` the target `evidence` cannot be called.

## Still to write: the fragments for the CI roles

`infra/15-triage` manages one function, its log group, one gateway target and the Cedar policies. On 2026-12-23
the fragments for `rl-data-ci-apply` and `rl-data-ci-plan` cover half of it:

| Resource | Covered by |
|---|---|
| function `rl-data-tool-evidence` | nobody |
| log group `/aws/lambda/rl-data-tool-evidence` | nobody |
| target `evidence` on `rl-data-tools` | Brief 14: `B14Gateway`, `B14ReadGateway` |
| policies in `rl_data_tools` | Brief 14: `B14PolicyEngine`, `B14ReadPolicyEngine` |

A fragment names exact functions and state machines, never the pattern `rl-data-*` (`brief-11/PLAN.md`, 10.6). A role that can change the code of any `rl-data-*` function can run its own code under the role of
another brief. So Brief 15 needs a fragment of its own for both roles, with the exact names of the first two rows.
It is written together with `infra/15-triage`, when the actions are known. It has no `iam:PassRole`: the shared
bootstrap derives the exact pairs of role and service from `trust.service` in `../roles.yaml`.

## What the shared bootstrap has to provide

1. **Fragments for roles of other briefs.** `brief-11/PLAN.md` 10.4 describes fragments for roles of Brief 11.
   `rl-data-gateway` is a role of Brief 14.
2. **`iam:PassRole`**: `rl-data-ci-apply` passes `role/rl/data/rl-data-tool-evidence` to `lambda.amazonaws.com`,
   derived from `../roles.yaml`.
3. **The Deny guardrails** let through the function and the log group above.
4. **State**: the key `project51/brief-15/15-triage/terraform.tfstate` and its lock file, for both CI roles.
5. **The gateway ID.** It has a random suffix. If the stack finds it by listing, both CI roles need
   `bedrock-agentcore:ListGateways`, which takes only `"Resource": "*"`. A variable avoids that.

## Names

The owner approved the names in `brief-11/docs/drafts/reference-data-stack.md`, section 4, on 2026-12-23. What dbt
and the migrations really create is still to be seen. A change changes the template and the golden file.

| Name | Source |
|---|---|
| buckets `rl-data-raw-…`, `rl-data-lake-…` | `brief-11/PLAN.md` 10.2; only in the test values of `render.py` |
| `incoming/` in the raw bucket | `brief-11/PLAN.md` 10.2 |
| `tables/<database>/<table>/` in the lake bucket | `brief-11/PLAN.md` 10.2 |
| the tables and the view of `rl_ops` | `brief-12/ops/migrations/0001_ops_tables.sql` |
| `rl_raw.events`, `rl_stg.stg_events` | the plans of Briefs 11 and 12 |
| function and log group `rl-data-tool-evidence` | this brief, `PLAN.md` A1 |

## Checked and open

Checked in the AWS service reference on 2026-12-23: the four Athena actions take a workgroup; `s3:GetObject`
takes an object, `s3:ListBucket` and `s3:GetBucketLocation` a bucket; all three know `s3:ResourceAccount`, and
`ListBucket` knows `s3:prefix`. Athena does not call `GetPartitions` for a table with partition projection, so
there is no partition action. It would be needed if `rl_raw.events` were built without projection.

Open until the first live call:

- whether Athena needs `s3:ListBucket` and `s3:GetBucketLocation` on these buckets (the same question as in
  Brief 14); remove what it does not need;
- whether `glue:GetDatabase` and `glue:GetTable` are enough for a query on a view over an Iceberg table;
- whether dbt puts `stg_events` directly under `tables/rl_stg/stg_events/`;
- whether Athena asks for the database `default`. The AWS example policy names it; this role has no right to it.

An action that turns out to be missing is added on its own, never as a wildcard.
