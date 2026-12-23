# Stack 14-governance

AWS Lake Formation in hybrid access mode: one data cells filter hides one column of one core table from one role.
A SHOULD item of `BRIEF.md`, on its own and optional. It has nothing to do with the boundary of `rl_serve`, which
is IAM alone (`../14-serve`).

**Nothing has been deployed.** What is below was checked with a mocked provider, with fakes and against the
documentation. The two roles it needs do not exist yet.

**Recommendation: one exercise in one session, not a permanent part of the lab.** Build it, run the matrix, destroy
it, prove that nothing is left. No dbt deployment in between (see "Risks").

## What is hidden, and from whom

| | Choice | Why |
|---|---|---|
| Table | `rl_core.fct_agent_runs` | A core table of Brief 11 (its phase B8). It must exist before this stack. |
| Column | `first_request_sha256` | The hash of the first request to the model. Core tables hold no prompt text, but whoever guesses a prompt can confirm it with the hash. No other column gives it back. Hiding `cost_usd` would hide nothing: tokens times the public price is the cost. |
| Role | `rl-data-core-reader`, **new** | No existing role fits, see below. |

Why no existing role:

| Role | Why not |
|---|---|
| `rl-data-ci-dbt`, `rl-data-table-care` | They write the table. A column filter has no effect for a role that may insert or delete [1], and they need every column. |
| `rl-data-ci-pr` | It reads the files in S3 itself. Lake Formation does not stop direct S3 access [2], so the filter would be decoration, and pull request builds would break on the missing column. |
| `rl-data-tool-metric`, `rl-data-tool-evidence`, `rl-data-agent`, `rl-data-eval` | They must not reach `rl_core` at all. A grant here would mix this stack with the boundary of `rl_serve`. |
| `claude-ro` | It reads S3 directly, and it is not a role of this repository. |

## What it creates

| Resource | What | Effect on others |
|---|---|---|
| Location | `tables/rl_core/fct_agent_runs` of the lake bucket, hybrid, role `rl-data-lf-access` | See "Who else is affected" |
| Data cells filter | `fct_agent_runs_no_request_hash`: every row, every column but one | None without a grant |
| Grant | `SELECT` on that filter to `rl-data-core-reader` | None |
| Opt-in | `rl-data-core-reader` for that one table | None |
| Grant | `DATA_LOCATION_ACCESS` on the location to `rl-data-ci-dbt` | Keeps dbt able to rebuild the table |
| Athena workgroup | `rl-data-governance`, managed results, 100 MB per query | None |

`governance.json` holds the names. The stack and `tools/governance_matrix.py` both read it.

## How the design keeps the others on IAM

1. **Hybrid mode.** "Non-opted-in principals will continue to access data using only IAM permissions" [3]. One
   principal is opted in, for one table; the tests allow no second one and no database.
2. **`IAMAllowedPrincipals` stays.** That group is what keeps a table on IAM [4]. The stack never grants or revokes
   anything for it, and a test looks for that. The provider's documentation warns that the group together with a column
   grant can give wider access than intended [5]; the opt-in is what makes Lake Formation apply here [4], and the
   matrix checks the result live.
3. **The account's settings are only read.** `aws_lakeformation_data_lake_settings` replaces them as a whole: what the
   block leaves out is cleared, the administrators included [6]. So the stack has no such resource, the owner adds the
   administrator by hand, and the plan stops when the defaults for new databases or tables are not "IAM only".
4. **The location is one table prefix.** Never the bucket, `tables/` or `rl_core`.
5. **No service-linked role.** AWS maintains its policy, its registrations cannot be edited, and its operations bypass
   the SCP [7] [8]. A role of the bootstrap has a golden file.

### Who else is affected

One documented exception to "nothing changes": in hybrid mode a registered location counts as registered for
everyone who **creates** a table under it, "regardless of the hybrid access mode flag and opt in status" [8]. That
person needs the data location permission. Only `rl-data-ci-dbt` creates tables under this prefix, and it gets the
grant. An `UpdateTable` that keeps the location needs none [8], so an Iceberg commit should not either.

## The reader is closed by default

The IAM policy of `rl-data-core-reader` has no S3 action. It reads the table only with credentials from Lake
Formation, which need the registration, the grant and the filter. If one of them disappears, the reader gets nothing;
it never falls back to the whole table. This also closes the way around the filter through S3.

Other ways around it:

| Way | What stops it |
|---|---|
| Column in a `WHERE` clause | Athena reports it as a column that does not exist; in the matrix |
| `$files`, `$partitions`, `$path` (Iceberg keeps the minimum and maximum of each column per file) | Athena refuses `$partitions`, `$files`, `$manifests`, `$snapshots` and `$path` when a filter applies [9]; `$files` is in the matrix |
| Results of another role's query | A separate workgroup. Users of one workgroup can see each other's data [10] |
| The column gets a new name | **Nothing.** A renamed column is no longer excluded [11]. The plan stops when the column is missing, but only at the next plan |
| A new column | **Nothing**, it is visible at once. The filter is an exclude list, because exactly one column is to be hidden |

## The two roles to add (not added here)

They belong in `brief-14/bootstrap/`, with golden files, and the shared bootstrap of Brief 11 creates them.

`rl-data-core-reader`, trust `identities: owner_operator` (Brief 12's identity; not the read-only one, which is Claude):

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {"Sid": "QueryInOwnWorkgroup", "Effect": "Allow",
     "Action": ["athena:StartQueryExecution", "athena:GetQueryExecution", "athena:GetQueryResults", "athena:StopQueryExecution", "athena:GetWorkGroup"],
     "Resource": "arn:${partition}:athena:${region}:${account_id}:workgroup/rl-data-governance"},
    {"Sid": "ReadOneTableInTheCatalog", "Effect": "Allow",
     "Action": ["glue:GetDatabase", "glue:GetTable"],
     "Resource": ["arn:${partition}:glue:${region}:${account_id}:catalog",
                  "arn:${partition}:glue:${region}:${account_id}:database/rl_core",
                  "arn:${partition}:glue:${region}:${account_id}:table/rl_core/fct_agent_runs"]},
    {"Sid": "CredentialsFromLakeFormation", "Effect": "Allow", "Action": "lakeformation:GetDataAccess", "Resource": "*"}
  ]
}
```

`GetDataAccess` takes no narrower resource [2]. The role has no S3 action, on purpose. Do not add
`lakeformation:GetTemporaryGlueTableCredentials`: it hands out credentials outside Athena.

`rl-data-lf-access`, trust `service: lakeformation.amazonaws.com`: `s3:GetObject` on
`${lake_bucket}/tables/rl_core/fct_agent_runs/*` and `s3:ListBucket` on the bucket with that `s3:prefix`. The
documentation asks for read and write [12]. Read-only is a deliberate deviation, because nobody writes through Lake
Formation here. **Not verified** until the first live run.

## Rights of the CI roles

| Role | Needs |
|---|---|
| `rl-data-ci-apply` | `lakeformation:` `RegisterResource`, `DeregisterResource`, `DescribeResource`, `GrantPermissions`, `RevokePermissions`, `ListPermissions`, `CreateDataCellsFilter`, `UpdateDataCellsFilter`, `DeleteDataCellsFilter`, `GetDataCellsFilter`, `ListDataCellsFilter`, `CreateLakeFormationOptIn`, `DeleteLakeFormationOptIn`, `ListLakeFormationOptIns`, `GetDataLakeSettings`, all on `*` (the service has no resource ARNs [13]) with the Region as a condition. `glue:GetTable` on the one table. The Athena actions for the workgroup `rl-data-governance`, as in the fragment for `14-serve`. `iam:PassRole` for `rl-data-lf-access` to `lakeformation.amazonaws.com`. The state key `project51/brief-14/14-governance/terraform.tfstate` and its lock. `s3:ListBucket` on the lake bucket. |
| `rl-data-ci-plan` | The `Get`, `List` and `Describe` actions of the same list, and the state key |

Never for either: `lakeformation:PutDataLakeSettings` (it could replace the administrators and the defaults) and
`lakeformation:GetDataAccess` (it could read data).

IAM is not enough: only a data lake administrator can opt a principal in, and only an administrator or a read-only
administrator can see the opt-ins [8]. As an administrator `rl-data-ci-apply` can grant any access in the catalog to
anyone, itself included [14]. That is the largest new right in this design, and the reason to take it away again
after the exercise. `rl-data-ci-plan` also runs for pull requests of this repository, so while it is a read-only
administrator a branch can read every Lake Formation grant of the account. The owner accepts both before step 2, or
does not run the exercise.

## Check

In `brief-14/infra/14-governance`, without AWS access: `terraform fmt -check -recursive`,
`terraform init -backend=false -lockfile=readonly`, `terraform validate`, `terraform test`.
In `brief-14`: `python -m pytest tools/tests/test_governance_matrix.py`, and `python -m tools.governance_matrix rows`
prints the matrix.

## The exercise, step by step

The owner does all of it. Before it: `fct_agent_runs` is built (Brief 11, Session B), `14-serve` is deployed, and the
bootstrap has the two roles and the rights above. Hold the dbt deployment until step 9.

1. **Save the settings.** `aws lakeformation get-data-lake-settings --region eu-north-1` into a file outside the
   repository. This is the reference for step 9. If an administrator or changed defaults are there already, somebody
   uses Lake Formation in this account: stop.
2. **Add the administrators in the console**: Lake Formation, "Administrative roles and tasks", "Add" [18].
   `rl-data-ci-apply` as data lake administrator; `rl-data-ci-plan` and the control identity of the matrix as read-only administrators.
   The API call `PutDataLakeSettings` replaces everything, so do not use it.
3. **State before.** The control is an identity that reads `rl_core` through IAM and S3. Its workgroup is one the
   reader may not use, such as `rl-data-etl`.
   `python -m tools.governance_matrix before --control-profile <profile> --control-workgroup <workgroup>`
4. **Deploy the stack.** The plan must show 6 resources to add and nothing to change.
5. **Matrix.** The same command with `during` and `--save`. The profile `rl-data-core-reader` signs the reader's calls.
   Every row and every check must be as expected. If not, go on with step 6 at once.
6. **Destroy the stack** from a saved destroy plan that lists the same 6 resources and nothing else. The order is
   opt-in, grants, filter, location; the workgroup goes with its query history. In every state in between the reader
   has too little access, never too much.
7. **State after.** The same command with `after` and `--save`. It compares with step 3 and names every leftover:
   location, grant, opt-in, filter, workgroup, setting. The grant for dbt matters most: deregistering a location does
   not remove its data location permissions [15], so a destroy that stops half-way can leave it unseen.
8. **Remove the three administrators** in the console.
9. **Compare the settings** with the file of step 1; they must be equal. Then run a dbt deployment. A build of
   `fct_agent_runs` without an error is the last proof. Delete `build/governance/before.json`.

If a destroy stops half-way, run it again. If the state is lost, remove by hand in this order, with the calls
`DeleteLakeFormationOptIn`, `RevokePermissions` (twice), `DeleteDataCellsFilter`, `DeregisterResource`,
`DeleteWorkGroup`, and check with step 7. Never revoke anything from `IAMAllowedPrincipals`.

`before` also stops when the stack or a registered table is already there. The provider adopts an existing registration
without an error [16], and the destroy would then remove somebody else's.

## The matrix

| Question | Reader | Control |
|---|---|---|
| `agent_run_id`, `gen_ai_request_model`, `cost_usd` | ok | ok |
| `first_request_sha256`, selected or in a filter | refused | ok |
| Metadata table `$files` | refused | ok |
| `rl_core.fct_tool_calls`, `rl_core.fct_drill_runs`, `rl_serve.srv_drill_runs` | refused | ok |
| All columns in the Glue catalog | all but one | all |
| Files of the table in S3, directly | refused | ok |

A refusal counts only when the control got an answer to the same question, because Athena reports a hidden column and
a misspelt one alike. The control's rows run in all three phases. The queries count; no value of the table is read.

What it does not show: it asks as one IAM identity for all "others". It does not sign in as `rl-data-ci-dbt`,
`rl-data-ci-pr` or `rl-data-tool-metric`. For them the proof is the unchanged state of Lake Formation and step 9.

## Risks

- **A dbt rebuild during the exercise.** Athena does not support DDL on Iceberg tables in a registered location [9],
  and dbt creates, renames and drops tables. AWS does not say whether that also holds in hybrid mode for a role that is
  not opted in, nor whether filter, grant and opt-in survive a table that is dropped and created under the same name.
  Hence step 9 and no permanent use. For the reader either case ends without access, not with too much.
- **A powerful administrator** while the stack is up, see above.
- **`OPTIMIZE` and `VACUUM`** (Brief 11, B12): Lake Formation does not manage them [9]. Under IAM they should go on
  working; not verified. Keep the schedule off during the exercise.

## Cost

Lake Formation permissions are free; it charges for filtering only through its own storage API, which Athena does not
use here [17]. What is left are 36 Athena queries for the three phases, each billed with at least 10 MB: at 5 USD per
TB (price of N. Virginia, not checked for `eu-north-1`) less than **0.01 USD**. There is no monthly cost.

## Not verified

- Anything live: the text of Athena's refusals, the exact form in which `ListPermissions` and `ListLakeFormationOptIns`
  return the entries (the matrix compares them exactly, so a different form shows up as "unexpected"), the read-only
  role of the location, and roles with a path such as `/rl/data/` as principals.
- Whether Athena also needs `DESCRIBE` on the database `default` [10] or more Glue actions for the reader.
- That "Add" in step 2 keeps the existing administrators. The page describes the dialog, not that. Step 1 is the backup.

## Sources

Read on 2026-12-23. Provider pages at version 6.75.0.

1. [Data filtering limitations](https://docs.aws.amazon.com/lake-formation/latest/dg/data-filtering-notes.html)
2. [Underlying data access control](https://docs.aws.amazon.com/lake-formation/latest/dg/access-control-underlying-data.html)
3. [Hybrid access mode](https://docs.aws.amazon.com/lake-formation/latest/dg/hybrid-access-mode.html)
4. [How hybrid access mode works](https://docs.aws.amazon.com/lake-formation/latest/dg/hybrid-access-workflow.html)
5. [aws_lakeformation_permissions](https://github.com/hashicorp/terraform-provider-aws/blob/v6.75.0/website/docs/r/lakeformation_permissions.html.markdown)
6. [aws_lakeformation_data_lake_settings](https://github.com/hashicorp/terraform-provider-aws/blob/v6.75.0/website/docs/r/lakeformation_data_lake_settings.html.markdown) and [Changing the default settings](https://docs.aws.amazon.com/lake-formation/latest/dg/change-settings.html)
7. [Service-linked role limitations](https://docs.aws.amazon.com/lake-formation/latest/dg/service-linked-role-limitations.html)
8. [Hybrid access mode considerations and limitations](https://docs.aws.amazon.com/lake-formation/latest/dg/notes-hybrid.html)
9. [Query Apache Iceberg tables](https://docs.aws.amazon.com/athena/latest/ug/querying-iceberg.html)
10. [Athena: considerations for data registered with Lake Formation](https://docs.aws.amazon.com/athena/latest/ug/lf-athena-limitations.html)
11. [Known issues for AWS Lake Formation](https://docs.aws.amazon.com/lake-formation/latest/dg/limitations.html)
12. [Requirements for roles used to register locations](https://docs.aws.amazon.com/lake-formation/latest/dg/registration-role.html)
13. [Actions, resources, and condition keys for AWS Lake Formation](https://docs.aws.amazon.com/service-authorization/latest/reference/list_awslakeformation.html)
14. [Implicit Lake Formation permissions](https://docs.aws.amazon.com/lake-formation/latest/dg/implicit-permissions.html)
15. [Deregistering an Amazon S3 location](https://docs.aws.amazon.com/lake-formation/latest/dg/unregister-location.html)
16. [Provider source, resource.go](https://github.com/hashicorp/terraform-provider-aws/blob/v6.75.0/internal/service/lakeformation/resource.go)
17. [AWS Lake Formation pricing](https://aws.amazon.com/lake-formation/pricing/)
18. [Set up AWS Lake Formation](https://docs.aws.amazon.com/lake-formation/latest/dg/initial-lf-config.html)
