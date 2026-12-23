{#
  Exact percentile with linear interpolation, as an aggregate; nulls do not count. Athena has only
  approx_percentile, which returns one of the values instead of the mean of the two middle ones, so its result would
  differ from DuckDB. There the sorted values are collected in an array: for small groups only.
#}
{% macro xdb_percentile(expr, p) -%}
  {%- if xdb_engine() == 'athena' -%}
    element_at(transform(
      array[array_sort(array_agg(cast({{ expr }} as double)) filter (where {{ expr }} is not null))],
      v -> element_at(v, cast(floor((cardinality(v) - 1) * {{ p }}e0) as integer) + 1)
         + (element_at(v, cast(ceiling((cardinality(v) - 1) * {{ p }}e0) as integer) + 1)
            - element_at(v, cast(floor((cardinality(v) - 1) * {{ p }}e0) as integer) + 1))
         * ((cardinality(v) - 1) * {{ p }}e0 - floor((cardinality(v) - 1) * {{ p }}e0))
    ), 1)
  {%- else -%}
    quantile_cont(cast({{ expr }} as double), {{ p }})
  {%- endif -%}
{%- endmacro %}
