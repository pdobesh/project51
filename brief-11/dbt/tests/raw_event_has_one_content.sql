{# A loaded event is final: the same event_id with another content_sha256 needs a decision of the owner (I3). #}
{# With the pipeline of Brief 12 a corrected batch follows a removed one, and both raw files stay: a batch that was
   removed or held back does not count. #}
select event_id, count(distinct content_sha256) as contents
from ({{ raw_events() }}) as raw
{%- if var('stg_events_external', false) %}
where batch_id not in (
    select batch_id
    from (
        select batch_id, status, row_number() over (partition by batch_id order by recorded_at desc) as newest
        from {{ source('rl_ops', 'ops_batches') }}
    ) as latest
    where newest = 1 and status in ('unpublished', 'quarantined')
)
{%- endif %}
group by event_id
having count(distinct content_sha256) > 1
