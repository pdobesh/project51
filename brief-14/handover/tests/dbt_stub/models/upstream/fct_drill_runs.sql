{# Three of the 19 runs of Briefs 3 and 4, shortened, and one synthetic row. The other columns stand for what a serving table must not pass on. #}
select '20261218T142702Z-disk-full-run1' as run, cast('2026-12-18 14:27:02' as timestamp) as occurred_at, 'disk-full' as drill, cast(null as boolean) as fresh_node,
       cast(86.5 as double) as detection_seconds, cast(12.3 as double) as recovery_seconds, 180 as detection_limit_seconds, true as detection_within_limit, false as synthetic, 'aa' as content_sha256
union all select 'r2', cast('2026-12-19 08:00:00' as timestamp), 'restore-db', true, null, 445.0, null, null, false, 'bb'
union all select 'r3', cast('2026-12-20 08:00:00' as timestamp), 'silent-stop', null, 974.5, 24.9, 1020, true, false, 'cc'
union all select 'r4', cast('2026-12-20 09:00:00' as timestamp), 'oom-kill', null, 1.0, 1.0, 180, true, true, 'dd'
