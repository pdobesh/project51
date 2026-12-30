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
| `tests/` | stays here | builds the serving models of `brief-11/dbt/` on DuckDB in a throwaway project | not moved |

What differs in Brief 11's copy, on purpose (`brief-11/dbt/README.md` in the root of the repository, last section):

- `serve_partitions` lies in `macros/xdb/`.

What holds now:

1. The copy in `brief-11/dbt/` is the original. Changes are made there, and Brief 14 asks Brief 11 for them.
2. `tests/test_dbt_serve.py` and `contracts/tests/test_contracts.py` read Brief 11's copy, the one a deployment builds. A
   change there that no longer fits the semantic file or the contracts fails here. What stands before the serving models
   (facts, marts, sources) is a stand-in in `tests/dbt_stub/`, so that rare rows can be tested.
   `tests/test_real_project.py` has no stand-in: it builds the serving models and everything they depend on in
   Brief 11's project. The drill and tool call metrics are compared with counts from the committed event files, the ingest
   metrics with counts from the committed fixture of the ops log. The tables for data drills and
   evaluations are empty there, because no such real event is committed yet.
3. The SQL and YAML under `handover/brief-11/` are a record of what was handed over; no test reads them. The last
   change is of 2026-12-24: `srv_tool_calls.sql`, with its unit test in `serve.yml`, multiplies the synthetic calls to
   about 20 million rows. Brief 11 took it over in commit `a4d9118`, and `models/serve/` here equals that commit.

Everything else that Brief 14 hands in stays in its own folder and is read from there: `bootstrap/` (roles and
policies), `infra/14-serve/` (the stack), `ci/offline.sh` (the CI job) and `probe.yaml` (calls for the shared
probe).

On 2026-12-30 `dbt-deploy.yml`, now active, released `rl_serve` from Brief 11's copy (release `52530188588-1`). The
table above keeps its state of 2026-12-23.
