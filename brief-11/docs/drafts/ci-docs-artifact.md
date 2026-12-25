# Proposal: upload the dbt docs page from `ci.yml`

Status: a draft. It changes shared files, so it needs the owner's approval.

`ci/offline.sh` already writes the static page `brief-11/build/dbt-docs/static_index.html`. This step would
keep it as an artifact of the run. It goes at the end of the job `brief-11`, after `offline checks`:

```yaml
      - name: keep the dbt docs page
        uses: actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9 # v7.0.2
        with:
          name: dbt-docs
          path: brief-11/build/dbt-docs/static_index.html
          if-no-files-found: error
          retention-days: 14
```

The commit is the one that the tag `v7.0.2` of `actions/upload-artifact` points to (read from the GitHub API
on 2026-12-25). The inputs are those of `action.yml` at that commit; it runs on `node24`.

## `check_workflows.py` rejects the step today

It allows only the actions in its `ACTIONS` set, which repeats `docs/lab-settings.md`. With the step alone the
required check fails. All three changes belong to one commit:

1. `docs/lab-settings.md`, "GitHub Actions": add the action with its SHA.
2. `brief-11/tools/check_workflows.py`: add `actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9`
   to `ACTIONS`.
3. `.github/workflows/ci.yml`: the step above.

If the repository settings limit which actions may run, this one has to be allowed there too (not checked).

## What gets published

The repository is public, so anybody signed in to GitHub can download the artifact. The page holds the
manifest and the DuckDB catalog of the project: model SQL, descriptions, column names and types, table
statistics.

- The job has no AWS access and no secret (`offline.sh` stops when it finds them), so it has no account ID
  to write into the page.
- dbt writes the absolute folder of the project into the manifest. `offline.sh` replaces it with `brief-11/`
  and fails when a path below `$HOME` is left.
- A run on a developer machine with `RL_LAKE_BUCKET` set would put that bucket name, with the account ID, into
  the page. Only the page that CI builds should be shared.
