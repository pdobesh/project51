{#
  Percentile of a numeric expression, per engine (Brief 11's xdb convention: the engine is
  var('xdb_engine', target.type), so Athena SQL can be compiled on DuckDB for the parse check).
  Athena: approx_percentile (exact percentile_cont is not an aggregate in Trino).
  DuckDB: quantile_cont (exact). The two differ on small inputs; unit tests run on DuckDB only.
#}
{% macro xdb_percentile(expr, p) -%}
  {%- set engine = var('xdb_engine', target.type) -%}
  {%- if engine == 'athena' -%}
    approx_percentile({{ expr }}, {{ p }})
  {%- elif engine == 'duckdb' -%}
    quantile_cont({{ expr }}, {{ p }})
  {%- else -%}
    {{ exceptions.raise_compiler_error("xdb_percentile: unknown engine " ~ engine) }}
  {%- endif -%}
{%- endmacro %}
