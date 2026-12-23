{#
  Data test on a column: every value is a plain name, 1 to 64 characters out of a-z, 0-9, `_` and `-`. The lists of
  drills, sources and tools are open, so a new value only warns; this test still stops a sentence, a path or an
  address, because the values reach the context of the agent. translate() works the same on both engines.
#}
{% test a_plain_name(model, column_name) %}
  select {{ column_name }}
  from {{ model }}
  where length({{ column_name }}) not between 1 and 64
     or translate({{ column_name }}, 'abcdefghijklmnopqrstuvwxyz0123456789_-', '') <> ''
{% endtest %}
