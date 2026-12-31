# Reference: AgentCore Gateway and Policy in this lab

> **Approved by the owner on 2026-12-31.** Proposed by Brief 14 on 2026-12-23, corrected after the live runs of 2026-12-30. It
> stays in this folder, because other files cite this path. What is marked **NOT VERIFIED** stays open (section 13).

For the sessions of Briefs 13, 14 and 15 and for the owner: what is known about the AgentCore gateway and its
policy engine, so that nobody has to read Briefs 6 and 7 again. It covers Gateway and Policy only, not Runtime,
Memory or Registry.

## 0. How to read it

Every statement carries one label. They are not interchangeable.

| Label | Meaning |
|---|---|
| **LIVE** (date, source) | Seen on the lab's own account in an earlier brief. True for that day and that setup. |
| **DOCS** (link) | Stated by AWS or HashiCorp documentation. Read on 2026-12-23 **as search summaries of the pages, not as the full pages**; read the page itself before a decision depends on one word of it. |
| **MODEL** | Read offline from an installed package: the AWS API model in botocore (boto3 1.45.0, `bedrock-agentcore-control` 2023-06-05) or the schema of the Terraform AWS provider 6.75.0. It says which input is accepted in form, not how the service behaves. |
| **NOT VERIFIED** | Nobody has seen it and no source was found. |
| **Conclusion** | Our reasoning from the labelled facts next to it. |

Short names of the local sources: `P46` = `project46` (Brief 6), `P47` = `project47` (Brief 7, branch `main`),
`P48` = `project48` (Brief 8), `P50` = `project50`. `obs` = `docs/observations.md`. AWS developer guide pages are
linked by file name; they all sit under `https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/`.

## 1. If you read only one page

1. A call passes IAM, then the gateway (input schema and Cedar), then the tool function. Only the function's own
   checks return a tool result with an error code. The layers before it return protocol errors (section 2).
2. IAM and Cedar refusals share the JSON-RPC code `-32002`. Tell them apart by the HTTP 403 and by the text.
3. A missing required argument is refused in both modes, but **the message differs**: a validation error in
   `LOG_ONLY`, a policy denial in `ENFORCE`. An argument that no policy reads stays a validation error in `ENFORCE`
   (**LIVE**, 2026-12-30, row 30 of `results/data-agent/matrix/enforce-rl-data-agent-2026-12-30T140616.json`).
4. The mode belongs to the gateway. Setting `rl-data-tools` back to `LOG_ONLY` for Brief 15 would also switch off
   enforcement for Brief 14's tools.
5. The function is not told who is calling. Identity decisions belong in IAM and Cedar.
6. The gateway's application log stores arguments and results. Never put a secret in either.
7. Cedar can check nested objects and arrays, but it cannot loop over an array or use regular expressions.
8. The role that creates a Cedar policy needs `InvokeGateway` on that gateway.
9. Adding a target changes what `tools/list` returns. An agent that expects an exact list stops working.

## 2. The request path, and who refuses what

The caller signs MCP over HTTP with SigV4 (service name `bedrock-agentcore`) and sends it to
`https://<gateway-id>.gateway.bedrock-agentcore.eu-north-1.amazonaws.com/mcp`. **LIVE** (2026-12-15, `P46` PLAN A5)

| Layer | Refuses | What the caller sees | Function called? | Label |
|---|---|---|---|---|
| IAM | A caller without `bedrock-agentcore:InvokeGateway` on the gateway | HTTP 403 already on `initialize`; code `-32002`, "Authorization error - Insufficient permissions". Names neither the action nor the resource. No policy decision is logged. | No | **LIVE** (2026-12-15 and 2026-12-18, `P46` obs; `P47` matrix row 13) |
| Input schema, `LOG_ONLY` | A missing required argument | `ValidationException`, "Missing required field(s): …". The engine logs a DENY for the same call. | No | **LIVE** (2026-12-17, `P46` obs B6; matrix row 8) |
| Input schema, `ENFORCE` | The same call | Code `-32002`, "Tool Execution Denied: …", with the engine's reason "Property … is missing but required". No `ValidationException`. | No | **LIVE** (2026-12-18, `P47` `results/gateway/matrix-2026-12-18-enforce.json`, row 8) |
| Cedar, `ENFORCE` | A call that no `permit` covers, or that a `forbid` matches | Code `-32002`, "Tool Execution Denied: Tool call not allowed due to policy enforcement [reason]". The usual reason is "No policy applies to the request (denied by default)." | No | **LIVE** for the missing `permit` (2026-12-18, `P47`); **DOCS** for `forbid` (`use-gateway-with-policy.html`) |
| Cedar, `LOG_ONLY` | Nothing | The normal answer of the function. The DENY is only in the log. | **Yes** | **LIVE** (2026-12-17, `P46` obs B5) |
| Tool function | Whatever its code checks, the kill switch included | A normal tool result with the function's own error body, for example `{"error": "bad_source", …}` | Yes | **LIVE** (2026-12-17 and 2026-12-18) |

- What the gateway does with a **wrong type** (`limit` as a string) or an **undeclared argument at the top level** is
  **NOT VERIFIED**. No page was found, and the live matrices had no such row. Until it is seen, the function must
  refuse both itself. An undeclared key inside a nested object is passed on (section 4).
- The order "schema, then Cedar" is **NOT VERIFIED**. The documentation found does not state it. In both modes the
  engine evaluated the call with the missing argument, so the schema check does not run instead of Cedar.
- A gateway in `ENFORCE` whose policies do not exist yet refuses everything. **DOCS**
  (`policy-understanding-cedar.html`: an engine without policies denies). Brief 6 planned with it; that anyone saw it
  live is **NOT VERIFIED**.

`tools/list` is a separate decision, `PartiallyAuthorizeActions`. **DOCS** (`example-policies.html`): each caller sees
only the tools it may use. **LIVE**: the span of `tools/list` has `allowed_tools` and `denied_tools` (2026-12-17,
`P46` obs), and a caller with a permit sees a newly added tool (2026-12-21, `P48` PLAN). That a caller **without** a
permit does not see the tool has not been recorded: **NOT VERIFIED**. For a tool whose permit depends on arguments,
the listing cannot know them; the final decision falls at the call. **DOCS** (`use-gateway-with-policy.html`)

## 3. Names and identifiers

| Thing | Form | Label |
|---|---|---|
| Gateway name | Letters, digits, single hyphens, up to 48 characters | **MODEL** |
| Gateway ID | `<name>-<10 lowercase letters or digits>` | **MODEL**; **LIVE** (2026-12-15) |
| Gateway ARN | `arn:aws:bedrock-agentcore:eu-north-1:111122223333:gateway/<gateway-id>` | **LIVE** |
| Target name | Letters, digits, single hyphens, up to 100 characters. **No underscore.** | **MODEL** |
| Tool, as seen by callers and by Cedar | `<target>___<tool>` (three underscores), for example `metric___query_metric` | **LIVE** (2026-12-15); **DOCS** (`gateway-add-target-lambda.html`) |
| Engine and policy name | A letter, then letters, digits and underscores, up to 48. **No hyphen.** | **MODEL** |
| Engine ARN | `…:policy-engine/<name>-<10 characters>` | **MODEL**; **LIVE** (2026-12-15) |
| Policy ARN | `…:policy-engine/<engine-id>/policy/<name>-<10 characters>` | **MODEL** |

- The ID suffix is random, so a policy, which must name the gateway's ARN, can be rendered only after the gateway
  exists. **Conclusion** from the forms above and section 6.
- A policy name is unique in the account and cannot be changed. **MODEL** (the field's description)
- Policies and targets take no tags; gateways and engines do. **MODEL**; **LIVE** (`P46` PLAN B3)
- MCP versions the gateway accepted: `2025-03-26`, `2025-06-18`, `2025-11-25`, `2026-07-28`. The lab pins
  `2025-11-25`, the newest with the `initialize` handshake. **LIVE** (2026-12-15, `P46` PLAN A5)

## 4. The target's tool schema

| Question | Answer | Label |
|---|---|---|
| Keywords | `type`, `properties`, `required`, `items`, `description`, and nothing else | **MODEL**; **DOCS** (`gateway-add-target-api-target-config.html`) |
| Types | `string`, `number`, `integer`, `boolean`, `object`, `array` | **MODEL** |
| Not available | `enum`, `pattern`, `minimum`, `maximum`, `additionalProperties` | **MODEL** (absent from the structure) |
| Nesting | The definition is recursive: objects in objects, arrays with `items` | **MODEL** |
| Per tool | `name`, `description` and `inputSchema` are required, `outputSchema` is optional | **MODEL** |
| Where it lives | Inline or an S3 object | **MODEL**; **DOCS** |

Because `enum` and ranges are missing, allowed values can live only in Cedar and in the function. **Conclusion**

**Nested schemas in Terraform.** **MODEL** (provider 6.75.0, `terraform providers schema -json`, 2026-12-23):

- A first-level `property` takes an `items` block and nested `property` blocks.
- A second-level `property` has **no `items` block**. It takes `items_json` or `properties_json`, which are JSON
  strings.
- So Brief 14's input can be written: `dimensions` as `property { type = "array", items { type = "string" } }`, and
  each key of `filters` as a second-level `property { type = "array", items_json = jsonencode({ type = "string" }) }`.
- An issue reports that the provider's own examples use `items` at the second level, where it is not supported.
  **DOCS** (<https://github.com/hashicorp/terraform-provider-aws/issues/50391>)
- An issue reports a read error on tool schemas in provider 6.35. Whether 6.75.0 has it is **NOT VERIFIED**.
  **DOCS** (<https://github.com/hashicorp/terraform-provider-aws/issues/46774>)

The service accepts a nested object: `filters` of `query_metric` reached the function and was used. **LIVE** (2026-12-30,
`results/data-agent/matrix/`, row 5). An undeclared key inside it is passed on, and the function refuses it (row 24). That a second
plan shows no change and that Cedar sees the nested values are **NOT VERIFIED**: no saved result says so.

## 5. What the Lambda receives

- The event holds the tool's arguments and nothing else. **LIVE** (`P46`, tool functions); **DOCS**
  (`gateway-add-target-lambda.html`)
- The tool name is in `context.client_context.custom["bedrockAgentCoreToolName"]`, as `<target>___<tool>`. The
  handler removes the prefix itself. **LIVE**; **DOCS** (same page)
- The other documented keys are the message version, AWS request ID, MCP message ID, gateway ID and target ID.
  **DOCS** (same page)
- **There is no caller identity.** No documented key carries one (**DOCS**) and the lab's functions had none
  (**LIVE**). The function sees the gateway's role as its invoker.
- **Conclusion:** an argument such as `session_id` is what the caller claims. It can label a budget or a log line,
  but it cannot prove identity.
- The kill switch is ours, in the function: it answers `{"error": "agent disabled", "retryable": false}`. The flag
  is cached for 10 seconds, so wait that long after switching. **LIVE** (2026-12-18, `P47`)

## 6. Cedar

**The form of a policy.** **LIVE** (accepted 2026-12-17, `P46`); **DOCS** (`policy-core-concepts.html`)

```cedar
permit (
  principal is AgentCore::IamEntity,
  action == AgentCore::Action::"metric___query_metric",
  resource == AgentCore::Gateway::"arn:aws:bedrock-agentcore:eu-north-1:111122223333:gateway/rl-data-tools-abcdefghij"
)
when { principal.id == "arn:aws:sts::111122223333:assumed-role/rl-data-agent" && context.input.limit <= 50 };
```

**The principal.**

- `principal.id` was `arn:aws:sts::<account>:assumed-role/<role>`, **without the session name**. **LIVE**
  (2026-12-17 and 2026-12-18 for the role `rl-triage`, 2026-12-30 for `rl-data-agent`)
- The documentation speaks of the caller's IAM ARN and says nothing found about the session name. **DOCS**
  (`policy-common-patterns.html`)
- For a role that runs in Runtime the string has not been recorded; the calls themselves were decided as expected
  (2026-12-22, `P47`). **NOT VERIFIED**
- **Conclusion:** accept both forms, exact and followed by `/*`, as Briefs 6 and 14 do.

**Rules of evaluation.**

- Default deny; a `forbid` beats any `permit`. **DOCS** (`use-gateway-with-policy.html`)
- Reading an argument that is absent is an evaluation error, the policy does not apply and the call is denied with
  no determining policy. **LIVE** (2026-12-17, `P46` obs B6)
- An optional argument must therefore be tested with `has` before use; otherwise the policy is refused at creation.
  **DOCS** (`policy-schema-constraints.html`)

**How JSON types arrive in Cedar.** **DOCS** (`policy-schema-constraints.html`, `policy-limitations-section.html`)

| JSON type | Cedar type | Consequence |
|---|---|---|
| `string` | String | `==`, `like` with `*`; no regular expressions |
| `integer` | Long | `<`, `<=`, `>`, `>=` work |
| `number` | Decimal | `<` and `>` do **not** work; use `.lessThan(decimal("…"))` and similar, 4 decimal places |
| `boolean` | Bool | |
| `object` | Record | `context.input.filters.drill`; `has` for optional keys |
| `array` | Set | `.contains`, `.containsAll`, `.containsAny`; order and duplicates are lost |

**The analyzer.**

- `validationMode` is `FAIL_ON_ANY_FINDINGS` (default) or `IGNORE_ALL_FINDINGS`. **MODEL**
- The first also refuses policies that are too permissive, too restrictive or without effect, judged over the whole
  engine. The second still runs the schema checks. **DOCS** (`policy-create-update-validation.html`)
- All four policies of Brief 6 passed with `FAIL_ON_ANY_FINDINGS`. **LIVE** (2026-12-17)
- A policy that names an undeclared tool or argument is refused, so the target must exist first. **DOCS** (same
  page). In Terraform that needs `depends_on` on the target. **LIVE** (`P46`)
- Creation is asynchronous: the API accepts the policy and its status may later become `CREATE_FAILED`. **DOCS**

**What Cedar cannot see or do.**

- The function's answer, the caller's prompt, or anything not in the arguments. For ordinary policies only
  `context.input` is available. **DOCS** (`policy-limitations-section.html`)
- Apply a condition to each object in an array, or use a wildcard in an action name. **DOCS** (same page)
- Know what a value means in the semantic layer, for example whether a dimension belongs to a metric. That is the
  compiler's work. **Conclusion**

`cedarpy` is a good offline check, but its Cedar release may differ from the one in AgentCore (`P46` PLAN B4). The
matrix agreed with the live gateways on every row, 15 of 15 in `ENFORCE`. **LIVE** (2026-12-18, `P47`)

## 7. LOG_ONLY and ENFORCE

- The mode is part of the gateway's `policyEngineConfiguration` (`arn` and `mode`, both required). It is not a
  property of the engine or a target. **MODEL**
- One engine attached to two gateways ran in two modes at once. **LIVE** (2026-12-17, `P46`). The API reference
  says an engine serves one gateway. **DOCS**
  (<https://docs.aws.amazon.com/bedrock-agentcore-control/latest/APIReference/API_PolicyEngine.html>). The two
  **contradict**; use one engine per gateway and the question does not arise.
- Sources disagree on the default mode (the API and CLI pages say `ENFORCE`, the CDK pages `LOG_ONLY`). **DOCS**.
  Always set it; Terraform requires it. **MODEL**
- A single **policy** also has a mode, `enforcementMode`: `ACTIVE` (default) or `LOG_ONLY`. **MODEL**. The gateway's
  mode has precedence: in a `LOG_ONLY` gateway nothing is refused. In an `ENFORCE` gateway a `LOG_ONLY` policy is
  evaluated and logged only. **DOCS** (`policy-enforcement-modes.html`, `policy-test-a-policy.html`)
- The Terraform resource `aws_bedrockagentcore_policy` 6.75.0 has **no argument for it**. **MODEL**

**What this means for `rl-data-tools`, shared by Briefs 14 and 15.** **Conclusion**

- After the switch to `ENFORCE` the gateway stays there. A return to `LOG_ONLY` for new tools would let every
  denied call of Brief 14 through, the internal metrics included.
- New tools do not need `LOG_ONLY` to be safe: without a permit they are refused.
- A `LOG_ONLY` permit does not make a tool usable in an `ENFORCE` gateway; its calls stay denied. The per-policy
  mode suits a new `forbid`, whose effect one wants to see first.
- To try new policies without risk, use a separate gateway with its own engine, or the offline matrix.
- Brief 15 can add its targets and permits from its own Terraform root. Brief 8 did that on Brief 6's gateways, with
  the gateway IDs as input. **LIVE** (2026-12-18, `P48` PLAN phase 4)
- Brief 14's stack `14-serve` owns the gateway resource and its mode (brief-14/PLAN.md, U10). After `ENFORCE` the mode
  does not go back.
- An agent must accept tools it does not know. In Brief 7 an agent that required an exact list ended every run with
  `gateway_error` after Brief 8 added a tool. **LIVE** (2026-12-22, `P47` PLAN)

## 8. Where a decision is recorded

| Place | What is there | Label |
|---|---|---|
| Application log (delivery `APPLICATION_LOGS` to CloudWatch Logs) | Events `Policy evaluation completed` and `Policy evaluation denied request` with decision, reason, determining policies, engine, latency and **the caller**. The only place that names the caller. | **LIVE** (2026-12-17, 2026-12-18) |
| Spans (`aws/spans`), `ENFORCE` | `AgentCore.Policy.AuthorizeAction` with `aws.agentcore.policy.authorization_decision` = `ALLOW` or `DENY`, and the reason. No caller. | **LIVE** (2026-12-18, `P47`); **DOCS** (`observability-policy-metrics.html`) |
| Spans, `LOG_ONLY` | The value is `LOG_ONLY_ASYNC`, so the decision cannot be read | **LIVE** (2026-12-17, `P46` obs) |
| Metrics, namespace `AWS/Bedrock-AgentCore` | `AllowDecisions`, `DenyDecisions`, with the dimension `Mode` among others | **LIVE** (2026-12-17); **DOCS** (same page) |
| CloudTrail | Control-plane calls, for example a refused `PutDeliverySource` | **LIVE** (2026-12-17, `P46` PLAN B5) |

- **Contradiction:** the documentation says the application log holds no policy decisions
  (`observability-gateway-metrics.html`, **DOCS**). The lab's log had them on both days (**LIVE**). It is undocumented
  behaviour and may change; the live matrix depends on it.
- **The application log keeps the request body (arguments) and the response body (tool result).** **LIVE**
  (2026-12-17). The lab keeps it for 7 days. Everything `query_metric` returns, and every filter value an agent
  sends, is readable by anyone who may read that log group.
- Do not use the metric as a count of refusals: `DenyDecisions` showed 4 for 5 denied calls. The missing one is
  probably the evaluation error; this was not checked. **LIVE** (2026-12-18, `P47`)
- An IAM refusal leaves no policy decision anywhere. **LIVE** (2026-12-15)

## 9. IAM

**To create and change** (the role that runs Terraform)

| Need | Label |
|---|---|
| `CreateGateway` and `CreatePolicyEngine` have no resource type: `"Resource": "*"`, narrowed by `aws:RequestedRegion` and `aws:RequestTag/…` | **LIVE** (`P46`); **DOCS** ([service authorization reference](https://docs.aws.amazon.com/service-authorization/latest/reference/list_bedrock-agentcore.html)) |
| **Create-time placeholder ARN:** creating with tags also checks `TagResource` on the literal `gateway/*` and `policy-engine/*`, before an ID exists. A statement on `gateway/<name>-*` does not match. Use `gateway/${*}` in the policy, written `$${*}` in a Terraform template, with tag conditions. | **LIVE** (denied 2026-12-15 and 2026-12-16, fixed after) |
| `CreateWorkloadIdentity` on `workload-identity-directory/default` and on `…/workload-identity/<gateway name>-*`. The gateway creates it with the **caller's** credentials and ends as `FAILED` without it. | **LIVE** (2026-12-15) |
| **`InvokeGateway` on the gateway, for the role that creates or updates Cedar policies.** Without it the policy ends as `CREATE_FAILED`, "Insufficient permissions to call gateway". | **DOCS** (`policy-permissions.html`). The apply role of Brief 6 always had it, so the failure was never seen. |
| `ManageResourceScopedPolicy` on the gateway | Held by Brief 6's apply role (**LIVE**). Whether it is needed is **NOT VERIFIED**. |
| `iam:PassRole` for the gateway's role | **LIVE**; **DOCS** (service authorization reference) |
| `AllowVendedLogDeliveryForResource` on the gateway, plus the `logs:` delivery actions | **LIVE** (denied 2026-12-17). The documentation lists it for other resources only, and the IAM simulator answers wrongly for a gateway. |
| `DeleteWorkloadIdentity` to destroy a gateway | **NOT VERIFIED** (the only deletion so far was made as administrator) |

**Conclusion:** the apply role passes IAM on the gateway, so only Cedar stops it from calling tools. It must be in no
permit, and the matrix should have a row for it. In `LOG_ONLY` it can call every tool.

**To call:** `bedrock-agentcore:InvokeGateway` on the gateway's ARN. AWS's `ReadOnlyAccess` does not contain it.
**LIVE** (2026-12-15)

**To read** (plan and trust roles): `ListGateways` and `ListPolicyEngines` on `*` with a Region condition;
`GetGateway`, `ListGatewayTargets`, `GetGatewayTarget`, `GetPolicyEngine`, `ListPolicies`, `GetPolicy` and
`ListTagsForResource` on the resources. **LIVE** (`P46`, plan role)

**The gateway's own role**

- Permissions: `lambda:InvokeFunction` on each function, and `GetPolicyEngine`, `AuthorizeAction` and
  `PartiallyAuthorizeActions` on the engine and the gateway. **LIVE**; **DOCS** (`policy-permissions.html`)
- Trust: `bedrock-agentcore.amazonaws.com`, with `aws:SourceAccount` and an `aws:SourceArn` like
  `…:gateway/<name>-*`. **LIVE**; **DOCS** (`gateway-prerequisites-permissions.html`)
- In one account the function needs no resource policy. **LIVE** (`P46`)
- Every new target needs its function added to this role. Brief 15's functions must be added by whoever owns the
  role. **Conclusion**

## 10. Terraform

| Resource | Note | Label |
|---|---|---|
| `aws_bedrockagentcore_gateway` | `authorizer_type = "AWS_IAM"`, `protocol_type = "MCP"`, one pinned MCP version, `policy_engine_configuration { arn, mode }` | **LIVE** (`P46`) |
| `aws_bedrockagentcore_gateway_target` | Lambda target with an inline schema; `credential_provider_configuration { gateway_iam_role {} }` | **LIVE** (`P46`) |
| `aws_bedrockagentcore_policy_engine` | Name with underscores | **LIVE** (`P46`) |
| `aws_bedrockagentcore_policy` | `definition { cedar { statement } }`, `validation_mode`; no `enforcement_mode` | **LIVE**; **MODEL** |
| `aws_cloudwatch_log_delivery_source`, `_destination` and `aws_cloudwatch_log_delivery` | `APPLICATION_LOGS` to a log group, `TRACES` to X-Ray | **LIVE** (2026-12-17) |

- Provider: `>= 6.75.0, < 7.0.0`, locked at 6.75.0, as in the lab settings.
- Order: gateway and engine, then targets, then policies. **LIVE** (`P46`, `depends_on`)
- The `exception_level` argument has one value, `DEBUG`. The lab leaves it out. **MODEL**; `P46`

## 11. Region and plan

**`eu-north-1`.**

- Gateways, targets, engines and policies were created and used there. **LIVE** (2026-12-15 to 2026-12-22)
- Policy is generally available in 13 Regions, Stockholm among them. **DOCS**
  (<https://aws.amazon.com/about-aws/whats-new/2026/03/policy-amazon-bedrock-agentcore-generally-available/>)
- Policy is on the list of features that use cross-Region inference, with Stockholm in the Europe group. **DOCS**
  (`cross-region-inference.html`). That this concerns only writing policies from natural language is **NOT
  VERIFIED**. Write Cedar by hand and do not call `StartPolicyGeneration`.

**The Free plan: an open contradiction. The probe decides, not this document.**

| Source | Says | Label |
|---|---|---|
| AWS account guide, services for new sign-ups | AgentCore is on the list | **DOCS** (<https://docs.aws.amazon.com/accounts/latest/reference/supported-services-sign-up-new.html>) |
| AWS Free Tier page | AgentCore is marked "Paid plan exclusive" | **DOCS** (<https://aws.amazon.com/free/>); also found by the plan review, finding R-D |
| Brief 6 | A gateway and an engine were created on the lab's account, noted then as a Free plan account | **LIVE** (2026-12-15) |
| Brief 11 | The account is on the Free plan and active | **LIVE** (2026-12-23, `brief-11/PLAN.md` 10.1) |

Settled by the first apply of `14-serve`: the gateway `rl-data-tools` and its engine were created on this account and answer.
**LIVE** (2026-12-30, `results/data-agent/matrix/`).

## 12. Prices and quotas

**Prices.** **DOCS** (<https://aws.amazon.com/bedrock/agentcore/pricing/>). That they apply unchanged to
`eu-north-1` is **NOT VERIFIED**.

| Item | USD |
|---|---|
| Gateway calls (`ListTools`, `InvokeTool`, `Ping`) | 0.005 per 1,000 |
| Policy authorization | 0.000025 per request |
| Search calls | 0.025 per 1,000 (the lab does not use search) |
| Tool indexing for search | 0.02 per 100 tools per month (not used) |

Lambda, Athena, CloudWatch Logs and X-Ray are billed separately.

**Quotas that could matter.** **DOCS** (`bedrock-agentcore-limits.html`), except where noted. None was tested.

| Quota | Value |
|---|---|
| Targets per gateway / tools per target | 100 / 1,000 |
| Inline tool schema / schema in S3 | 1 MB / 10 MB |
| Tool call: time limit / payload | 15 minutes / 6 MB |
| Tool calls and listings | 2,000 per second |
| Policy authorization | 40 per second |
| Concurrent target changes per gateway | 5 |
| Policies per engine | 1,000 |
| One policy statement | 35 to 10,000 characters (**MODEL**) |
| Cedar schema per engine | 400 KB (`policy-limitations-section.html`) |

The policy limit is the lowest rate in the path; an evaluation run with parallel sessions meets it first.
**Conclusion**

## 13. Open questions

| # | Question | Who can answer, and how |
|---|---|---|
| 2 | Is a second Terraform plan with a nested schema empty, and does Cedar see the nested values? | Owner: the plan of `14-serve` in a run of `terraform.yml`; a policy on a nested value |
| 3 | What happens to an undeclared key at the top level, and to a wrong type? | Owner: live matrix, in both modes |
| 4 | What is `principal.id` for a role in Runtime? | Owner: application log after a call from Runtime |
| 5 | Is a tool hidden from a caller without a permit in `tools/list`? | Owner: `tools/list` as two roles in `ENFORCE` |
| 7 | Is `ManageResourceScopedPolicy` needed? | Owner: an apply without it. Low value, can stay open. |
| 8 | Does destroying a gateway need `DeleteWorkloadIdentity`? | Owner: first destroy of `14-serve` |
| 9 | Do the prices hold in `eu-north-1`? | Anyone: the pricing page with the Region chosen; owner: the first bill |

## 14. Corrections

When a live run answers a question or contradicts a line here, change the label, add the date and the result file,
and remove the row from section 13. Do not turn **DOCS** or **MODEL** into **LIVE** without a saved result.
