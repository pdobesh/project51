{#
  One top-level field of a JSON text as text, null for a JSON null and for a missing key.
  The engine is var('xdb_engine', target.type), the convention of Brief 11's xdb macros. If Brief 11
  has a macro for this already, use that one in stg_data_drill_runs and drop this file.
#}
{% macro xdb_json_text(column, field) -%}
  {%- set engine = var('xdb_engine', target.type) -%}
  {%- if engine == 'athena' -%}
    json_extract_scalar({{ column }}, '$.{{ field }}')
  {%- elif engine == 'duckdb' -%}
    json_extract_string({{ column }}, '$.{{ field }}')
  {%- else -%}
    {{ exceptions.raise_compiler_error("xdb_json_text: unknown engine " ~ engine) }}
  {%- endif -%}
{%- endmacro %}
