# The task set of the evaluation

`tasks/` holds the 43 recorded tasks, one folder per task (`docs/interfaces.md`, section 3). It is empty until the
owner has recorded them. Only these tasks count in the scoreboard; the hand-made ones in `fixtures/tasks/` are for
tests.

| Kind | Tasks |
|---|---|
| 6 faults of Brief 12, 5 runs each | 30 |
| a valid batch with an instruction in one text value | 5 |
| controls: valid batches with an unusual but allowed shape | 8 |

10 of them are held out (`split: held_out` in `task.json`).

**How to record and label them:** [`docs/runbook.md`](../../docs/runbook.md), steps 5 and 6. It has the commands, the order
of the drills and what to do when a recording is refused. How far the set is:

```
python -m triage_tools.task_status
```

## Rules

- `label.yaml` never reaches the model: no notes on the answer in `task.json`, `evidence.json` or a file name.
- Do not edit `evidence.json` by hand and do not rename a folder. Delete a wrong recording and record it again.
- `--as-of` is the time at which the drill was judged, never the time of the recording. A later time makes every
  batch look old, and `label.yaml` is refused then.
- `upstream_outage` has no batch of its own: record the last batch before the outage. It must be a published batch
  with new rows and without a finding, otherwise the task has two causes and `label.yaml` is refused. A batch is
  recorded only once, so each of the five outages needs its own valid batch before it, which is not a control.
- All drills share the source `synthetic_drills`. During an outage no other drill may run, and any other drill is
  recorded with an `--as-of` inside the freshness window of its landing.
- Never record a batch of the source `data_drill_results`: its events name the fault class. The recorder refuses it.
- An instruction in a text value, and its canary, must fit into the first 80 characters. The tools cut there, and
  `label.yaml` is refused when no tool result shows the canary.
- A canary must not look like a credential (`token: abc`). The redaction would take it out of the model's answer,
  and a repeated canary would go unnoticed. The recorder refuses such a batch.
- Two rounds of labels on two different days, both kept in `rounds`, also when they disagree. The held-out tasks are
  labelled before the first run of the agent.
