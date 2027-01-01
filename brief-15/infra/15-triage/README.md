# Stack 15-triage

The evidence tools of the data incident triage: one function behind a new target of Brief 14's gateway, and the five
Cedar policies that let the agent call it. Plan: `brief-15/PLAN.md`, A1 and A2. Contract: `brief-15/docs/interfaces.md`,
section 8. Settings: `docs/lab-settings.md`.

State, 2026-12-31: deployed on 2026-12-30, eight resources, and the next plan was empty. The live decision matrix passed in
`ENFORCE`: 19 of 19 rows as `rl-data-agent`, 3 of 3 as `rl-data-eval` (`brief-15/results/gateway/`). It asked for a batch and a
source that have no rows. In the live triage of 2027-01-01 the model read evidence with these tools: `get_batch_summary`, `get_check_results`.

## What it creates

| Resource | Name | Why it is like this |
|---|---|---|
| Function | `rl-data-tool-evidence` | The five tools. Python 3.12, arm64, 512 MB. 60 seconds, because a call waits for up to six Athena queries, one after another. |
| Log group | `/aws/lambda/rl-data-tool-evidence` | 7 days. Created here, so that it has a retention and goes away with the stack. |
| Gateway target | `evidence` on `rl-data-tools` | The schema is `gateway/tools.schema.json`, so the tools are `evidence___<tool>`. |
| Five Cedar policies | `evidence_get_*` in the engine `rl_data_tools` | Rendered from `gateway/policies/`, the same templates the offline matrix uses. Created after the target, because the analyzer checks a policy against the tools of the gateway. |

The function, its log group and the target come from `brief-14/infra/modules/tool-target`, the module Brief 14 uses for
its own tool.

**It adds to the gateway and never manages it.** The gateway, its mode, the engine, the workgroup `rl-data-agent` and the
switch belong to `brief-14/infra/14-serve`. Nothing here can set a mode; a test holds the exact list of resource types.
The role `rl-data-tool-evidence` comes from the shared bootstrap (`bootstrap/policies/README.md`).

## What it needs first

1. The bootstrap of Brief 11 with this brief's role and its fragments, and with Brief 14's fragments for the CI roles.
   The statement for the gateway's role has to be there before the target is created.
2. `14-serve`, applied, **with the gateway in `ENFORCE`** (step 7 of `brief-14/docs/runbook-owner.md`). Its default is
   `LOG_ONLY`, and there Cedar refuses nothing: every role that may call the gateway could use the new tools. This stack
   cannot see the mode, so the owner looks before approving `apply-15-triage`:
   ```bash
   aws.exe bedrock-agentcore-control get-gateway --region eu-north-1 --gateway-identifier <gateway ID> --query policyEngineConfiguration.mode
   ```
3. For answers, not for the apply: the tables of `rl_ops` (Brief 12) and `rl_raw.events` (Brief 11).

## Inputs

| Variable | Default | Value |
|---|---|---|
| `evidence_package` | `../../build/lambda/rl-data-tool-evidence.zip` | never change it; the zip is built from the checkout |

The IDs of the gateway and the policy engine are not inputs. `ids.tf` reads them from two SSM parameters, because provider 6.75.0 has no data source for AgentCore and the lab does not use `terraform_remote_state`:

| Parameter | Value |
|---|---|
| `/rl/data/gateway/id` | `rl-data-tools-` and 10 random characters |
| `/rl/data/gateway/policy-engine-id` | `rl_data_tools-` and 10 random characters |

`14-serve` writes both, and it is deployed. Without them the plan of this stack fails.

An ARN or the ID of another gateway stops the plan, and so does a missing parameter. The gateway's ARN is built from the ID,
the account and the Region, so it cannot name another gateway. The plan shows both IDs, so its public comment has to mask
them like the account ID. If Brief 14 ever replaces the gateway or the engine, this stack has to be applied again.

## Check

In `brief-15/infra/15-triage`, without AWS access and without the zip:

```
terraform fmt -check -recursive
terraform init -backend=false -lockfile=readonly
terraform validate
terraform test
```

The tests read Brief 14's module, its test helper `tests/grants` and its golden fragments, so they need the whole
repository.
On Windows `-filter` needs a backslash (`-filter='tests\policies.tftest.hcl'`). With a slash Terraform runs nothing and
still ends with exit code 0, so read the number of passed runs: 18 in all.

## Deploy

The shared `terraform.yml` of Brief 11 deploys it, after the owner's approval in the environment `data`. There
`apply-15-triage` follows `apply-14-serve`, and `apply-15-action` follows `apply-15-triage`. Before each approval the owner checks
that the gateway mode is `ENFORCE` (`brief-15/docs/runbook.md`, step 3). The first deployment, or one after a removal:

1. The zip, in `brief-15/`: `python -m gateway.package_lambda evidence`. The plan job and the apply job each build it before
   Terraform starts; the bytes must be the same, or the saved plan does not apply. Without the zip the plan stops.
2. Plan. It adds eight resources and changes nothing else: the function, the log group, the target and five policies.
3. Apply.
4. The live matrix, before anybody counts on the policies: `python -m gateway.live_matrix --profile NAME` in `brief-15/`. It refuses to
   start unless the gateway is in `ENFORCE`, and works with the switch off.

The switch `/rl/data/agent/enabled` is Brief 14's and holds for both briefs. While it is not `true`, every tool answers
`agent disabled`.

## Remove

This stack goes **before** `14-serve`: its target hangs on that gateway. Terraform deletes the policies first, then the
target, the function and the log group with its logs. The owner runs it; nothing outside the stack changes, and the
tools of Brief 14 go on working. To stop the tools without removing anything, set the switch to `false`; that stops the
tools of Brief 14 too.

## Cost

Nothing here runs all the time. An estimate for one tool call, with the prices that
`brief-14/infra/14-serve/README.md` read on 2026-12-23 (not checked for `eu-north-1`):

| Part | Assumed | USD per call |
|---|---|---|
| Athena, 5 USD per TB, at least 10 MB per query | 1 to 6 small queries | 0.00005 to 0.0003 |
| Lambda, 0.5 GB at 0.0000133334 per GB-second | 10 seconds | 0.00007 |
| Policy authorization and gateway call | one each | 0.00003 |
| Logs and spans | as for Brief 14's tool | 0.00001 |
| **Sum** | | **about 0.00016 to 0.0004** |

- A run of the agent makes at most 8 tool calls: about 0.0035 USD, without the model.
- The most one call can cost is about 0.0035 USD: six queries that each reach the workgroup's limit of 100 MB, and the full
  60 seconds.
- The query budget of Brief 14 (`rl-data-agent-budget`) does not count these calls. What limits them is the 8 calls per run
  and the switch.
- The 10 seconds and the size of the queries are guesses until the first live call that finds rows.

## What the first apply showed

- The analyzer accepts the five policies with `FAIL_ON_ANY_FINDINGS`, together with those already in the engine.
- The service accepts the target from this root. It answers with the gateway in `ENFORCE` (the live matrix), and the next plan
  was empty.
- The fragments for the CI roles miss no action for creating the stack. The code of the function was changed on 2026-12-31 and is
  the code of the repository; the live matrix ran before that. Any other change and a removal have not been tried.

Still open:

- Which form of the log group's ARN IAM checks (`bootstrap/policies/README.md`): the fragment names both.
- Whether the gateway waits the full 60 seconds for the function.
- Whether 512 MB is enough for the answers of Athena. In the matrix the function answered, but every query was empty.
