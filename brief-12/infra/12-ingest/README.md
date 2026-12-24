# Stack `12-ingest`: files Terraform renders

| File | Resource | What it does |
|---|---|---|
| `statemachine.asl.json` | `rl-data-ingest` | one execution per landed object: register, validate, audit, publish or quarantine |
| `unpublish.asl.json` | `rl-data-unpublish` | removes one published batch under the same lock (PLAN.md D17) |
| `freshness.asl.json` | `rl-data-freshness` | scheduled check: did every watched source land something lately |
| `event_pattern.json.tftpl` | the EventBridge rule | which objects start `rl-data-ingest` (PLAN.md D25) |

`main.tf` renders the state machines and `events.tf` the event pattern. The state machines take the placeholders
listed in `tests/asl_run.py` and `tests/test_freshness_graph.py`. The event pattern takes three, all from
`checks/limits.yaml` and the bucket name:

```hcl
locals {
  limits = yamldecode(file("${path.module}/../../checks/limits.yaml"))
  ingest_event_pattern = templatefile("${path.module}/event_pattern.json.tftpl", {
    raw_bucket       = data.aws_s3_bucket.raw.bucket
    max_object_bytes = local.limits.max_object_bytes
    key_patterns_json = jsonencode([
      for s in local.limits.allowed_sources : { wildcard = replace(local.limits.landing_key_pattern, "{source}", s) }
    ])
  })
}
```

`freshness_sources_json` is `jsonencode(local.limits.freshness_sources)`.

The schedule of `rl-data-freshness` is an EventBridge Scheduler schedule, `rate(5 minutes)`, disabled by
default. If the account refuses to create one, it becomes a rule `rl-data-freshness` with
`schedule_expression = "rate(5 minutes)"` and the same target and role (PLAN.md D14). The machine reads
nothing from its input, so it does not notice the difference.

An object that the pattern does not match starts nothing and leaves no row anywhere: another source,
another file name, a copy, an object above `max_object_bytes`. The sender has to refuse such an object.

## Check the stack

In this folder, without AWS access. The tests use a mocked provider and do not need the function zips:

```
terraform fmt -check -recursive
terraform init -backend=false -lockfile=readonly
terraform validate
terraform test
```

Nothing has been deployed yet. The workflow deploys with the defaults in `variables.tf`, so a pull request that changes
`ingest_rule_enabled` or `freshness_enabled` there is the switch. Only the owner deploys ([steps](../../docs/runbooks/owner.md)), and a real plan needs the zips in `build/`
(`tools/package_lambda.py`), the roles of the shared bootstrap and the buckets of `11-lake`.
