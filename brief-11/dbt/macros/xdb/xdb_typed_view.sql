{#
  How a staging model with a computed time is materialized. A view on Athena cannot have a computed time with
  microseconds (Unsupported Hive type: timestamp(6)), so there it is a table. DuckDB keeps the view.
#}
{% macro xdb_typed_view() -%}
  {{ return('table' if xdb_engine() == 'athena' else 'view') }}
{%- endmacro %}
