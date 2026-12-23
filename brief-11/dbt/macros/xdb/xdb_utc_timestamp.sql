{#
  A time of the contracts (2026-12-16T20:22:27.453Z) as a timestamp in UTC without zone. timestamp(6), because
  Athena writes no other precision to an Iceberg table. DuckDB stops on any other format.
#}
{% macro xdb_utc_timestamp(expr) -%}
  {%- if xdb_engine() == 'athena' -%}
    cast(from_iso8601_timestamp({{ expr }}) at time zone 'UTC' as timestamp(6))
  {%- else -%}
    strptime({{ expr }}, '%Y-%m-%dT%H:%M:%S.%gZ')
  {%- endif -%}
{%- endmacro %}

{# A time already stored as a timestamp, or as text without zone, in the precision Iceberg needs. #}
{% macro xdb_timestamp(expr) -%}
  {%- if xdb_engine() == 'athena' -%}cast({{ expr }} as timestamp(6)){%- else -%}cast({{ expr }} as timestamp){%- endif -%}
{%- endmacro %}
