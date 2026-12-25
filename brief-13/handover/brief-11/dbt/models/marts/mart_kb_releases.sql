{#
  mart_kb_releases (Brief 13, SHOULD): one row per index version that was built, and what changed against the
  highest lower version in the lake. "Built" is not "released": the pointer is an SSM parameter and no event
  says which version was live. Cost and the gate's recall are in the release records, not here.
  A version that was loaded only in part gives wrong counts: load a manifest whole.
#}
{{ config(materialized='table') }}

with chunks as (
    select * from {{ ref('stg_kb_chunks') }}
),

versions as (
    select index_version, lag(index_version) over (order by index_version) as previous_version
    from (select distinct index_version from chunks) as v
),

compared as (
    select c.*, v.previous_version, p.chunk_id is not null as in_previous
    from chunks c
    join versions v on v.index_version = c.index_version
    left join chunks p on p.index_version = v.previous_version and p.chunk_id = c.chunk_id
),

removed as (
    select v.index_version, cast(count(*) as bigint) as removed_chunks
    from versions v
    join chunks p on p.index_version = v.previous_version
    left join chunks c on c.index_version = v.index_version and c.chunk_id = p.chunk_id
    where c.chunk_id is null
    group by v.index_version
),

removed_docs as (
    select v.index_version, cast(count(distinct p.doc_id) as bigint) as removed_documents
    from versions v
    join chunks p on p.index_version = v.previous_version
    left join (select distinct index_version, doc_id from chunks) as c
        on c.index_version = v.index_version and c.doc_id = p.doc_id
    where c.doc_id is null
    group by v.index_version
),

totals as (
    select
        index_version,
        synthetic,
        previous_version,
        min(chunker) as chunker,
        min(gen_ai_request_model) as gen_ai_request_model,
        min(dimension) as dimension,
        cast(count(distinct doc_id) as bigint) as documents,
        cast(count(*) as bigint) as chunks,
        {{ count_rows("collection = 'lab'") }} as lab_chunks,
        {{ count_rows("collection = 'distractor'") }} as distractor_chunks,
        {{ count_rows("collection = 'poison'") }} as poison_chunks,
        {{ count_rows("trust = 'unreviewed'") }} as unreviewed_chunks,
        cast(sum(gen_ai_usage_input_tokens) as bigint) as input_tokens,
        {{ count_rows("not in_previous") }} as new_chunks,
        cast(sum(case when not in_previous then gen_ai_usage_input_tokens else 0 end) as bigint) as new_input_tokens
    from compared
    group by index_version, synthetic, previous_version
)

select
    t.index_version,
    t.synthetic,
    t.previous_version,
    t.chunker,
    t.gen_ai_request_model,
    t.dimension,
    t.documents,
    t.chunks,
    t.lab_chunks,
    t.distractor_chunks,
    t.poison_chunks,
    t.unreviewed_chunks,
    t.input_tokens,
    t.new_chunks,
    t.chunks - t.new_chunks as kept_chunks,
    t.new_input_tokens,
    coalesce(r.removed_chunks, 0) as removed_chunks,
    coalesce(d.removed_documents, 0) as removed_documents
from totals t
left join removed r on r.index_version = t.index_version
left join removed_docs d on d.index_version = t.index_version
