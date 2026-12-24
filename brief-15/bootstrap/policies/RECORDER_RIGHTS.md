# Proposal: who runs the recorder

State on 2026-12-24: **a proposal, not decided by the owner.** Nothing here is in a template, because the shared bootstrap
merges every `*.json.tftpl` of this folder.

`python -m triage_tools.record_task --profile <name>` reads one batch from Athena and writes the task on the owner's
computer. No role can run it today (`docs/runbook.md`, step 0).

## What it needs, and what `rl-data-operator` has

Read from `triage_tools/readers.py`, `triage_tools/athena_reader.py` and
`../brief-12/bootstrap/policies/rl-data-operator.json.tftpl`:

| Need | `rl-data-operator` today |
|---|---|
| Athena: start, poll, read and stop a query in the workgroup `rl-data-agent` | **missing**: only `rl-data-ingest` |
| Glue: the database `rl_raw` and the table `rl_raw.events` | **missing** |
| Glue: `rl_ops.v_batch_status`, `ops_batches`, `ops_dq_results`, `ops_quarantine` | has it |
| S3: the objects under `incoming/` and the files of those tables | has it |
| S3: a place for query results | not needed: the workgroup has managed results |

## Option A, recommended: two statements more for `rl-data-operator`

As the file `rl-data-operator.brief-15.json.tftpl`, merged into the role like `rl-data-gateway.brief-15.json.tftpl`:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "B15RecordInAgentWorkgroup",
      "Effect": "Allow",
      "Action": [
        "athena:StartQueryExecution",
        "athena:GetQueryExecution",
        "athena:GetQueryResults",
        "athena:StopQueryExecution"
      ],
      "Resource": "arn:${partition}:athena:${region}:${account_id}:workgroup/rl-data-agent"
    },
    {
      "Sid": "B15ReadRawEventsCatalog",
      "Effect": "Allow",
      "Action": [
        "glue:GetDatabase",
        "glue:GetTable"
      ],
      "Resource": [
        "arn:${partition}:glue:${region}:${account_id}:catalog",
        "arn:${partition}:glue:${region}:${account_id}:database/rl_raw",
        "arn:${partition}:glue:${region}:${account_id}:table/rl_raw/events"
      ]
    }
  ]
}
```

- Nothing that writes, and no new data: the role can already read the objects behind `rl_raw.events`.
- The same person and the same role send the drill and record it. That role can also put objects under `incoming/`, so a
  mistake in the recorder would run with that right. The recorder itself only sends the fixed queries.
- The role can read the label of a batch. It can today as well; the recorder never selects those columns, and
  `triage_tools/leak.py` checks every task.
- The workgroup is shared with the tools of the agent. With the ID of a query the role could read its text and result, or stop
  it. The tools return only metrics and evidence about batches, nothing secret.
- There is no `Deny` on `source=data_drill_results`, whose events name the class of every drill, and with `rl_raw.events` the
  role could ask for them in SQL. It can read those objects today. So only the recorder's code keeps the answers out of a
  task: it refuses that source before it reads any other row.

## Option B: a role of its own, `rl-data-recorder`

The reading statements of `rl-data-tool-evidence` without the switch and the log, trusted by `owner_operator`. It cannot write
and has the `Deny` on `source=data_drill_results`, so it is the narrower one. The price: a new name to approve in
`reference-data-stack.md`, one more role and one more profile, for a job that the owner runs by hand.

## After the decision

1. Add the template, `bootstrap/tests/golden/` and the exact lists in `bootstrap/tests/test_role_policies.py`.
2. Tell Brief 11 (it merges the fragment) and Brief 12 (option A widens its role).
3. Replace open point 1 in `docs/runbook.md`.

Not checked: whether Athena needs one more action for the first query, for example `glue:GetPartitions` on `rl_raw`. The
table uses partition projection, and `rl-data-tool-evidence` has the same short list. The first run will show it.
