{#
  Data test on a model: the table has the listed columns and no other. A serving table is what an agent may
  see, so a new column upstream (free text, a hash, a path) must not reach it unnoticed. Reads the columns of
  the built table, so it holds on Athena too.
#}
{% test exactly_these_columns(model, columns) %}
  {%- set found = [] -%}
  {%- if execute -%}
    {%- for column in adapter.get_columns_in_relation(model) -%}
      {%- do found.append(column.name | lower) -%}
    {%- endfor -%}
  {%- endif -%}
  {%- set wrong = [] -%}
  {%- for name in found if name not in columns -%}{%- do wrong.append('unexpected: ' ~ name) -%}{%- endfor -%}
  {%- for name in columns if name not in found -%}{%- do wrong.append('missing: ' ~ name) -%}{%- endfor -%}
  select problem
  from (values {% for item in wrong %}('{{ item }}'), {% endfor %}('none')) as t (problem)
  where problem <> 'none'
{% endtest %}
