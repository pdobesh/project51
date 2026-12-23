{# Rows for which a condition holds. A null condition does not count. #}
{% macro count_rows(condition) -%}
  cast(sum(case when {{ condition }} then 1 else 0 end) as bigint)
{%- endmacro %}

{# The second lock next to `synthetic`: sources that no mart shows. #}
{% macro not_excluded_source() -%}
  {%- set excluded = var('excluded_sources', []) -%}
  {%- if excluded -%}source not in ('{{ excluded | join("', '") }}'){%- else -%}true{%- endif -%}
{%- endmacro %}
