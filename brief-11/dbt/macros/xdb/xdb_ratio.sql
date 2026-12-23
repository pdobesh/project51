{#
  a / b as a double, null when b is 0 or null. Never write a bare division of two columns: 7 / 2 is 3 on Athena and
  3.5 on DuckDB, and a decimal result has another scale on each of them.
#}
{% macro xdb_ratio(a, b) -%}
  (cast({{ a }} as double) / nullif(cast({{ b }} as double), 0))
{%- endmacro %}
