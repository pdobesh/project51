{#
  One row per successful production build. It holds the end of the build, so it cannot be part of it: the default
  selector (selectors.yml) leaves it out, and the workflow runs it on its own afterwards. The command is in README.md.

  release_id is given, never computed here: Brief 14's step `serve_release finish` has to use the same value. A
  missing variable stops the run. All values go into SQL text, so each one is checked first.
#}
{{ config(
    materialized='incremental',
    incremental_strategy='append',
    on_schema_change='fail',
    tags=['release']
) }}

{%- set times = '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}[.][0-9]{3}Z$' -%}
{%- set needed = {
    'release_id': '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$',
    'release_invocation_id': '^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$',
    'release_commit': '^[0-9a-f]{40}$',
    'release_started_at': times,
    'release_finished_at': times
} -%}
{%- if execute -%}
  {%- for name, pattern in needed.items() -%}
    {%- if not var(name, '') -%}
      {{ exceptions.raise_compiler_error("ops_releases: the variable " ~ name ~ " is missing. Pass it with --vars, see dbt/README.md.") }}
    {%- elif not modules.re.match(pattern, var(name) | string) -%}
      {{ exceptions.raise_compiler_error("ops_releases: the variable " ~ name ~ " must match " ~ pattern) }}
    {%- endif -%}
  {%- endfor -%}
{%- endif %}

select
    '{{ var("release_id", "") }}' as release_id,
    '{{ var("release_invocation_id", "") }}' as dbt_invocation_id,
    '{{ var("release_commit", "") }}' as source_commit,
    {{ xdb_utc_timestamp("'" ~ var("release_started_at", "") ~ "'") }} as started_at,
    {{ xdb_utc_timestamp("'" ~ var("release_finished_at", "") ~ "'") }} as finished_at
