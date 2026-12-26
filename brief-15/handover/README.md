# Handover: files Brief 15 needs outside `brief-15/`

Brief 15 writes nothing outside its own folder. What it needs elsewhere is prepared here under the exact
path relative to the root of the repository. Tests check each workflow, and once a copy exists in the root, also that the
two are the same: `triage_evals/tests/test_workflow.py` and `triage_ops/tests/test_data_action_workflow.py`.

| Here | Destination | What it is | Who applies it, and when |
|---|---|---|---|
| `.github/workflows/evals-data.yml` | `.github/workflows/evals-data.yml` | the release gate `evals-data`: replay without AWS | Brief 11 owns the shared root files (its `PLAN.md`, 10.3). A workflow of Brief 15's own is the agreed exception, so either session may copy it, after Brief 11 has confirmed the name `evals-data`. When: after the parts of Brief 15 are merged and `brief-15/README.md` has the scoreboard markers. |
| `.github/workflows/data-action.yml` | `.github/workflows/data-action.yml` | one approved action on data, started by hand: environment `data-ops`, role `rl-data-ci-action` | The same exception for a brief's own workflow; Brief 11 is told first. When: **last**, after the owner's steps 1 to 6 under "`data-action`" below. |

## `evals-data`

What only the owner does:

1. Merge the pull request (a branch of Brief 15, checked by `public-repo-security`): this change touches a workflow.
2. Add `evals-data` as a required check to the ruleset `main-protection`, after the first green run on `main`.
   GitHub offers a check by name only when it has run once.
3. Make the live recordings. Until the first recording is committed the gate only warns that there is none. From then on
   (and in any case once there is a `reference.json`) it fails for every configuration without a recording.

The job `evals-data` needs no role, no environment, no secret and no repository variable. Its steps are the ones of
`python -m triage_evals.gate`, so the same result can be had locally:

```
python -m triage_evals.gate --base "$(git merge-base origin/main HEAD)"
```

The acceptance check "a changed prompt fails, the new recording passes" needs one pull request of its own: change
`triage_agent/prompt.md`, see `evals-data` fail in rule 1, add the recording and the results, see it pass. It
means something only once a recording is committed, because before that a missing recording is a warning.

## `data-action`

Nothing of this has run. How to use it, and what it can and cannot show: `docs/runbook-action.md`.

What only the owner does, in this order:

1. Done on 2026-12-23: the owner approved `unpublish_batch` for a `poisoned_record`.
2. Done on 2026-12-23: ADR 0005 is accepted and names the job `data-action`. Without such an ADR no job may have `id-token: write` (`../docs/lab-settings.md`).
3. Create the environment `data-ops`: the owner as required reviewer, only the branch `main`, no admin bypass, "Prevent
   self-review" off. **Before the workflow is on `main`**: GitHub creates a missing environment by itself, without protection.
4. Apply the shared bootstrap with the roles `rl-data-ci-action` and `rl-data-action`, then run the migration for
   `rl_ops.ops_actions`, then apply the stack `15-action`.
5. Check that the secret `ACCOUNT_ID` exists. It is the only one.
6. Check that `tools/oidc_env.sh` is in the root and knows `rl-data-ci-action` (Brief 11), and that
   `brief-15/requirements-action.txt` is committed. The job stops without them.
7. Merge the pull request (a branch of Brief 15, checked by `public-repo-security`): this change touches a workflow
   that can get an AWS role.
8. Start with the two negative tests of the runbook. They must fail before a run that succeeds means anything.

`data-action` is never a required check: it has access to AWS and is started by hand.
