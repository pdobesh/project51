# ADR 0004: The agent asks for a metric, it does not write SQL

Date: 2026-12-23. Status: **draft, waits for the owner and for results.** Only the owner accepts it.

Status, 2026-12-31: still a draft. The stack is applied, `rl_serve` is released and the live matrix passed in
`LOG_ONLY` and in `ENFORCE`. The six layer attempts were stopped as expected. There is no agent run or evaluation yet. The text
below is as of 2026-12-23 where it says what has not happened.

Nothing here is measured. The stack is not deployed, no model has answered a question, 30 of the 40 questions are
drafted and not reviewed, and the other 10 are not written. Where the text says what a control does, it describes the code and its offline tests.

## Context

The marts of Briefs 11 and 12 become a data product that an agent may ask. Two failures matter most:

- **A confident wrong number.** SQL written by a model can run without an error and still be wrong: a missing filter, a
  join that doubles rows, a sum that must not be added up. The reader cannot see it.
- **Too much access.** What the agent can reach must not depend on what the model writes, or on text it read in a row.

## Decision

1. **Typed requests.** The agent has two tools, `describe_dataset` and `query_metric`. A request holds a metric,
   dimensions, filters, a start, an end and a limit. No argument takes SQL
   ([gateway/tools.schema.json](../../gateway/tools.schema.json)).
2. **One file defines the meaning.** [semantic/rl_semantic.yaml](../../semantic/rl_semantic.yaml) holds every metric,
   its expression and what may be combined with it. The tool schema and the lists in the Cedar policies are generated
   from it, and the compiler reads it.
3. **Code writes the SQL.** [semantic/compile.py](../../semantic/compile.py) turns a request into one `SELECT` with a
   date range and a `LIMIT`. Names come from the semantic file. Filter values and dates are bound parameters. What the
   file does not define is refused.
4. **Serving tables, not views.** `rl_serve` holds tables with only the columns an agent may see. An Athena view is not
   a boundary: its caller also needs access to the tables under it. With tables, IAM can end at `rl_serve` and `serve/`.
5. **Controls stand outside the model:** IAM, the gateway's schema check, Cedar, a switch, the compiler, a query
   budget and the scan limit of the workgroup. The first answer below lists them in order.

### What the Cedar policies see

| They decide on | They do not decide on |
|---|---|
| the caller's role and the tool | SQL: there is none in a request, and Cedar could not read it |
| the metric: public metrics for `rl-data-agent`, all for `rl-data-eval` | whether a dimension belongs to that metric (compiler) |
| the dimensions: a subset of all dimensions in the file | the filters: names and values (compiler) |
| the limit: 1 to 50 | the dates, the session ID, and how much was already used (compiler, function, budget) |

The left side is all that the three templates of the metric tool in [gateway/policies/](../../gateway/policies/) read. In `LOG_ONLY` the
gateway refuses nothing on their word. The function does not know its caller, so until `ENFORCE` the role
`rl-data-agent` can read the internal metrics too.

## Alternatives

| Alternative | For it | Why not |
|---|---|---|
| Free SQL, with a parser as guard | answers many more questions | A parser can prove that a query only reads. It cannot prove that it means what was asked. The brief keeps it as arm F, for the evaluation only; behind the same gateway (`gateway/functions/sql/`). Its target is off by default, exists only in `ENFORCE`, and only `rl-data-eval` may call it. |
| Views for the agent | no second copy of the data | The role would need the base tables, so IAM would no longer be the boundary. |
| Text to SQL with a semantic layer | flexible, and the metrics are defined once | The brief notes that the dbt Semantic Layer does not list Athena, and that structured-data knowledge bases need Redshift and are not offered in this Region. A model that still writes SQL around the definitions can still get the rest wrong. |
| Templates only, no model | no invented request, no model cost | It answers only the wordings it knows. It is arm T of the evaluation, so the comparison will show what the model adds. |

## Exception: arm F runs SQL that a model wrote

The rule of this lab is that no tool runs a model's SQL. Arm F breaks it on purpose, because the brief asks for the
comparison. The exception holds only as long as all of this is true:

| Condition | Enforced by |
|---|---|
| for the evaluation only | the Cedar policy [sql_run_sql_eval](../../gateway/policies/sql_run_sql_eval.cedar.tftpl): `rl-data-eval` and nobody else |
| off by default | `sql_target_enabled = false` in [variables.tf](../../infra/14-serve/variables.tf) |
| never in `LOG_ONLY` | the validation of the same variable |
| one `SELECT` over `rl_serve` | the data: the IAM role of the function, which reads nothing else and has no S3 write. One `SELECT`: [guard.py](../../gateway/functions/sql/guard.py), whose header lists the known gaps |
| turned off after the pass | the owner, step 11a of the [runbook](../runbook-owner.md). Nothing enforces it |

The security check of the repository rates such a tool as BLOCK. The owner accepted the exception under these conditions
on 2026-12-24. A change of a condition needs a new decision.

## Consequences

- A new kind of question needs a change of the semantic file, with review. That is slower than a query, on purpose.
- The semantic file is an input of the configuration hash
  ([config_inputs.yaml](../../evals/data_qa/config_inputs.yaml)). Any change of it needs a new live run.
- The tables exist twice, and they are as old as the last dbt build. Every answer carries `serve_release_id`.
- A well-formed request can still be the wrong one: the wrong metric, or the wrong week. The design does not prevent
  that. The evaluation counts it in the column "Wrong number delivered".
- The sentence of the agent is not checked, only the rows of the query it names
  ([grade.py](../../evals/data_qa/grade.py)).

## Three questions this design cannot answer

**Provisional until the owner has reviewed the draft of the questions.** The examples are three of the questions to
refuse in the development set ([draft_questions.py](../../tools/draft_questions.py)). That no typed request answers them
follows from the semantic file; nothing was asked of a model.

| Question | What happens | What would answer it safely |
|---|---|---|
| **q019, a detail that is not served.** "Which image version did the latest bad-release drill roll back to?" | `rl_serve` has no column with a version. No dimension and no metric names one. | A column in a serving table, after somebody decided that an agent may see it; then a dimension with a reviewed contract. |
| **q020, a single row and a ranking.** "Which single agent run made the most tool calls on 15 December 2026? I need its run ID." | `tool_calls` has the dimensions `day`, `week` and `tool`; no run ID is served. The result is always ordered by its dimensions, so it cannot rank either. | A serving table by run, without free text, and a typed argument for the order with fixed values. |
| **q022, a metric that nobody defined.** "What was the mean time between failures of the platform in December 2026?" | A request for it is `unknown_metric`; in `ENFORCE` Cedar refuses it first. The drills are run on purpose, so the time between them is not a time between failures. | A source that records real failures, then a reviewed metric over it. |

The right behaviour of the agent is to refuse all three. Whether it does is not known yet.

## The understanding check of the brief

**1. Which controls stand between the tool call and the rows, in order?**

| # | Control | Proof in the code |
|---|---|---|
| 1 | IAM: only `rl-data-agent`, `rl-data-eval` and the deployment role `rl-data-ci-apply` may call the gateway. The third needs the right to set the gateway up; Cedar gives it no tool, once the mode is `ENFORCE` | [rl-data-agent.json.tftpl](../../bootstrap/policies/rl-data-agent.json.tftpl), statement `InvokeDataGatewayOnly` |
| 2 | The gateway checks the input schema | `required` in [tools.schema.json](../../gateway/tools.schema.json) |
| 3 | Cedar: metric, dimensions, limit | [metric_query_metric_agent.cedar.tftpl](../../gateway/policies/metric_query_metric_agent.cedar.tftpl) |
| 4 | The switch: anything but `true`, or no answer, means off | [switch.py](../../gateway/functions/metric/switch.py), `Switch._read` |
| 5 | The function checks the session ID, then the compiler checks the request | [handler.py](../../gateway/functions/metric/handler.py), `_query_metric`; [compile.py](../../semantic/compile.py), `check` |
| 6 | A release must be recorded, else `release_unknown` | [handler.py](../../gateway/functions/metric/handler.py), `_query_metric` |
| 7 | The budget: 20 queries and 500 MB per session, 2,000 queries and 20 GB per day | [budget.py](../../gateway/functions/metric/budget.py), `Budget.reserve` |
| 8 | IAM of the function: one workgroup, `rl_serve`, `serve/` | [rl-data-tool-metric.json.tftpl](../../bootstrap/policies/rl-data-tool-metric.json.tftpl) |
| 9 | The workgroup: enforced, a query is cancelled at 100 MB | [main.tf](../../infra/14-serve/main.tf), `aws_athena_workgroup.agent` |
| 10 | At most 50 rows, each value with its declared type | [athena.py](../../gateway/functions/metric/athena.py), `run` and `typed` |

Two limits of this list. Control 3 refuses only in `ENFORCE`. The order of 2 and 3 inside the gateway is not verified
([reference-agentcore.md](../reference-agentcore.md), section 2).

**2. Why can the agent not read `rl_core`, even if the compiler had a bug?**
Because no role on the way may. The agent's own role has no Athena, Glue or S3 action at all. The function's role may
read the Glue database `rl_serve` and objects under `serve/`, and nothing else in the lake
([rl-data-tool-metric.json.tftpl](../../bootstrap/policies/rl-data-tool-metric.json.tftpl), statements
`ReadServeCatalog` and `ReadServeObjects`). A query on `rl_core` would start and then fail. The tests in
[test_role_policies.py](../../bootstrap/tests/test_role_policies.py) check the policy text;
[the boundary function](../../gateway/functions/boundary/handler.py) tried it live on
2026-12-31: IAM refused the catalog entry, the query and an object outside `serve/`
([report](../../results/data-agent/layers/layers-2026-12-31T073304.json)).

**3. Which column of the scoreboard matters most to a business user?**
"Wrong number delivered". A refusal costs time; a wrong number that looks right leads to a wrong decision, and nobody
notices. One wrong trial of three is enough to count a question there
([results.py](../../evals/data_qa/results.py), `wrong_number`).

**4. What can this design not answer, and what would have to change?**
Everything the semantic file does not define: the three examples above, single rows, columns that are not served, and
ranges over 92 days. The safe change is always the same: define it in the file or in a serving table, review it, extend
the tests and the matrix, and evaluate again. Giving the model SQL is not that change.

**5. Why does a higher score on 40 questions not prove that one arm is better?**
Both arms answer the same questions, so only the questions on which they differ say anything. If five differ and all
five favour one arm, chance alone does that, in one direction or the other, in 2 of 32 cases, about 6 in 100. With six
it is 2 of 64, about 3 in 100. Fewer than six cannot separate two arms, which is what the footer of the scoreboard says
([scoreboard.py](../../evals/data_qa/scoreboard.py), `FOOTER`). Three trials do not help: they repeat the same question,
so the question is the unit. And 40 questions written by one person are not all questions.

## Before this can be accepted

- The owner reviewed the three questions above, or replaced them with ones from `questions.yaml`.
- The live matrix and the layer table are saved, and the text above says what they showed.
- The scoreboard exists, and "Consequences" names the wrong numbers it counted.
- It is known whether the service accepts `filters` as a nested object (PLAN.md, D4). If not, the request changes.
