# Role policies of Brief 14

JSON has no comments, so the reasons live here. Brief 11 owns the one bootstrap for all roles under
`/rl/data/` (`brief-11/PLAN.md`, 10.3 and 10.4). This folder is what Brief 14 hands to it:

| File | What it is | What the shared bootstrap does with it |
|---|---|---|
| `<role>.json.tftpl` + `../roles.yaml` | a role of this brief: its policy, its description, who may assume it | creates the role |
| `<role>.brief-14.json.tftpl` | a fragment: statements this brief adds to a role of Brief 11 | makes a managed policy of its own for `rl-data-ci-apply` and `rl-data-ci-plan`, and merges the part of `rl-data-ci-dbt` into its one inline policy |

The render for account `111122223333` is in `../tests/golden/`. `python -m bootstrap.render --write`
rewrites it, `--check` compares, `--sizes` prints the size of each policy. A golden file is the reviewed
statement of what a role may do.

Placeholders are the ones Brief 11 fills in and nothing else: `${partition}`, `${region}`, `${account_id}`,
`${raw_bucket}`, `${lake_bucket}`, `${results_bucket}`, `${state_bucket}`. The model ID is written out in
the two agent templates: it is public, and one fixed model is part of the design.

## The roles of this brief

| Role | May | Why nothing more | Assumed by |
|---|---|---|---|
| `rl-data-agent` | call the one model; call the gateway `rl-data-tools` | The agent reaches data only through the gateway. It has no Athena, Glue or S3 action, so it cannot query anything itself. | the owner's read-only identities |
| `rl-data-eval` | the same two statements | A second principal for the evaluation. What it may do beyond `rl-data-agent` (the internal metrics) is decided by the Cedar policy, not by IAM. | the owner's read-only identities |
| `rl-data-tool-metric` | query in the workgroup `rl-data-agent`; read the Glue database `rl_serve`; read S3 under `serve/`; update the budget table; read two SSM parameters; write its own log | The function of the tools, and also the function `rl-data-tool-sql` of arm F while that is deployed: the same rights, so free SQL reaches no more data than a metric. No S3 write action at all: the workgroup has managed query results, so there is no result bucket. Glue names `rl_serve` only, so a query on `rl_core` must fail in Athena even if the compiler wrote one (`tools/layers.py` proves it live). | Lambda |
| `rl-data-gateway` | invoke the two tool functions; ask the policy engine | The gateway's own role. | AgentCore, for a gateway of this account named `rl-data-tools-*` only |

## The fragments

| Fragment | Adds | Not in it, on purpose |
|---|---|---|
| `rl-data-ci-apply.brief-14` | create, change and delete what `infra/14-serve` manages: the gateway and its target, the policy engine and its policies, three functions, their log groups, the log deliveries, the workgroup, the database `rl_serve`, the budget table, the four parameters | any IAM action, any S3 action, any right on table data |
| `rl-data-ci-plan.brief-14` | the reads of the same resources, for `terraform plan` | any write; every read here is also in the apply fragment, because an apply refreshes first |
| `rl-data-ci-dbt.brief-14` | tables of `rl_serve`, objects under `serve/`, and writing the release record | creating the database (the stack does that), the switch `/rl/data/agent/enabled`, any other database |

The AgentCore, Lambda, log and SSM actions start from the apply and plan roles of Brief 6, which built a
gateway like this one. Three points about them:

- `InvokeGateway` in the apply role: AWS requires it of the identity that creates or updates a Cedar policy, on the
  gateway's ARN. Without it the policy ends as `CREATE_FAILED`
  ([policy permissions](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/policy-permissions.html), read
  2026-12-23). The page names no narrower right and no condition for this use. In `ENFORCE` it
  does not open the tools to that role, because no Cedar policy names it. In `LOG_ONLY`, no longer the default of the stack,
  Cedar refuses nothing: while the switch is on, the apply role could call every tool, the internal metrics too.
- `UntagResource` is left out everywhere. The lab's three tags never change, and the fragment has to stay small.
- `ManageResourceScopedPolicy` comes from Brief 6 without a written reason. Try the first apply without it if
  characters are short.

## Resource patterns

| Pattern | Matches | Why a pattern |
|---|---|---|
| `gateway/rl-data-tools-*` | the one data gateway | Gateway IDs are `<name>-<random suffix>`, known only after creation. |
| `policy-engine/rl_data_tools*` | the engine and every policy in it | Policy ARNs are `policy-engine/<id>/policy/<id>`; the wildcard covers `/`. |
| `gateway/${*}`, `policy-engine/${*}` (`TagResource` only) | the placeholder ARN at creation | A create call with tags checks `TagResource` on `gateway/*` before there is an ID. `${*}` is IAM's literal asterisk; a plain `*` would match every gateway. In a template it is written `$${*}`, the one escape the renderer accepts. |
| `table/rl_serve/*`, `userDefinedFunction/rl_serve/*` | everything in the database `rl_serve` | dbt creates the tables. The function ARN is there because Glue checks it when it deletes a database. |
| `${lake_bucket}/serve/*` | the objects of the serving tables | Iceberg data and metadata of `rl_serve` live under this prefix and nowhere else. |
| `delivery:*` | every log delivery in the Region | Delivery IDs are random; sources and destinations are named `rl-data-tools-*`. |

`"Resource": "*"` appears in the fragments only, for `CreateGateway`, `CreatePolicyEngine` and
`ssm:DescribeParameters`, which take no narrower resource; each statement requires the Region, and the create
calls also require the tag `Project = aws-reliability-lab`.

Every S3 statement requires `s3:ResourceAccount`: a bucket ARN names no account (Brief 6).

## What the shared bootstrap has to provide

1. **`iam:PassRole`.** No fragment holds it; Brief 11 owns the one shared statement. For this brief it must let
   `rl-data-ci-apply` pass `role/rl/data/rl-data-tool-metric` to `lambda.amazonaws.com` and
   `role/rl/data/rl-data-gateway` to `bedrock-agentcore.amazonaws.com`.
2. **The Deny guardrails** must let through what the fragments allow: AgentCore on `rl-data-tools-*` and
   `rl_data_tools*` and their creation, the functions `rl-data-tool-metric`, `rl-data-tool-sql` and `rl-data-fn-boundary`, the
   workgroup `rl-data-agent`, the database `rl_serve`, the table `rl-data-agent-budget`, the parameters
   `/rl/data/agent/enabled`, `/rl/data/serve/release`, `/rl/data/gateway/id` and
   `/rl/data/gateway/policy-engine-id`, and the log groups and deliveries above.
3. **Resource policies for the log deliveries** of the gateway. Brief 6 keeps them in its bootstrap
   (`rl-gateway-log-delivery`, `rl-gateway-trace-delivery`), and they match `rl-tools-*` only. The data gateway
   needs the same two for the log group `.../APPLICATION_LOGS/rl-data-tools` and the gateway `rl-data-tools-*`.
4. **State.** `rl-data-ci-apply` and `rl-data-ci-plan` need the key
   `project51/brief-14/14-serve/terraform.tfstate` and its lock file.
5. **dbt.** The fragment covers every call of dbt-athena 1.11.3 on `rl_serve` and `serve/` (checked in the source of
   the adapter on 2026-12-23, not live). The base policy of `rl-data-ci-dbt` has to add:
   - `glue:GetDatabases` and `glue:GetDatabase` on the catalog and `database/*`. dbt lists the databases first, and a
     refusal stops every build.
   - `glue:GetTables` on every database of the project, because dbt lists them all at the start, and `glue:GetTable`
     with `s3:GetObject` and `s3:ListBucket` on what the serving models read: `rl_stg`, `rl_core`, `rl_mart`, `rl_ops`.
   - `athena:StartQueryExecution`, `GetQueryExecution`, `GetQueryResults`, `StopQueryExecution` and `GetWorkGroup` on
     `rl-data-etl`, and reading and writing its results under `etl/`. `tools/serve_release.py` uses the same rights.
   - No `Deny` guardrail may stop the deletion of tables of `rl_serve` and of objects under `serve/`: dbt replaces a
     table by dropping the old one.
6. **One managed policy per fragment of the apply and the plan role** (owner's decision N1 in `brief-11/PLAN.md`, 2026-12-23). A managed policy
   holds 6,144 characters without white space. The apply fragment is the largest; a test keeps it under 6,100.
7. **`s3:ListBucket` on the lake bucket, without a condition on the prefix,** for `rl-data-ci-plan` and
   `rl-data-ci-apply`. `14-serve` reads the bucket through a data source, which sends `HeadBucket`. The stack
   `11-lake` needs the same right, so it belongs to the base policies of Brief 11 and not to a fragment here.

## To verify with the probe or the first apply (PLAN.md A0)

- Whether Athena needs `s3:ListBucket` and `s3:GetBucketLocation` to read an Iceberg table, or
  `s3:GetObject` alone is enough. They are granted for the prefix `serve/` only; remove what is not needed.
- Whether a workgroup with managed query results needs any action beyond `athena:GetQueryResults` to
  read a result.
- Whether `glue:GetDatabase` and `glue:GetTable` are enough for a query on one Iceberg table.
- Whether the six Glue actions of the dbt fragment are enough for dbt to build and replace one. Build twice: only the
  second build renames and drops. If Athena asks for `glue:GetPartitions`, add only that.
- An action that the first apply misses is added on its own, never as a wildcard.
