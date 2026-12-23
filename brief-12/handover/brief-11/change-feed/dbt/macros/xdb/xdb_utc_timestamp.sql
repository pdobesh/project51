{#
  ISO 8601 text with Z to a UTC timestamp without zone, per engine; null when it cannot be read.
  Athena: a plain cast from varchar does not take the T and the Z, and Iceberg stores timestamp(6).
#}
{% macro xdb_utc_timestamp(expr) -%}
  {%- set engine = var('xdb_engine', target.type) -%}
  {%- if engine == 'athena' -%}
    cast(try(from_iso8601_timestamp({{ expr }})) at time zone 'UTC' as timestamp(6))
  {%- elif engine == 'duckdb' -%}
    try_cast({{ expr }} as timestamp)
  {%- else -%}
    {{ exceptions.raise_compiler_error("xdb_utc_timestamp: unknown engine " ~ engine) }}
  {%- endif -%}
{%- endmacro %}
