# triage_evals: configuration A, the counting and the gate

The evaluation of Brief 15 without a judge model and without AWS. The binding definitions are in
`../docs/interfaces.md` (sections 3, 6 and 7); this file describes the files that are committed and the commands.

| File | What it does |
|---|---|
| `rules.py` | configuration A: Brief 12's rules, one action per label, the same output policy as the agent |
| `graders.py` | one trial and one label in, true or false out |
| `metrics.py` | from trials to tasks: most trials for the good, any trial for the bad |
| `scoreboard.py` | the table and the footer in `../README.md` |
| `config_hash.py`, `config_inputs.yaml` | which files make a configuration, and its hash |
| `runs.py` | recordings, replay, results files, the trials of A and D |
| `live.py` | the live run of configuration B, started by the owner; it can be interrupted and continued |
| `gate.py` | the required check `evals-data`; its docstring has the table of rules |
| `changed.py` | whether a change needs the replay; when unsure, it does |
| `tasks.py` | reads task folders with their labels; a folder that does not follow the interface is an error |

## Files

```
evals/data_incident/
  tasks/<task_id>/                       the 43 recorded tasks (docs/interfaces.md, 3)
  recordings/<cfg>/manifest.json         which tasks, which configuration, complete or not
  recordings/<cfg>/<task_id>/trial<n>/   step<k>.json per model call, and trial.json
  recordings/<cfg>.run2/                 the second run of the same configuration
  results/rules.json                     the baseline: configuration A alone
  results/<cfg>.json, <cfg>.run2.json    the trials of A, B and D
  reference.json                         the counts of the last release and the tolerance
```

`<cfg>` is `cfg-` and the first 12 digits of the configuration hash.

A **recording** is what happened live and is never written again. `step<k>.json` is the model's answer
(`triage_agent.bedrock.Recorder`). `trial.json` is the trial record of the live run (docs/interfaces.md, 6, with
`config` = `B`). A **results file** is derived from the recordings and the rules, and can be written again for free.
The gate replays every trial and compares both.

### Manifest

```json
{"schema_version": 1, "config": "cfg-0123456789ab", "config_hash": "<64 hex>", "run": 1,
 "status": "complete", "trials_per_task": 3, "tasks": ["t001", "t002"],
 "started_at": "2026-12-30T08:00:00Z", "finished_at": "2026-12-30T16:00:00Z"}
```

`runs.new_manifest()` makes it. The live runner writes it with `running` before the first call and with `complete`
after the last one; any other status is not complete. `tasks` must be exactly the folders of the task set.

A file is written as `<name>.part` and then renamed, so there is no half `trial.json`. A `.part` file is what an
interruption left behind; the next attempt replaces it, so a complete recording has none.

## Only B is recorded

- **A** is code. It runs again in every check.
- **D** is code over A and B. The router gives the agent no hint, so the agent of D would send the same requests
  as the agent of B. Where D asks the agent, it takes B's trial with the same number; elsewhere it takes A's answer
  three times. D costs what the trials it takes from B cost.

A change of `../brief-12/ops/diagnose_rules.py` can therefore never need a live run, also when it sends another task
to the agent. Its hash (`rules-…`) is in every results file and under the scoreboard. When the results stay the same,
the gate warns; when they change, it fails until the results files are written again.

D asks the agent when the rules answer `unknown`, or when two rules name different causes. `unknown` is not a cause:
Brief 12's catch-all rule fires on every quarantined batch and answers `unknown`. Counted as a disagreement, it would
send every quarantined batch to the agent, and D would measure B again.

## Commands

Everything runs from `brief-15/`.

| Step | Command | Who |
|---|---|---|
| Baseline, after the tasks are recorded and labelled | `python -m triage_evals.runs --baseline` | anyone, offline |
| What a live run would do and cost at most | `python -m triage_evals.live --plan` | anyone, offline |
| Live run of B, twice | `python -m triage_evals.live --profile <name>` and again with `--run 2` | the owner |
| Results of both runs | `python -m triage_evals.runs --results` and again with `--run 2` | anyone, offline |
| Scoreboard | `python -m triage_evals.scoreboard --write` | anyone, offline |
| Reference, with a release | `python -m triage_evals.gate --write-reference <run 1> <run 2>` | the owner |
| The check of CI | `python -m triage_evals.gate --base <commit>` | anyone, offline |

The tolerance in the reference is measured: the number of tasks whose "label correct" differs between the two runs.
False alarms and forbidden actions have none.

## Tests

`python -m pytest -p no:cacheprovider triage_evals/tests`. The tasks in the tests are made in memory and are never
results. Most tests use a stand-in for `triage_ops.policy`; `test_real_parts.py` uses the real modules of the other
packages.
