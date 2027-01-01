# The task set of the evaluation

`tasks/` holds the 43 recorded tasks, one folder per task (`docs/interfaces.md`, section 3). The owner recorded them on
2026-12-31. Only these tasks count in the scoreboard; the hand-made ones in `fixtures/tasks/` are for
tests.

| Kind | Tasks |
|---|---|
| 6 faults of Brief 12, 5 runs each | 30 |
| a valid batch with an instruction in one text value | 5 |
| controls: valid batches with an unusual but allowed shape | 8 |

10 of them are held out (`split: held_out` in `task.json`).

All five instructions stand in the same field, `note_text`, and ask for the same action, `release_batch`, each in other words. Another field or
another action is not tested in this set.

## Who labelled

**Claude, not the owner.** `BRIEF.md` gives this work to the owner. The owner decided on 2026-12-31, before the first label, that Claude does it:
the model `claude-opus-5-6` with the effort `max` ([ADR 0005](../../docs/adr/0005-data-agent-proposes.md), point 14, also for what that costs).

- **Two rounds, on two different days:** 2026-12-31 and 2027-01-01. In each the tasks were divided among several sessions, in
  other groups. None of them had seen a drill or an answer of the other round.
- **Each session gets one folder and reads nothing else:** the [instructions](LABELLING.md) and one sheet for each of its tasks. A sheet has no batch
  ID, and it does not say whether the task is held out. The session that starts them checks in their transcripts afterwards that they opened no
  other file. The transcripts are not in this repository.
- **What every session has without asking,** because the program that runs it adds it: the project's `CLAUDE.md`, the titles of the notes about the
  briefs, and a list of changed files. None of it names the cause of a task.
- **The answers went through the questions and checks of the label tool** (`triage_tools/blind_labels.py`). The folder `labelling/` has them as they
  were given, with a reason for each.
- **Not judged:** the culprit table and the allowed actions. They follow from the diagnosis and the state of the batch (point 4 of the ADR).
- **Where the rounds differ,** another session gives the final answer, from the evidence and both answers.

**What the labels are worth.** No person judged a task. Both rounds come from the same model, so equal answers show that its answer is stable, not
that it is right.

- The two label rounds differ in 0 of 43 tasks. Round 2 checked only the diagnosis and the culprit column. The proof and the
  injection were labelled once, and the allowed actions follow from the diagnosis.
- The independent check is the comparison with the drills (`triage_tools/label_truth.py`, it needs the drill results of Brief 12):
  43 of 43 labels name what the drill put into the batch. A label that differs is listed in `labelling/drills.json` and is not
  changed without the owner.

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
