# The switches of the owner runbook

The changes behind the pull requests "in which the session ..." of [owner.md](owner.md), steps 2, 4, 9 and 10, and the fallback of step 1.
**None of them is applied.** Line numbers are those of commit `1ae988c`; check the old value before you edit. What is said below about tests
that would fail comes from reading the code: none of it was run.

## Common to all of them

- Every change reaches `main` by pull request, merged by rebase on the owner's word. The required check is the job `ci` of `ci.yml`. It
  collects the jobs of all briefs and the Terraform stacks.
- `brief-12/` is edited by the Brief 12 session. `.github/` and `brief-11/` are edited by the Brief 11 session, and a change of them needs
  the owner's approval first. A part in `brief-14/` belongs to the Brief 14 session.
- These paths are under the security gate (`.github/`, `infra/`, `tools/`, docs with commands): `public-repo-security` runs before the commit.
- **`.github/workflows/dbt-deploy.yml` and `terraform.yml` are not on `main` yet.** They are drafts in
  `brief-11/docs/drafts/root/.github/workflows/`. B11 step 9 installs them; steps 2, 4, 9 and 10 need that done and green.
- A merge to `main` starts `terraform.yml`. Its apply jobs wait for `data`: approve only the job the step names and reject the others.

## Step 1, only if `CreateSchedule` is refused: the freshness trigger

Before: B11 step 9; the failed `apply-12-ingest` shows the refused `CreateSchedule`. One pull request, all files of Brief 12.

| File | Line | Old | New |
|---|---|---|---|
| `brief-12/infra/12-ingest/variables.tf` | 18 | `default     = "scheduler"` | `default     = "rule"` |
| `brief-12/infra/12-ingest/terraform.tfvars.example` | 4 | `freshness_trigger   = "scheduler"` | `freshness_trigger   = "rule"` |

**Tests to change with it**, in `brief-12/infra/12-ingest/tests/stack.tftest.hcl`. Three runs take the default and expect a schedule:

- `switched_off_nothing_starts_by_itself` (lines 268-285): add `freshness_trigger = "scheduler"` to its `variables`.
- `freshness_runs_through_the_scheduler` (lines 323-340): the same.
- `the_deployment_role_knows_every_name` (lines 380-407): add a `variables` block with the same line.

**Undo:** the two values and the test lines back.

## Step 2: tell the dbt workflow that `12-ingest` is deployed

| File | Line | Old | New | Owner |
|---|---|---|---|---|
| `.github/workflows/dbt-deploy.yml` | 58 (line of the draft) | `NOT_DEPLOYED: "12 14"` | `NOT_DEPLOYED: "14"` | Brief 11 |

- **Before:** B11 step 9; `apply-12-ingest` of step 1 is green.
- **Tests:** none to change. `brief-11/tests/test_ci_scripts.py` sets `NOT_DEPLOYED` itself (lines 221, 320-341) and does not read the
  value in the workflow. `ci/dbt_deploy.sh` accepts `""`, `"14"` and `"12 14"`.
- **Effect:** the merge starts `brief-11-dbt-deploy`, because the workflow file is in its own path filter. It then runs the migrations
  of Briefs 12 and 15 and builds what depends on `rl_ops`.
- **Note:** line 442 of `brief-11/docs/runbook-owner.md` (B11 step 10) names `"12 14"`. It is out of date after this change.
- **Undo:** `"12 14"` again, only before step 4. The tables of `rl_ops` stay. While `12` is listed, `unpublish` does not work.

## Step 4: hand `stg_events` over and switch the pipeline on

**Before:** step 2 green; B11 steps 10 to 18 (13 may come later; see step 4 of [owner.md](owner.md) on 15 to 17 and O1); no run of
`brief-11-dbt-deploy` running or waiting; the preparation below merged and `ci` green.

### First, a preparation pull request

It changes nothing today and can be merged at any time. Without it, the switch turns two CI jobs red: both builds start from an empty
DuckDB file, which has no table `rl_stg.stg_events` to read once dbt no longer builds it.

| File | Line | Old | New | Owner |
|---|---|---|---|---|
| `brief-11/tools/readme_tables.py` | 96-97 | `... "build", "--target", "duckdb", "--indirect-selection", "cautious",` `"--select", ..., "--exclude-resource-type", "unit_test"]` | the same list plus `"--vars", "{stg_events_external: false}"` | Brief 11 |
| `brief-14/handover/tests/test_real_project.py` | 32 | `BUILD = ["build", "--target", "duckdb", ..., "unit_test"]` | the same list plus `"--vars", "{stg_events_external: false}"` | Brief 14 |

The first is used by `brief-11/tests/test_readme_tables.py` (line 273), the second by the `brief-14` job (`handover/tests` is in
`brief-14/pytest.ini`). Keep this preparation even if the switch is undone.

### Then the switch, one pull request

| File | Line | Old | New | Owner |
|---|---|---|---|---|
| `brief-11/dbt/dbt_project.yml` | 27 | `stg_events_external: false` | `stg_events_external: true` | Brief 11 |
| `brief-11/tests/test_dbt_project.py` | 127 | `assert PROJECT["vars"]["stg_events_external"] is False` | `... is True` | Brief 11 |
| `brief-12/infra/12-ingest/variables.tf` | 6 | `default     = false` (of `ingest_rule_enabled`) | `default     = true` | Brief 12 |
| `brief-12/infra/12-ingest/terraform.tfvars.example` | 2 | `ingest_rule_enabled = false` | `ingest_rule_enabled = true` | Brief 12 |

- **Tests that need no change:** `stack.tftest.hcl` sets `ingest_rule_enabled` in the runs that assert the rule's state.
  `test_dbt_build.py` (line 43), `ci/offline.sh` (lines 51 and 55), `tools/parity.py` (line 326) and `ci/dbt_pr.sh` (line 61) of Brief 11
  pass `false` themselves. `brief-12/tests/test_dbt_handover.py` (line 51) and `brief-14/handover/tests/test_dbt_serve.py` use stub
  projects with their own default. `tools/check_athena_sql.py` and `tests/test_measure.py` of Brief 11 needed `false` too; CI found it, and the switch pull
  request adds it.
- **The owner merges and approves:** wait for `ci`, merge, approve `brief-11-dbt-deploy` and wait until it is green, then `apply-12-ingest`.
- **Good result:** as in step 4 of [owner.md](owner.md).
- **Undo, only before the first batch of step 5:** first `ingest_rule_enabled` back to `false` (both files), merge, approve
  `apply-12-ingest`. Then `stg_events_external` and the assert back to `false`, merge, approve `brief-11-dbt-deploy`. After the first
  batch never set `stg_events_external` back: to stop the pipeline, switch off only the rule.

## Step 9: the freshness check on

| File | Line | Old | New | Owner |
|---|---|---|---|---|
| `brief-12/infra/12-ingest/variables.tf` | 12 | `default     = false` (of `freshness_enabled`) | `default     = true` | Brief 12 |
| `brief-12/infra/12-ingest/terraform.tfvars.example` | 3 | `freshness_enabled   = false` | `freshness_enabled   = true` | Brief 12 |

- **Before:** steps 4 to 8 done, `ci` green, no other batch of `synthetic_drills` on the way (also not of Brief 15). Merge it just
  before the drill: from the apply on, a check runs every five minutes.
- **Tests:** none to change. The runs of `stack.tftest.hcl` that assert the state set `freshness_enabled` themselves.
- **Good result:** the plan changes one resource, the schedule `rl-data-freshness` (the rule of that name after the fallback of step 1).
- **Undo:** step 10. If the drill cannot run, do step 10 at once.

## Step 10: the freshness check off

| File | Line | Old | New | Owner |
|---|---|---|---|---|
| `brief-12/infra/12-ingest/variables.tf` | 12 | `default     = true` | `default     = false` | Brief 12 |
| `brief-12/infra/12-ingest/terraform.tfvars.example` | 3 | `freshness_enabled   = true` | `freshness_enabled   = false` | Brief 12 |

- **Before:** the five result files of step 9; `ci` green. The other preconditions of step 10 of [owner.md](owner.md) (Brief 15's tasks,
  the lag CSV) do not have to wait for this pull request: while the check is on, every run reports an outage and costs a query.
- **Tests:** none to change.
- **Stays on:** `ingest_rule_enabled = true`.
- **Undo:** the values of step 9 again.
