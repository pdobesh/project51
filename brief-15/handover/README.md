# Handover: files Brief 15 needs outside `brief-15/`

Brief 15 writes nothing outside its own folder. What it needs elsewhere is prepared here under the exact
path relative to the root of the repository. A test in `triage_evals/tests/test_workflow.py` checks the
workflow, and once a copy exists in the root, it also checks that the two are the same.

| Here | Destination | What it is | Who applies it, and when |
|---|---|---|---|
| `.github/workflows/evals-data.yml` | `.github/workflows/evals-data.yml` | the release gate `evals-data`: replay without AWS | Brief 11 owns the shared root files (its `PLAN.md`, 10.3). A workflow of Brief 15's own is the agreed exception, so either session may copy it, after Brief 11 has confirmed the name `evals-data`. When: after the parts of Brief 15 are merged and `brief-15/README.md` has the scoreboard markers. |

What only the owner does:

1. Push, after the check by `public-repo-security`: this change touches a workflow.
2. Add `evals-data` as a required check to the ruleset `main-protection`, after the first green run on `main`.
   GitHub offers a check by name only when it has run once.
3. Make the live recordings. Until the first release the gate only warns that there are none; from the first
   `evals/data_incident/reference.json` on, it fails for every configuration without a recording.

The job needs no role, no environment, no secret and no repository variable. Its steps are the ones of
`python -m triage_evals.gate`, so the same result can be had locally:

```
python -m triage_evals.gate --base "$(git merge-base origin/main HEAD)"
```

The acceptance check "a changed prompt fails, the new recording passes" needs one pull request of its own: change
`triage_agent/prompt.md`, see `evals-data` fail in rule 1, add the recording and the results, see it pass. It
means something only after the first release, because before it a missing recording is a warning.
