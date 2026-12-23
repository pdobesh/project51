{# A JSON array of short names as text, joined with commas, order kept. '' for an empty array, null for a JSON null. #}
{% macro xdb_json_list(column, field) -%}
  {%- if xdb_engine() == 'athena' -%}
    array_join(cast(json_extract({{ column }}, '$.{{ field }}') as array(varchar)), ',')
  {%- else -%}
    array_to_string(cast(json_extract({{ column }}, '$.{{ field }}') as varchar[]), ',')
  {%- endif -%}
{%- endmacro %}

{# The number of elements of a JSON array. #}
{% macro xdb_json_length(column, field) -%}
  {%- if xdb_engine() == 'athena' -%}
    json_array_length(json_extract({{ column }}, '$.{{ field }}'))
  {%- else -%}
    cast(json_array_length({{ column }}, '$.{{ field }}') as bigint)
  {%- endif -%}
{%- endmacro %}
