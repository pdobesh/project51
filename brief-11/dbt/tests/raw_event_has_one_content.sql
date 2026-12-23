{# A loaded event is final: the same event_id with another content_sha256 needs a decision of the owner (I3). #}
select event_id, count(distinct content_sha256) as contents
from ({{ raw_events() }}) as raw
group by event_id
having count(distinct content_sha256) > 1
