# Handover: files Brief 14 needs in Brief 11's dbt project

Brief 11 owns the one dbt project of the lab, `brief-11/dbt/`. Brief 14 writes nothing outside its own folder, so it
handed the models of the database `rl_serve` over here, under their destination path. Brief 11 took them over on
2026-12-23 (commit `63428ed`); its copy is the one that counts.

The files here were **not** removed after the move, so there are two versions. The details of the handover are in
[brief-11/dbt/README.md](brief-11/dbt/README.md).

| Here | Destination | What it is | State on 2026-12-23 |
|---|---|---|---|
| `brief-11/dbt/` without its `README.md` | `brief-11/dbt/` | the five serving models, one staging model, their tests and four macros | taken over, all five serving models included |
| lines for `dbt_project.yml` | `brief-11/dbt/dbt_project.yml` | schema and S3 location of the folder `serve`; section 4 of the details | taken over |
| steps for the deployment | `brief-11/ci/dbt_deploy.sh`, called by `dbt-deploy.yml` | closing and opening the metric tool around `dbt build`; section 5 of the details | the script has them (`close` and `open`). The workflow is only a draft in `brief-11/docs/drafts/root/.github/workflows/`, not an active one |
| `tests/` | stays here | builds the files above on DuckDB in a throwaway project | not moved |

What differs in Brief 11's copy, on purpose (`brief-11/dbt/README.md` in the root of the repository, last section):

- `srv_gate_summary.sql` also leaves out synthetic evaluations, and its unit test in `serve.yml` covers that.
- `serve_partitions` lies in `macros/xdb/`.

What holds now:

1. The copy in `brief-11/dbt/` is the original. Changes are made there, and Brief 14 asks Brief 11 for them.
2. The files under `handover/brief-11/` are still here because `tests/test_dbt_serve.py` builds them. A green test here
   says nothing about Brief 11's copy.
3. Open: point `tests/test_dbt_serve.py` at `brief-11/dbt/`, or remove it together with `tests/dbt_stub/` and
   `tests/fixtures/`. The files under `handover/brief-11/` can go only in the same change.

Everything else that Brief 14 hands in stays in its own folder and is read from there: `bootstrap/` (roles and
policies), `infra/14-serve/` (the stack), `ci/offline.sh` (the CI job) and `probe.yaml` (calls for the shared
probe).

Nothing here has run on AWS.
