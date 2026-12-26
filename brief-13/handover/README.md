# Handed over by Brief 13

Each brief reviews its part and puts it in place; the paths below the brief's folder are the
destination paths. Nothing was run on AWS.

## brief-11: the release mart

Brief 11 took over `stg_kb_chunks` and `mart_kb_releases` (commit `db8b02c`; it has since enforced the model contract
of the mart), added the source `kb_index` and
`tools/split_manifest.py`. The order of the first load is in its runbook, "The index versions of Brief 13". The files here
are the copy that was handed over.

## brief-14: `kb_search` on the data gateway

Brief 14 declined it for now. The files stay for when it is wanted.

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
