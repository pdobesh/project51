# Stack 14-serve

The serving side of the data product: one database, one limited Athena workgroup, one query budget, and one
gateway through which the data agent reads metrics. Plan: `brief-14/PLAN.md`, A7 and A8. Settings:
`docs/lab-settings.md`.

State, 2026-12-30: the stack is applied and the live matrix passed in `LOG_ONLY` and in `ENFORCE`, the
gateway's mode now. The checks below use a mocked provider.

## What it creates

| Resource | Name | Why it is like this |
|---|---|---|
| Glue database | `rl_serve`, at `serve/` of the lake bucket | The only database the tool role may read. dbt creates the tables. |
| Athena workgroup | `rl-data-agent` | Enforced; a query is cancelled at 100 MB; results stay in Athena's storage, so the tool role needs no S3 write. |
| DynamoDB table | `rl-data-agent-budget` | Queries and bytes per session and per day. Items expire after two days. |
| SSM parameters | `/rl/data/agent/enabled`, `/rl/data/serve/release` | The switch, which starts as `false`, and the release record, which the dbt deployment writes. Terraform sets both once and ignores later changes. |
| SSM parameters for Brief 15 | `/rl/data/gateway/id`, `/rl/data/gateway/policy-engine-id` | The IDs AWS chose for the gateway and the policy engine. The stack `15-triage` reads them by name. Terraform keeps them current. |
| Function | `rl-data-tool-metric` | The tools `describe_dataset` and `query_metric`. 1769 MB for one full vCPU: importing `sqlglot` is slow. |
| Function and target, **off by default** | `rl-data-tool-sql`, `sql` | The tool `run_sql` for arm F of the evaluation. Same role, workgroup and budget as the metric tool. Exists only with `sql_target_enabled`. |
| Function | `rl-data-fn-boundary` | Tries what the tool role must not do. Same role, not behind the gateway, invoked by the owner only (`tools/layers.py`). |
| Gateway and target | `rl-data-tools`, `metric` | AWS_IAM, MCP `2025-11-25`. The target's schema is `gateway/tools.schema.json`. |
| Policy engine and three policies, a fourth with the target `sql` | `rl_data_tools`, `metric_*`, `sql_*` | Rendered from `gateway/policies/`, the same templates the offline matrix uses. |
| Log groups | one for each function, one for the gateway | 7 days. The gateway's log holds the arguments and results of every call. |
| Log and trace delivery | `rl-data-tools-logs`, `rl-data-tools-traces` | Policy decisions are read from the log (`docs/reference-agentcore.md`, section 8). |

It creates no IAM role. The roles come from the shared bootstrap of Brief 11; the ARNs are built from the account
ID and the path `/rl/data/`. The lake bucket comes from `11-lake` and is read by name.

`../modules/tool-gateway` is the gateway with its own targets. `../modules/tool-target` is one target: Brief 15 uses
it from its own root and reads the gateway's ID from `/rl/data/gateway/id`.

## Inputs

| Variable | Default | Change it when |
|---|---|---|
| `policy_mode` | `ENFORCE` | never. `LOG_ONLY` served the first live matrix only; **it never goes back** (PLAN.md, U10). |
| `sql_target_enabled` | `false` | only for the live pass of arm F, and back afterwards. Refused unless `policy_mode` is `ENFORCE`: in `LOG_ONLY` the agent could call free SQL too. |
| `gateway_deliveries` | `true` | only to remove the gateway's log group and deliveries |
| `metric_package`, `boundary_package`, `sql_package` | `../../build/lambda/*.zip` | never; the zips are built from the checkout |

## Check

In `brief-14/infra/14-serve`, without AWS access:

```
terraform fmt -check -recursive ..
terraform init -backend=false -lockfile=readonly
terraform validate
terraform test
```

## Deploy

The shared `terraform.yml` of Brief 11 deploys it after the owner's approval in the environment
`data`. Order:

1. The bootstrap of Brief 11 with the roles and fragments of this brief. It also needs the two resource policies for
   the log deliveries (`bootstrap/policies/README.md`).
2. `11-lake`. Without the lake bucket the plan stops at the data source.
3. The zips, in `brief-14/`: `python -m tools.package_lambda metric boundary --download`, with `sql` too while
   `sql_target_enabled` is true. CI always builds all three, in the plan job and in the apply job; the bytes must be
   the same, or the saved plan does not apply.
4. This stack. It comes before the first build of the serving layer, because it creates `rl_serve` and the release
   parameter.
5. The dbt deployment builds the tables and writes the release. Until then `query_metric` answers `release_unknown`.
6. The owner sets `/rl/data/agent/enabled` to `true`. The function reads it again within 10 seconds.
7. Live matrix in `ENFORCE`, then the layer table.

In `LOG_ONLY` Cedar refuses nothing: a role that may call the gateway can read the internal metrics too.

## Destroy

After Brief 15's stack (its target hangs on this gateway) and before `12-ingest` and `11-lake`:

1. Set the switch to `false`.
2. `DROP TABLE` for every table of `rl_serve`, then empty `serve/`. If the database goes first, Glue forgets the tables
   and their files stay in the bucket.
3. Destroy this stack. Terraform's order is policies, target, gateway, engine, then the rest. The workgroup goes with
   its query history (`force_destroy`), and the budget and all four parameter values are lost.

## Cost

Nothing here runs all the time. The estimate is for one `query_metric` call and assumes: a query that scans less than
10 MB, 3 seconds of function time, 5 KB of logs and 10 KB of spans.

| Part | Price used | USD per call |
|---|---|---|
| Athena, billed for at least 10 MB per query | 5 per TB | 0.000050 |
| Lambda, 1.769 GB for 3 s, plus the request | 0.0000133334 per GB-second, 0.20 per million | 0.000071 |
| Policy authorization | 0.000025 per request | 0.000025 |
| Gateway call | 0.005 per 1,000 | 0.000005 |
| DynamoDB, 6 write units (one transaction on two items, two updates) | 0.625 per million | 0.000004 |
| Logs 0.50 and spans 0.35 per GB | | 0.000006 |
| **Sum** | | **about 0.00016** |

- One live evaluation, about 1,000 queries: about 0.16 USD, without the model.
- The day limit of the budget (2,000 queries, 20 GB scanned) caps the queries of one day at about 0.42 USD: at most
  40 GB billed by Athena, because the 10 MB minimum comes on top of the counted bytes, and 0.22 USD for the rest.
  `describe_dataset` and refused calls are not counted by the budget; each costs less than a query.
- A cancelled query is billed for what it scanned: about 100 MB, or 0.0005 USD.

How sure the prices are:

- Read on the AWS pricing pages on 2026-12-23: every price in the table. The pages show US East (N. Virginia) or name
  no Region. Only the Athena price is
  confirmed for `eu-north-1` (`evals/data_qa/pricing.json`); **the others are not**, expect them to be a little higher.
- **Not checked:** that managed query results cost nothing, that Glue stays in its free tier, that Standard SSM
  parameters are free, and the S3 storage under `serve/` (it belongs to `11-lake`).
- The free tiers of Lambda, DynamoDB and CloudWatch are not subtracted.
- The 3 seconds, 5 KB and 10 KB are guesses until the first live run.

## What only the first apply will show

Written before the first apply. On 2026-12-30 the stack is applied and the gateway answers; the points below have not
been gone through one by one since.

- Whether AgentCore can still be created on the account's plan (probe A0 answers first).
- Whether the service accepts `filters`, an object with nested arrays, and whether a second plan is then empty. No tool
  of the lab had a nested schema so far. If it is refused, decision D4 applies: `filters` becomes an array of strings.
- Whether the analyzer accepts the policies with `FAIL_ON_ANY_FINDINGS`.
- Whether the gateway passes a session ID to the function (PLAN.md, O5).
- Whether the bootstrap fragments miss an action: the tests compare the names with the golden policies, not what the
  provider really calls. One is known: the data source of the lake bucket sends `HeadBucket`, so the plan and the
  apply role need `s3:ListBucket` on that bucket without a prefix condition. It is not in the fragments of this brief;
  the base policies of Brief 11 have to give it.
- The cold start of `rl-data-tool-metric`: 3.3 s of CPU time for the imports on a laptop.
- Whether destroying the gateway needs `DeleteWorkloadIdentity` (first destroy).
