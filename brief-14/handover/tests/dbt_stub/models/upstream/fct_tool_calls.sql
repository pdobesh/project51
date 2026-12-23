select cast('2026-12-18 09:00:00' as timestamp) as occurred_at, 'node_disk' as gen_ai_tool_name, 'not_recorded' as status, cast(null as bigint) as duration_ms, 'ab' as arguments_sha256, false as synthetic
union all select cast('2026-12-18 09:00:05' as timestamp), 'report_triage', 'not_executed', null, 'cd', false
union all select cast('2026-11-02 00:00:00' as timestamp), 'node_kernel', 'ok', 412, 'ef', true
