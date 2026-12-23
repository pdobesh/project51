-- A gap, a conflict or a record that cannot be used fails the run. See dim_drill_feed_problems.
select * from {{ ref('dim_drill_feed_problems') }} where severity = 'error'
