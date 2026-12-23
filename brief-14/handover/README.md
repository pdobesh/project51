# Handover: files Brief 14 needs in Brief 11's dbt project

Brief 11 owns the one dbt project of the lab, `brief-11/dbt/`. Brief 14 writes nothing outside its own folder, so it
handed the models of the database `rl_serve` over here, under their destination path. Brief 11 took them over on
2026-12-23; its copy is the one that counts.

This page is for the person or session that moves them. The details are in
[brief-11/dbt/README.md](brief-11/dbt/README.md): read it before the move, above all section 3, the points to
settle first.

| Here | Destination | What it is | Who moves it, and when |
|---|---|---|---|
| `brief-11/dbt/` without its `README.md` | `brief-11/dbt/` | the five serving models, one staging model, their tests and three macros | Brief 11's session, when `brief-11/dbt/` exists and holds the models they read. `srv_tool_calls` can only follow after `fct_tool_calls` (phase B8 of `brief-11/PLAN.md`). |
| lines for `dbt_project.yml` | `brief-11/dbt/dbt_project.yml` | schema and S3 location of the folder `serve`; section 4 of the details | the same session, in the same change |
| steps for the deployment | `.github/workflows/dbt-deploy.yml` | closing and opening the metric tool around `dbt build`; section 5 of the details | Brief 11, which owns this workflow |
| `tests/` | stays here | builds the files above on DuckDB in a throwaway project | nobody |

After the move:

1. The copy in `brief-11/` is the original. Changes are made there, and Brief 14 asks Brief 11 for them.
2. The files under `handover/brief-11/` are removed, so that there are never two versions.
3. `tests/test_dbt_serve.py` reads the files here. In the same change Brief 14 points it at `brief-11/dbt/` or
   removes it together with `tests/dbt_stub/` and `tests/fixtures/`.

Everything else that Brief 14 hands in stays in its own folder and is read from there: `bootstrap/` (roles and
policies), `infra/14-serve/` (the stack), `ci/offline.sh` (the CI job) and `probe.yaml` (calls for the shared
probe).

Nothing here has run on AWS.
