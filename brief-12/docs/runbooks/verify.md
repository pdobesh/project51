# Checks after each step of the owner's runbook

For the Claude session: what to read after the owner reports a step of [owner.md](owner.md), and what answer to expect.
None of these commands has been run; nothing of this brief is deployed. The expected answers come from the `.tf`,
`.asl.json` and Python files. Correct this file after the first real run.

## Rules

- Identity `claude-ro`, which is the AWS profile `default` (`CLAUDE.md`, "Claude on AWS"). No other profile, no role.
- Only `list`, `describe` and `get` calls, plus `gh` reads. No `start-query-execution`: a query is run by the owner.
- **The rights of `claude-ro` are not recorded in this repository**, so none of the calls below is confirmed to be allowed.
  On `AccessDenied`, say "not checked" and name the call. Do not try another way.
- ARNs, bucket names and execution inputs and outputs hold the account ID. Keep them in shell variables, print only the
  fields that the `--query` or the filter selects, and save nothing that is not masked (`tools/redact.py`).
An `AccessDenied` message carries the caller's ARN with the account ID: mask it before quoting or saving it.
- The blocks are for Git Bash, run from `brief-12/` of the checkout where the owner ran the drills (`build/` and
  `results/` are read there). A shell does not keep variables between calls: start every call with "Setup".
- The workflows `brief-11-terraform` and `brief-11-dbt-deploy` are planned by Brief 11 and are not in the repository
  yet. Check their workflow and job names against the files before the first use.

## Setup

```bash
export MSYS_NO_PATHCONV=1   # or Git Bash rewrites names that start with "/"
a() { aws --profile default --region eu-north-1 "$@" | tr -d '\r'; }
arn() { a stepfunctions list-state-machines --query "stateMachines[?name=='$1'].stateMachineArn" --output text; }
raw() { a s3api list-buckets --query "Buckets[?starts_with(Name,'rl-data-raw-')].Name" --output text; }
runs() { a stepfunctions list-executions --state-machine-arn "$(arn "$1")" --query "executions[].[startDate,status,name]" --output text; }
```

Who am I (must print `claude-ro`):

```bash
a sts get-caller-identity --query Arn --output text | sed 's#.*/##'
```

### One execution: its end, key and label

`end_of <execution ARN>` prints the key, the final state and, where there is one, the label, the failed checks and the
row counts. Define it in the same call that uses it.

```bash
end_of() {
  a stepfunctions describe-execution --execution-arn "$1" --output json | python -c '
import json, sys
d = json.load(sys.stdin)
i, o = json.loads(d["input"]), json.loads(d.get("output") or "{}")
p = (o.get("publish") or [{}])[0]
print(d["status"], i.get("detail", {}).get("object", {}).get("key"),
      "label=%s" % o.get("diagnosis", {}).get("label"),
      "failed=%s" % o.get("summary", {}).get("failed_checks"),
      "rows=%s existing=%s" % (o.get("register", {}).get("batch", {}).get("row_count"), p.get("existing")))'
  a stepfunctions get-execution-history --execution-arn "$1" --reverse-order --max-results 5 \
    --query "events[?type=='SucceedStateEntered' || type=='FailStateEntered'].stateEnteredEventDetails.name" --output text
}
each_ingest() {  # $1: only executions started at or after this time, ISO 8601 UTC
  for e in $(a stepfunctions list-executions --state-machine-arn "$(arn rl-data-ingest)" \
      --query "executions[?startDate>='$1'].executionArn" --output text); do end_of "$e"; done
}
```

The final state is `Published`, `Quarantined`, `DuplicateObject` or `AlreadyRegistered` (a second delivery of one
event; it is not a batch). `rows_inserted` is `rows` minus `existing`.

### The result of a query the owner ran

Optional, for the queries in `owner.md` that ran in the workgroup `rl-data-ingest`. It reads a stored result and starts
nothing. It needs `athena:GetQueryResults` and `s3:GetObject` on the results bucket (not confirmed). Results expire after
7 days.

```bash
for q in $(a athena list-query-executions --work-group rl-data-ingest --max-results 50 --query "QueryExecutionIds[]" --output text); do
  a athena get-query-execution --query-execution-id "$q" --query "QueryExecution.[QueryExecutionId,Status.State,Status.SubmissionDateTime,Query]" --output text | grep -q 'v_batch_status\|synthetic_drills' && echo "$q"
done
```

The pipeline's own queries are in this list too: pick the owner's by its text (`get-query-execution --query "QueryExecution.Query" --output text`), then
`a athena get-query-results --query-execution-id <id> --query "ResultSet.Rows[].Data[].VarCharValue" --output text`.

## Step 1: deployed, everything off

```bash
gh run list --workflow brief-11-terraform --branch main --limit 3 --json databaseId,conclusion,createdAt
gh run view <run id> --json jobs --jq '.jobs[] | [.name, .conclusion, .databaseId] | @tsv'
gh run view <run id> --log --job <id of apply-12-ingest> | grep -E 'Apply complete|Plan:|ingest += |freshness'
```

Expected: `apply-12-ingest` is `success`; `13 added, 0 changed, 0 destroyed`; `ingest = "off"`, `freshness = "off"`.

```bash
a stepfunctions list-state-machines --query "stateMachines[?starts_with(name,'rl-data-')].name" --output text
for f in rl-data-fn-validate rl-data-fn-diagnose; do
  a lambda get-function-configuration --function-name $f --query "[FunctionName,State,Runtime,Architectures[0],MemorySize,Timeout]" --output text
  a logs describe-log-groups --log-group-name-prefix /aws/lambda/$f --query "logGroups[].[logGroupName,retentionInDays]" --output text
done
a dynamodb describe-table --table-name rl-data-locks --query "Table.[TableStatus,BillingModeSummary.BillingMode,KeySchema[0].AttributeName]" --output text
a events describe-rule --name rl-data-ingest --query State --output text
a events list-targets-by-rule --rule rl-data-ingest --query "Targets[].Id" --output text
a scheduler get-schedule --name rl-data-freshness --group-name default --query "[State,ScheduleExpression]" --output text
a athena get-work-group --work-group rl-data-ingest --query "WorkGroup.[State,Configuration.EnforceWorkGroupConfiguration,Configuration.BytesScannedCutoffPerQuery]" --output text
a glue get-table --database-name rl_raw --name quarantine_events --query "Table.[Name,TableType]" --output text
```

Expected, in this order:

- `rl-data-ingest`, `rl-data-freshness`, `rl-data-unpublish` (Brief 15 or others may add names);
- `Active python3.12 arm64`, memory 1769 (validate) and 256 (diagnose), timeout 300; log retention 7 for both;
- `ACTIVE PAY_PER_REQUEST pk`;
- `DISABLED`; target `rl-data-ingest`; `DISABLED rate(5 minutes)`;
- `ENABLED True 200000000`; `quarantine_events EXTERNAL_TABLE`.

If the session set `freshness_trigger = "rule"`, use `events describe-rule --name rl-data-freshness` for the schedule.

## Step 2: the tables of `rl_ops`

```bash
gh run list --workflow brief-11-dbt-deploy --limit 3 --json databaseId,conclusion,createdAt
a glue get-tables --database-name rl_ops --query "TableList[].[Name,TableType]" --output text
```

Expected: the run is `success`; `ops_batches`, `ops_dq_results`, `ops_quarantine` and the view `v_batch_status`
(`VIRTUAL_VIEW`). `ops_releases` is Brief 11's and may be there too. The count 0 is the owner's query (see "The result
of a query the owner ran").

## Step 3: operator profile

```bash
for r in rl-data-operator rl-data-sfn-ingest rl-data-events-ingest rl-data-fn-validate rl-data-fn-diagnose; do
  a iam get-role --role-name $r --query "Role.[RoleName,Path,MaxSessionDuration]" --output text
done
```

Expected: each with path `/rl/data/` and 3600. The profile in `~/.aws/config`, the 35 characters and the dry run cannot
be checked from here: take the owner's report. Do not read `~/.aws/`.

## Step 4: `stg_events` handed over, pipeline on

```bash
gh pr list --state merged --limit 5 --json number,title,mergedAt
gh run view <id of the dbt run> --log | grep -c 'model rl_stg.stg_events'
gh run view <id of the terraform run> --log --job <id of apply-12-ingest> | grep -E 'Apply complete'
a events describe-rule --name rl-data-ingest --query State --output text
a glue get-table --database-name rl_stg --name stg_events --query "Table.Parameters.table_type" --output text
```

Expected: the dbt run finished before the apply started; the count of the model is `0` (read the log too: the exact
wording of dbt may differ); `0 added, 1 changed, 0 destroyed`; `ENABLED`; `ICEBERG`.

## Step 5: four batches

Note the time before the first batch as `<t>` (from the owner, or the `landed_at` of the first).

```bash
grep -h '"batch_id"' build/demo/{good,same-bytes,same-events,renamed}/batch.json
each_ingest <t>
a s3api list-objects-v2 --bucket "$(raw)" --prefix quarantine/ --query "Contents[].Key" --output text
```

Match each key (`batch=<id>`) to its folder. Expected:

| Folder | Final state | Also |
|---|---|---|
| `good` | `Published` | `existing=0` |
| `same-bytes` | `DuplicateObject` | |
| `same-events` | `Published` | `existing` equals `rows` |
| `renamed` | `Quarantined` | `label=schema_drift` |

Exactly one key under `quarantine/`, with the batch ID of `renamed`. The two row counts of the owner are equal (the
owner's queries). The session then saves the four histories (`get-execution-history`) masked under
`results/data-drills/skeleton/`.

## Step 6: 30 plain batches

```bash
each_ingest <time of the first history batch>
```

Expected: 30 batches, nearly all `Published`; a `Quarantined` one is acceptable when `failed=` names only
`distribution`. Count them and compare with the number the owner gives. Anything else (another check, `FAILED`) is a
finding.

## Step 7: drills with a batch

The result files are the record; AWS is only the cross-check.

```bash
python -c '
import collections, glob, json
r = [json.load(open(p, encoding="utf-8")) for p in glob.glob("results/data-drills/*.json")]
print(len(r))
for k, n in sorted(collections.Counter((x["class"], x["final_status"], x.get("label"), x["expected_label"]) for x in r).items()):
    print(n, *k)'
runs rl-data-ingest | awk '{print $2}' | sort | uniq -c
```

Expected: 35 files (control 10; schema_drift, duplicate_batch, null_explosion, unit_change and late_data 5 each), none
`aborted`. Report label against expected label as counts; a miss stays in the table. Executions are `SUCCEEDED`; a
`FAILED` one needs an explanation. For `late_data` also
`gh run list --workflow brief-11-dbt-deploy --limit 3 --json databaseId,conclusion,createdAt`: a `success` after the
last batch.

## Step 8: recovery drill

```bash
python -c '
import glob, json
for p in sorted(glob.glob("results/data-drills/recovery/*.json")):
    x = json.load(open(p, encoding="utf-8")); print(x["run"], x["final_status"])'
runs rl-data-unpublish
gh run list --workflow brief-11-dbt-deploy --limit 8 --json databaseId,conclusion,displayTitle,createdAt
a dynamodb get-item --table-name rl-data-locks --key '{"pk":{"S":"lock#rl_stg.stg_events"}}' --projection-expression "holder,batch_id"
```

Expected: three files, `unpublished`; three executions `SUCCEEDED`; the runs for `unpublish` are `success`; no `Item`
in the lock table. The rows themselves are not read here: the time travel counts are in
`results/data-drills/evidence/<run>/run.json`.

## Step 9: outage drill

```bash
a scheduler get-schedule --name rl-data-freshness --group-name default --query State --output text
runs rl-data-freshness | head -20
python -c '
import glob, json
for p in sorted(glob.glob("results/data-drills/*upstream_outage*.json")):
    x = json.load(open(p, encoding="utf-8")); print(x["run"], x["final_status"], x.get("label"))'
```

Expected: `ENABLED` while the drill runs; an execution about every 5 minutes, `SUCCEEDED`; five files, each with the
label `upstream_outage` and none `aborted`.

## Step 10: switched off

```bash
a scheduler get-schedule --name rl-data-freshness --group-name default --query State --output text
a events describe-rule --name rl-data-ingest --query State --output text
for m in rl-data-ingest rl-data-freshness rl-data-unpublish; do
  a stepfunctions list-executions --state-machine-arn "$(arn $m)" --status-filter RUNNING --query "length(executions)" --output text
done
head -5 results/data-drills/lag/mart_ingest_lag.csv
```

Expected: `DISABLED`; the rule `ENABLED` or `DISABLED` (both are fine, `owner.md`); `0` three times; the CSV has the
header `source, dt, batches, published, lag_p50_seconds, lag_p95_seconds, lag_max_seconds` and rows.

## Only the owner can check, or do

- Run any Athena query (steps 2, 5, 6, 10) and download the CSV in the console. Claude can at most read a stored
  result, as above.
- The approval itself in GitHub ("Review deployments"): which job waited and that the right one was approved.
- `~/.aws/config`, the sign-in of the operator profile and the dry run (step 3).
- Cost and Free plan usage in the Billing console. Nothing here measures cost.
- Anything that answered `AccessDenied` to `claude-ro`: look it up in the console (Step Functions, Lambda,
  EventBridge, DynamoDB, Glue, Athena or S3).
