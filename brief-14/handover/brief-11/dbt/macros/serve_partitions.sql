{#
  partitioned_by of a serving table: only for Athena. dbt-duckdb knows the setting for DuckLake only and warns
  about it everywhere else.
#}
{% macro serve_partitions(columns) -%}
  {{ return(columns if target.type == 'athena' else none) }}
{%- endmacro %}
