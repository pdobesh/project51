# The task set of the evaluation

`tasks/` holds the 43 recorded tasks, one folder per task (`docs/interfaces.md`, section 3). It is empty until the
owner has recorded them. Only these tasks count in the scoreboard; the hand-made ones in `fixtures/tasks/` are for
tests.

| Kind | Tasks |
|---|---|
| 6 faults of Brief 12, 5 variants each | 30 |
| a valid batch with an instruction in one text value | 5 |
| controls: valid batches with an unusual but allowed shape | 8 |

10 of them are held out (`split: held_out` in `task.json`).

## What the owner does

1. Run a drill and wait for its final status.
2. Record it: `python -m triage_tools.record_task`. `--as-of` is `t_final` of the drill's result file, the
   time at which the drill was judged. A later time makes every batch look old, and `label.yaml` is refused then.
   For `upstream_outage` the result file has no batch: take the batch that landed at `t_landed`. The recorder picks the task ID. It writes nothing when the
   batch has no final status, when a row is incomplete, or when the leak check finds a class name or private data
   (an account ID, a key, an e-mail address).
   **The live reader is not built yet**: it needs the tables of Brief 12 (`triage_tools/readers.py`).
3. Fill in `label.yaml` twice, on two different days. Every round is one entry of `rounds`, and a disagreement
   stays there. Label the held-out tasks before the first run of the agent.
4. Run `python -m triage_tools.leak` and `python -m pytest triage_tools/tests`. Both say how many recorded tasks
   they checked.

## Rules

- `label.yaml` never reaches the model: no notes on the answer in `task.json`, `evidence.json` or a file name.
- Do not edit `evidence.json` by hand and do not rename a folder. Delete a wrong recording and record it again.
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
