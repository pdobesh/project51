{#
  Everything that differs between DuckDB and Athena is in this folder. The engine is the variable xdb_engine, by
  default the type of the target. So Athena SQL can be compiled on DuckDB, without AWS.
#}
{% macro xdb_engine() -%}
  {%- set engine = var('xdb_engine', target.type) -%}
  {%- if engine not in ('athena', 'duckdb') -%}
    {{ exceptions.raise_compiler_error("xdb: unknown engine " ~ engine) }}
  {%- endif -%}
  {{ return(engine) }}
{%- endmacro %}
