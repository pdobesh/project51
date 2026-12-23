Brief 12: Reliable ingestion and data incident drills

Read CLAUDE.md, data-interfaces-v1.md and reference-data-stack.md before you write code. Brief 11 must be done.

Goal

A batch of events arrives in the raw bucket. A pipeline checks it against the contract before anyone can read it. A good batch is published exactly once. A bad batch is quarantined and nothing downstream changes. Data failures are rehearsed and measured like the platform failures of Brief 3: how many were blocked before publication, how fast the rest were detected, and how long the repair took.

What it proves

Idempotent, event-driven ingestion without a streaming service. Audit before publish with a fail-closed quarantine. Data quality checks that include a statistical one. Measured data incident drills with controls. Recovery by batch. A rule-based diagnoser that later serves as the baseline for an agent.

Size

Two sessions of about five hours. Session A is the pipeline with one good batch and one rejected batch. Session B is the drill catalogue and the measurements.

Session A: the pipeline
Permissions pull request in bootstrap/: the exact actions for Step Functions, Lambda, EventBridge, DynamoDB and the new Athena workgroup, for resources named rl-data-*. iam:PassRole only on role/rl/data/* with a condition on the service. Run the probe again.
New role rl-data-operator for the owner: put objects under incoming/, read the rl_ops tables through the workgroup rl-data-ingest, read the state machine history. It cannot start an execution directly and cannot delete anything.
Landing rule: a producer writes one object per batch: incoming/source=<name>/dt=<date>/batch=<batch_id>/events.ndjson. The raw bucket is versioned, and objects under incoming/ are never changed. tools/send_batch.py is the only producer in this brief.
Handover of stg_events: from this brief on, the pipeline is the only writer of rl_stg.stg_events on Athena. In the dbt project the model becomes a source for the athena target. On the duckdb target the model stays, so that offline CI still builds from the fixtures. Record the handover in the changelog of contracts/.
Stack infra/12-ingest/:
S3 "Object Created" events go to EventBridge. One rule starts the state machine rl-data-ingest (Standard type).
A DynamoDB table rl-data-locks gives one writer per table. The state machine takes the lock with a conditional write and releases it in every path, including the error path.
Lambda functions rl-data-fn-validate and rl-data-fn-diagnose, Python 3.13 on arm64, zip packages, outside the VPC, log retention 7 days.
Workgroup rl-data-ingest: enforced, 200 MB per-query limit.
Glue tables rl_ops.ops_batches, rl_ops.ops_dq_results and rl_ops.ops_quarantine (Iceberg, created by a migration step, not by dbt).
States of rl-data-ingest:
Register: write the batch to ops_batches with status received, the S3 key, the version ID, the SHA-256 and the row count. A batch with a known SHA-256 ends here as duplicate_object.
Validate (Lambda, no Athena): envelope schema, the JSON Schema of each event type, duplicate event_id inside the batch, allowed sources, size limits, required partitions. Any failure ends in Quarantine.
Audit (Athena, reads the batch in place through rl_raw.events): the checks of checks/*.sql. Each check returns the number of failing rows and a severity (block or warn). Results go to ops_dq_results.
Publish: one MERGE INTO rl_stg.stg_events on event_id. Then a count check: rows merged plus rows already present equals rows in the batch.
Quarantine: copy the object to quarantine/, write ops_quarantine with the failed checks, call rl-data-fn-diagnose, set the status.
Every state has a timeout and a retry rule. An Iceberg commit conflict is retried with backoff.
Checks in checks/, one SQL file each, the same file for DuckDB tests and for Athena:
Schema: unknown or missing payload fields for the event type (schema drift).
Completeness: null rate per required field against a fixed limit.
Uniqueness: event_id already published with a different content_sha256.
Timeliness: occurred_at in the future, or older than the late-data window.
Distribution: for numeric fields with a declared unit, the batch median against the median and the median absolute deviation of the last published batches. A robust z-score above the limit blocks the batch. The limits are in checks/limits.yaml.
Rule diagnoser ops/diagnose_rules.py: a table from the failed check and its numbers to one label: schema_drift, duplicate_batch, late_data, null_explosion, unit_change, upstream_outage, nothing_wrong. It also names the table and the column. Brief 15 measures an agent against it.
Lag: for every published batch record landed_at (S3 event time), published_at (end of the merge) and the oldest and newest occurred_at. The mart mart_ingest_lag shows the median and the 95th percentile of landed-to-published, with the number of batches.
Tests without AWS: the validator on fixtures; every check on DuckDB with a good and a bad fixture; the state machine definition checked as a graph (every path releases the lock; no path from a failed block check to Publish); the diagnoser on recorded check results.
Skeleton demo: one good batch is queryable in stg_events; one batch with a renamed field lands in quarantine/ and leaves stg_events unchanged.
Session B: drills and measurements
Batch generator tools/make_batch.py --fault <class> --variant <n> --seed <s>: it builds a batch from the fixtures and injects one fault. The same arguments always give the same bytes.
Drill catalogue drills/data/catalogue.yaml: one entry per class with the injection, the expected stage (blocked_before_publish, detected_after_publish or accepted), the expected label, the culprit column and a limit in seconds.
Class	Injection	Expected
schema_drift	rename or retype one payload field	blocked by the schema check
duplicate_batch	send the same events again in a new object	accepted, zero new rows
null_explosion	blank one required field in most rows	blocked by completeness
unit_change	multiply one numeric field by 1,000	blocked by the distribution check
late_data	events three days old	accepted, flagged late, marts corrected by the next build
upstream_outage	no batch within the freshness window	detected by the scheduled freshness check
control	a valid batch with a normal but unusual shape	accepted, no finding
Drill runner tools/data_drill.py --class <c> --runs <n>, run by the owner with the role rl-data-operator. It sends the batch, waits for the final status and writes results/data-drills/<utc>-<class>-<run>.json: times of landing, detection and final status, the stage that caught the fault, rows affected downstream, and the label of the rule diagnoser. It never deletes evidence.
Recovery drill bad_publish: publish a batch that is wrong but passes every check (a value shifted inside the allowed range). Then:
Unpublish with one DELETE FROM rl_stg.stg_events WHERE batch_id = ? and rebuild the marts.
Prove the state before the bad batch with an Iceberg time-travel query on the snapshot ID recorded at publication.
Send the corrected batch. Measure decision-to-correct-data in seconds.
Runs: every class at least five times, the control ten times, the recovery drill three times.
README, results first:
Class	Runs	Caught at the expected stage	Median seconds to detection	Bad rows published	Rule label correct

Footer: "Five correct runs of five show only that the true rate is above about 55 percent (one-sided, 95 percent). The catalogue shows what these injections do. It does not show that the checks catch every fault of the class."

Postmortem for the most instructive run, in the format of Brief 3, and docs/adr/0002-audit-before-publish.md: why checks read the batch in place, what the quarantine guarantees, what a check cannot see, why there is no stream.
SHOULD
One data contract per published table in the Open Data Contract Standard, checked with datacontract-cli (lint in CI, breaking on pull requests).
A change feed: one dimension delivered as inserts, updates and deletes with a sequence number, applied in order, and a dbt snapshot that keeps history. Call it "change data capture, micro-batch".
A freshness alarm that reaches the owner through the lab's existing alert route.
OpenLineage events of the dbt build written to S3 as files and loaded as a table. No lineage server.
Two batches for the same table at the same second: both are published and no row is lost. Save the lock records.
OPTIONAL
Write-audit-publish with Iceberg branches through PyIceberg from a GitHub job. Check first whether Athena can read the audited snapshot.
One Apache Airflow DAG for the same steps, tested in CI only. Wording: "tested in CI, not operated".
The raw landing table in an S3 table bucket with PutRows, compared with the object-based landing.
AWS Glue Data Quality on one table, with its cost per run next to the SQL checks.
Known pitfalls
Amazon Kinesis, Amazon Data Firehose, Amazon MSK and AWS DMS are not available on this account. Do not design around them.
Read the batch in place: filter on source, dt and the object path ("$path"). No DDL is needed per batch. A check never scans all of rl_raw.events.
Never pass rows through the Step Functions state. The payload limit is 256 KiB. Pass keys, counts and query IDs.
Athena needs the catalog, Glue, S3 and workgroup permissions in the state machine role. A missing S3 permission looks like an empty result.
Two writers on one Iceberg table conflict at commit time. The lock prevents it; the retry rule is the second line.
MERGE on a table without a partition filter scans all of it. Add the partition predicate.
The distribution check needs history. For the first batches it returns warn, not block. Say so in the results.
A duplicate object and duplicate events are different cases. Test both.
The alert or the result file must not contain the fault class before the diagnoser ran. Brief 15 depends on that.
Session-only pipeline: a freshness target in hours is meaningless here. Report lag per batch.
Steps for the owner
Merge and apply the permissions pull request. Approve the stack apply.
Run the drills and the recovery drill. Read every result file once.
Acceptance checks
Sending the same object twice and the same events in a new object both leave the row count unchanged. The two cases are recorded differently.
No path publishes a batch with a failed block check. The graph test proves it offline, and the drills show it live.
The results table has at least five runs per class and ten controls, and no control was blocked. If one was, it is reported as a false alarm, not removed.
The recovery drill shows the time-travel proof and the seconds to correct data.
mart_ingest_lag states the number of batches next to the percentiles.
CI is green without AWS credentials.
Out of scope

An agent that diagnoses (Brief 15). Streaming platforms. Schema registry products. A data catalog user interface.

Understanding check
Follow one batch from the S3 event to the merge. Which role acts at each step?
Why does the audit run before the merge and not after it?
What does the robust z-score compare, and why median and not mean?
Which fault classes can this pipeline never block before publication, and what covers them?
What does "five of five" allow you to claim, in one sentence?
