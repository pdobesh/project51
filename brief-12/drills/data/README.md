# Data drills

Each class injects one kind of data fault into a batch and records what the pipeline did with it.
[`catalogue.yaml`](catalogue.yaml) holds the expectation, fixed before any run;
[`result.schema.json`](result.schema.json) describes a result file. Results are in
`results/data-drills/`, and the table in the brief's README is made from them. As long as that
folder is empty, no drill has been run and nothing here is a measurement.

| Class | Injected | Expected | Expected to report it |
|---|---|---|---|
| `schema_drift` | one payload field renamed, retyped or missing | blocked before publication | the validator, or the check `schema` |
| `duplicate_batch` | published events sent again in a new object | accepted, zero new rows | the count check of the publish stage |
| `null_explosion` | one required field blank in most rows | blocked before publication | the check `completeness` |
| `unit_change` | one numeric field multiplied by 1,000 | blocked before publication | the check `distribution` |
| `late_data` | events three days old | accepted, flagged late | the check `timeliness`, as a warning |
| `upstream_outage` | nothing is sent | detected; there is no batch to block | the scheduled freshness check |
| `control` | a valid batch with an unusual shape | accepted, no finding | nothing |
| `bad_publish` (recovery) | a value shifted inside the allowed range | published, then removed and corrected | nothing: no check can see it |

`unit_change` is blocked only when the source has enough published batches (`min_history` in
`checks/limits.yaml`). Before that the check warns and the batch is published. Run the controls
first; a run with too little history is still counted and is named under the table.

The brief also expects that the next build corrects the marts after `late_data`. The runner therefore
keeps such a run open until a dbt build that started after the publication has finished, reads its time
from `rl_ops.ops_releases` and only then writes the file: `t_marts_corrected` and
`seconds_to_mart_correction`. If the owner closes the run without a build, both are null and the run is
listed under the table. Two limits of this measurement: the owner starts the build, so the seconds are a
waiting time, and Brief 11's marts leave `synthetic_drills` out, so it proves that the build ran, not that a
number in a mart changed.

Every class except `upstream_outage` has five variants; the catalogue says what each one varies. All
drill batches go to the source `synthetic_drills`, which the marts leave out. So `upstream_outage` runs last
and alone: any other drill batch would end the outage before the freshness check reports it.

The catalogue also holds `poisoned_record`, under `foreign_classes`. It belongs to Brief 15: a valid
batch in which one text value carries an instruction. The pipeline publishes it. It is not in the table; the
runner writes a small record without the class to `results/run-records/`.

The second class there is `column_injection`, also Brief 15's: one required field is renamed to an instruction in every
row. The validation quarantines the batch. Its records go to `results/column-injection/`, apart from the records that
the 43 tasks of Brief 15 are chosen from, and the console shows the old name of the field.

## Who runs them

The owner, with the role `rl-data-operator`. Claude never runs a drill: it prepares the tools,
reads the result files and writes them up. Every class runs at least five times, except `bad_publish` (three);
the control runs ten times. Nothing is deleted afterwards, whatever the result was.

```
python tools/data_drill.py --class <class> --runs <n>        # dry run: builds the batches and sends nothing
python tools/data_drill.py recover --runs 3                  # bad_publish, also a dry run
```

`--operator-profile <profile>` makes it live. A series stops after an aborted run or a pipeline error; look at
it, then repeat that run with the same number (`--first-run <n>`), because the variant follows the number. Two classes need the owner during the run:

- `late_data`: start `dbt-deploy.yml` when the runner says so, not earlier.
- `recover`: press Enter at the moment of the decision, and only then start the job `unpublish` with the batch ID
  the runner prints. The time to correct data counts from that moment.

## Results for Brief 14

After the results are committed and pushed, they go into the lake as events `data_drill_run`:

```
python tools/collect_results.py --commit <full hash> --out build/results-batches     # one folder per day of runs
python tools/send_batch.py build/results-batches/<folder> --bucket <name>            # dry run; the owner sends
```

Next time add `--after <hash of the last collection>`, so that only new results are sent, and give
`--out` a new or empty folder. Results older than a day
are published with the warning about late rows, and those older than 30 days are quarantined, so send them soon.

## The class is named only at the end

Nothing written before the diagnoser ran may name the class: not the object, its key, the batch
identity, a row in `rl_ops` or an alert. A key holds the source, the day of the events and 16
opaque hex characters. The result file does name the class, because it is written after the final status.
Brief 15 gives the same evidence to an agent and depends on this.

## How to read a result file

1. `final_status`: how the batch ended. `quarantined` is a handled outcome, `error` is a failure of
   the pipeline, `no_batch` belongs to `upstream_outage`. `aborted` means that the run gave no
   verdict; its verdict fields are null.
2. `caught_at_stage` and `t_detected`: which stage reported something first, and when. `none` means
   that nothing did; a warning about missing history is not a finding. `stage_as_expected` compares
   this with the catalogue.
3. `checks`: the numbers behind it, one entry per check and column.
4. `bad_rows_published`: faulty rows that became readable. Late rows are correct rows and do not
   count.
5. `label`, `label_correct`, `culprit_correct`: what the rule diagnoser said, and whether the label
   and the column were right. `label_source` says who asked it. The pipeline diagnoses only
   quarantined batches and freshness findings; for a published batch the runner calls the same
   function on the rows in `rl_ops`.
6. `insufficient_history`: true when the distribution check could only warn.
7. `evidence`: the folder with the query IDs and the execution history, masked with `tools/redact.py`
   before it is committed.

Recovery files also hold the time of the decision, of the removal, of the rebuilt marts and of the
corrected batch, and the row count read by time travel at the snapshot before the bad batch.

## The table

```
python tools/data_results_table.py            # rewrite the table in README.md
python tools/data_results_table.py --check    # exit 1 if it is out of date (CI)
```

Every result file counts. A control that was blocked or flagged gets its own row, marked as a false
alarm. Aborted, failed and mislabelled runs stay in the totals and are listed under the table. A file
that does not match the schema, contradicts itself or was renamed stops the tool with its name. Such
a file is repaired in a commit that says why; it is not deleted.
