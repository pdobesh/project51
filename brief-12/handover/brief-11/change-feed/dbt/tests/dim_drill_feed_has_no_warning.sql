{{ config(severity='warn') }}
-- An operation that does not fit the state before it, for example an update of an unknown drill.
select * from {{ ref('dim_drill_feed_problems') }} where severity = 'warn'
