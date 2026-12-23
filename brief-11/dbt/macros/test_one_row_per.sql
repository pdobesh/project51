{# The grain of a model. Nulls count as a value: fresh_node is null for most drills. #}
{% test one_row_per(model, columns) %}
  select {{ columns | join(', ') }}, count(*) as copies
  from {{ model }}
  group by {{ columns | join(', ') }}
  having count(*) > 1
{% endtest %}
