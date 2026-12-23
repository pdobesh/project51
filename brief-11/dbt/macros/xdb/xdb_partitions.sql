{#
  partitioned_by of a table: only on the target athena, because dbt-duckdb warns about the setting. A config value and
  not SQL, so it follows the target and not xdb_engine.
#}
{% macro xdb_partitions(columns) -%}
  {{ return(columns if target.type == 'athena' else none) }}
{%- endmacro %}

{# The name the models of Brief 14 use. #}
{% macro serve_partitions(columns) -%}
  {{ return(xdb_partitions(columns)) }}
{%- endmacro %}
