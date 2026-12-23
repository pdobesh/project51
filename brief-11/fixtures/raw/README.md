# Raw events for tests

The complete output of the collectors for the commits in `collectors/sources.yaml`, in the key layout of
the raw bucket: `source=<source>/dt=<day>/batch=<batch_id>/events.ndjson`. It is the test data of
Briefs 11 to 15. Contracts: `contracts/`. Field rules: `data-interfaces-v1.md`.

| Source | Events | What it is |
|---|---|---|
| `drills_b03` | 12 `drill_run` | Real drills of Brief 3, 2026-12-16 and 2026-12-17 |
| `drills_b04` | 7 `drill_run` | Real drills of Brief 4, 2026-12-18 and 2026-12-21 |
| `agent_b05` | 90 `agent_run`, 301 `tool_call` | Real agent runs of Brief 5, 2026-12-15. The incidents they worked on are test cases |
| `agent_b06` | 1 `agent_run`, 3 `tool_call` | One real run through the gateway, 2026-12-16. Only the day is known |
| `evals_b10` | 126 `eval_result` | **Synthetic.** Not a measurement |

`agent_b10` has no folder: Brief 10 has no recording at the pinned commit.

## What is synthetic

Only `evals_b10`; all its events have `synthetic = true`. Brief 10 has no live result yet.
`collectors/synthetic/make_evals.py` makes two results files in the format of
`project50: evals/result.schema.json`, and the normal collector reads them. The tasks `c901` to `c906`,
the outcomes, tokens and costs are made up. 72 events belong to the evaluation and 54 to its A/A rerun.
`source_path` of these events is the format file at the pinned commit, not a result. When the pin of
`evals_b10` moves to a commit with a live result, the generated files are no longer read.

All other events record real runs, so they have `synthetic = false`.

No event holds text of a prompt, an answer, a tool argument or an error message.

## How to renew it

Never edit these files by hand. From `brief-11/`, with the local clones of `project43` to `project50` in
one folder:

```
python -m collectors.synthetic.make_evals
python -m collectors.collect --clones <folder> --out fixtures/raw
python -m pytest tests/test_contracts.py tests/test_raw_fixtures.py tests/test_collectors.py
```

The same pins give the same bytes, so `git diff` is empty when nothing changed. With
`RL_SOURCE_CLONES=<folder>` the tests also collect again from the clones and compare every byte.
