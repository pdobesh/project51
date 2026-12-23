# Base of the drill batches

**Everything here is generated.** No value was measured and no event was read from a repository. Every
event has `synthetic = true`, and its `source_repo`, `example/generated-events`, does not exist.

| Path | What it is |
|---|---|
| `build_base.py` | writes `base/` and `contracts/` with a fixed seed; `--check` compares |
| `base/` | 40 events each of `drill_run`, `eval_result`, `agent_run`, `tool_call`: the default `--base` of `tools/make_batch.py` |
| `contracts/` | payload schemas written from `data-interfaces-v1.md`, sections 4 to 6. Only for `tests/test_make_batch.py`; the real contracts are Brief 11's |
| `limits.yaml` | limits for the same tests |

`tools/make_batch.py` does not send these events. It uses them as templates: it draws from them, moves
their times, varies the numeric fields by up to 5 percent and gives them new keys. `--base` takes any
folder with `*.ndjson` files of valid events in the approved envelope, so Brief 11's `fixtures/raw/` can
replace `base/` once it exists. Events with a class name in the payload, such as an evaluation with the
task kind `control`, are left out.

## How often the distribution check blocks a good batch

`history_batches` is 30, as in `checks/limits.yaml` (5 until 2026-12-23). The distribution check divides by the spread (MAD) of the last
published medians, and five medians give a poor estimate of it. Measured on 2026-12-23 with the event
types of `checks/limits.yaml` (10 numeric fields) on plain batches (`--fault none`, seeds 5030 to 5129),
each against the plain batches before it:

| `history_batches` | Good batches blocked |
|---|---|
| 5 | 65 of 100 |
| 10 | 24 of 100 |
| 20 | 12 of 100 |
| 30 | 9 of 100 |

So the tests show what a generated batch does when the check knows the spread, for one fixed seed per
variant. With another seed about one good batch in ten is still blocked (PLAN.md, point 16).
