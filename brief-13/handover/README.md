# Handed over by Brief 13

Nothing here is in use. Each brief reviews its part and puts it in place; the paths below the brief's folder are the
destination paths. Nothing was run on AWS.

## brief-11: the release mart

`brief-11/dbt/models/`: `stg_kb_chunks` and `mart_kb_releases`, one row per built index version and what changed
against the one before. Checked on DuckDB with chunk events of the real corpus (980 chunks, two versions) and with
`tools/check_athena_sql.py`. The contract `kb_chunk_indexed` is in `brief-11/contracts/` already.

Before the mart can hold rows, Brief 11 has to decide how the manifests get into the lake. Nothing loads them today:

- A manifest mixes commit days, so it has to be split into `source=kb_index/dt=/batch=/events.ndjson`.
- The raw loader accepts a source only with one pinned commit and a `batch_id` that fits it. `kb_index` has the commits
  of many documents and one `batch_id` per day, commit and index version. It needs its own rule, or its own loader.
- `rl_raw.events` must start at 2024-10-01 before the first load (the note in `infra/11-lake/variables.tf`).

## brief-14: `kb_search` on the data gateway

- `gateway/kb/tools.schema.json`, `gateway/policies/kb_search.cedar.tftpl`, `infra/14-serve/kb_target.tf`.
- Also needed, in files of Brief 14: the ARN of `rl-data-fn-kb-search` in the `lambda:InvokeFunction` statement of the
  role `rl-data-gateway`; the policy `kb_search` in the list of policies, with its golden file; cases in the decision
  matrix; and the tool in the agent.
- The function refuses every argument but `query`, `k` and `doc_type`. A caller that adds `session_id`, as for
  `run_sql`, gets `invalid`.
- The policy `kb_search` must wait for its target: add `aws_bedrockagentcore_gateway_target.kb` to the `depends_on` of the
  policies, or the analyzer can refuse it. The list has only `module.data_gateway` today.
- Add the target only when the policy engine is in the mode `ENFORCE`. In `LOG_ONLY` the policy stops nobody, so whoever may
  call the gateway could search the reviewed documents.
- `13-kb` has to be deployed first. The search answers `kb disabled` until the owner switches it on.
- Not checked: the Cedar analyzer of the policy engine, and a call through the gateway.

The rerun of the triage suite of Brief 10 with the tool needs the live gateway and is not prepared here.
