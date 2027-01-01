# Handover: files Brief 15 needs outside `brief-15/`

Brief 15 writes nothing outside its own folder. What it needs elsewhere is prepared here under the exact
path relative to the root of the repository. Tests check each workflow, and once a copy exists in the root, also that the
two are the same: `triage_evals/tests/test_workflow.py` and `triage_ops/tests/test_data_action_workflow.py`.

| Here | Destination | What it is | Who applies it, and when |
|---|---|---|---|
| `.github/workflows/evals-data.yml` | `.github/workflows/evals-data.yml` | the release gate `evals-data`: replay without AWS | Brief 11 owns the shared root files (its `PLAN.md`, 10.3). A workflow of Brief 15's own is the agreed exception. **Done on 2026-12-31**: the copy is in the root. Change both files together; a test compares them. |
| `.github/workflows/data-action.yml` | `.github/workflows/data-action.yml` | one approved action on data, started by hand: environment `data-ops`, role `rl-data-ci-action` | The same exception for a brief's own workflow. **Done**, last of all, just before the first run: the copy is in the root. Change both files together; a test compares them. |

## `evals-data`

What only the owner does:

1. Done on 2026-12-31: the workflow is on `main`, and its first run there was green.
2. Done on 2026-12-31: `evals-data` is a required check of the ruleset `main-protection`, accepted only from GitHub Actions.
3. Done on 2027-01-01: the live recordings are committed. Since then the gate fails for every configuration without a recording.

The job `evals-data` needs no role, no environment, no secret and no repository variable. Its steps are the ones of
`python -m triage_evals.gate`, so the same result can be had locally:

```
python -m triage_evals.gate --base "$(git merge-base origin/main HEAD)"
```

In a pull request the job compares with the first parent of GitHub's merge commit, which is today's `main`. The command above
compares with the commit where the branch left `main`. Both judge the same when the branch is up to date.

The acceptance check "a changed prompt fails, the new recording passes" needs one pull request: change
`triage_agent/prompt.md`, see `evals-data` fail in rule 1, add the recording, the results and the new scoreboard in
`README.md` (rule 8), see it pass. It means something only once the recorded tasks are on `main`, because before that a missing
recording is a warning.

## `data-action`

No action has run. How to use it, and what it can and cannot show: `docs/runbook-action.md`.

What only the owner does, in this order:

1. Done on 2026-12-23: the owner approved `unpublish_batch` for a `poisoned_record`.
2. Done on 2026-12-23: ADR 0005 is accepted and names the job `data-action`. Without such an ADR no job may have `id-token: write` (`../docs/lab-settings.md`).
3. Done on 2026-12-26: the environment `data-ops` has the owner as required reviewer, only the branch `main`, no admin bypass and
   "Prevent self-review" off. It had to come **before the workflow is on `main`**: GitHub creates a missing environment by
   itself, without protection.
4. Done, the last part on 2026-12-31: the shared bootstrap with the roles `rl-data-ci-action` and `rl-data-action`, then the
   migration for `rl_ops.ops_actions`, then the stack `15-action`.
5. Done on 2026-12-26: the secret `ACCOUNT_ID` exists. It is the only one.
6. Done: `tools/oidc_env.sh` is in the root and knows `rl-data-ci-action`, and `brief-15/requirements-action.txt` is committed.
   The job stops without them.
7. Done with the merge of the pull request that wrote this line: the workflow is in the root. A later change goes the same way,
   both files and `public-repo-security`, because this workflow can get an AWS role.
8. Open: start with the two negative tests of the runbook. They must fail before a run that succeeds means anything. The
   evidence of all runs goes to `results/action/` (section 5.1 of the runbook).

`data-action` is never a required check: it has access to AWS and is started by hand.
