{#
  Core tables hold counts, names, status, times, cost and hashes, never a prompt or an answer. A name has no
  white space and is short, so a text value with a space or line break, or a long one, is a finding.
#}
{% test no_free_text(model) %}
  {%- set texts = [] -%}
  {%- if execute -%}
    {%- for column in adapter.get_columns_in_relation(model) if column.is_string() -%}
      {%- do texts.append(column.name) -%}
    {%- endfor -%}
  {%- endif -%}
  {%- for name in texts %}
  select '{{ name }}' as column_name, count(*) as rows_found
  from {{ model }}
  where length({{ name }}) > 300 or {{ name }} like '% %' or {{ name }} like '%' || chr(10) || '%'
  having count(*) > 0
  {{ 'union all' if not loop.last }}
  {%- else %}
  select 'none' as column_name where 1 = 0
  {%- endfor %}
{% endtest %}
