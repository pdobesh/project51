# The bootstrap: every role under `/rl/data/`

The one bootstrap of Briefs 11 to 15. The owner applies it, and again after every change here or in
`brief-12` to `brief-15/bootstrap/`:

```
python tools/apply.py bootstrap --profile <profile>
```

JSON has no comments, so the reasons live here.

## What a brief hands in

| File in `brief-NN/bootstrap/` | What becomes of it |
|---|---|
| `roles.yaml` | one role per entry: name, description, `trust` |
| `policies/<role>.json.tftpl` | the inline policy of that role |
| `policies/<role>.brief-NN.json.tftpl` | a part: statements for a role of **any** other brief. For `rl-data-ci-apply` and `rl-data-ci-plan` a managed policy `<role>-brief-NN`; for every other role merged into its inline policy |

`held-back.yaml` lists the roles that the owner has not approved yet, with the reason. They are not created, and nothing
can be passed to a service with them. Deleting a line there is the approval; the golden files show what it adds.

`trust` is one entry or a list. An entry has one of these keys:

| Entry | Who may assume the role |
|---|---|
| `identities: owner_read_only` or `owner_operator` | the ARNs in the variable of that name. Claude works under the first, so the two lists must not overlap |
| `service: <principal>`, `source_arn: <ARN or list>` | an AWS service, only for these resources of this account. `source_arn` may be missing for Lambda only |
| `github: {event: pull_request, workflow: <name>}` | a pull request; the workflow name is pinned |
| `github: {workflow_file: <file>, ref: refs/heads/main}` | `main`; the file and the ref are pinned |
| `github: {environment: <name>, workflow_file: <file>, ref: refs/heads/main}` | the environment; the file and the ref are pinned |

Placeholders: `partition`, `region`, `account_id`, `raw_bucket`, `lake_bucket`, `results_bucket`, `state_bucket`,
`kb_vector_bucket`, `kb_docs_bucket`. No template directive, no function.

## Checks

| Command, from `brief-11/` | What it proves |
|---|---|
| `terraform -chdir=bootstrap test` | the golden files are what Terraform renders (mocked provider, no AWS) |
| `python -m pytest tests/test_bootstrap_rules.py` | the golden files break none of the rules in `bootstrap/rules.py` |
| `python -m bootstrap.golden --write` | writes the golden files; `--sizes` shows the sizes against the IAM limits |
| `python tools/check_golden.py --profile default` | IAM itself agrees. Needs the read-only profile, so it is not in CI |

A change of a part in another brief changes a golden file here. Both belong in one commit.

## `iam:PassRole`

Nobody writes these statements. `roles.tf` derives them from every `trust.service` (`PLAN.md` 10.6), and a Deny covers
every role that is not in the list. A Lambda role goes only to the function with its own name, by
`iam:AssociatedResourceArn`; `more_functions` in `roles.tf` holds the two exceptions, `rl-data-fn-boundary` and
`rl-data-tool-sql`, which run under `rl-data-tool-metric`. The second one runs SQL that a model wrote. It is
optional, only for the evaluation and off by default. The security gate rates such a tool as BLOCK; the owner accepted it as an
exception on 2026-12-24. Whether Lambda sends that key is known after the first apply. If it does not, the
apply fails on a missing right and nothing is opened.

## The roles of Brief 11

| Role | Points that are not obvious |
|---|---|
| `rl-data-ci-plan` | Runs code of a pull request. It reads the state of the six stacks, not of the bootstrap, and no object in a data bucket. It writes new plan files only, no state lock: plans run with `-lock=false`, and a pull request must not be able to stop or disturb an apply. The apply job compares the SHA-256 of the plan. |
| `rl-data-ci-apply` | No object in a data bucket, no IAM write, no deletion of a data bucket or database: the owner does the cleanup. |
| `rl-data-ci-pr` | Writes `rl_pr_*`, `pr/` and `ci/` only. IAM cannot see the number of the pull request, so one can reach the database of another. In `rl_ops` it reads `ops_batches` and `ops_dq_results`, because `mart_ingest_lag` and `srv_ingest_lag` read them from `main` in a slim build. Not the other tables of `rl_ops`, and nothing in `rl_serve`. |
| `rl-data-ci-dbt` | In `rl_ops` it writes `ops_releases` and drops only `ops_releases__dbt_tmp*`, which dbt-athena makes on every run after the first. So `--full-refresh` of that model fails, on purpose. |
| `rl-data-table-care` | `rl_core` only: `VACUUM` ends time travel, which other tables still need. |
| `rl-data-events-care` | Starts one state machine. |

- **The base of the two Terraform roles** (`<role>.json.tftpl`) holds the state, `states:ValidateStateMachineDefinition`,
  reading the roles, `iam:PassRole` and every Deny. What the stack `11-lake` needs is a part like that of any other brief,
  `<role>.brief-11.json.tftpl`: together they would fill the 10,240 characters of the role.
- **`s3:ListBucket` on the state bucket has no prefix condition.** Terraform asks for a state that does not exist yet
  before the first apply of a stack. Without the right S3 answers 403 instead of 404, and the plan stops. The role sees
  the names of the other keys, not their content.
- **`glue:GetPartitionIndexes`**: the AWS provider 6.75.0 calls it on every read of a Glue table, and a refusal fails the
  plan (`internal/service/glue/catalog_table.go`).
- **`"Resource": "*"`** is allowed for the five actions in `STAR_ACTIONS` of `rules.py`, which AWS cannot limit to a
  resource.
- **IAM cannot look into a bucket policy.** `s3:PutBucketPolicy` and `s3:PutBucketPublicAccessBlock` are needed for the
  stacks and could open a bucket. The account-wide public access block is the guard; the apply role may not change it.
