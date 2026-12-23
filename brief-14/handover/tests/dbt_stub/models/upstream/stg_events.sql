{{ config(enabled=not var('stg_events_external', false)) }}
select 'e1' as event_id, 1 as schema_version, 'data_drill_run' as event_type, cast('2026-12-20 09:00:00' as timestamp) as occurred_at, false as synthetic,
       '{"bad_rows_published":0,"detection_seconds":61.5,"drill_class":"schema_drift","final_status":"quarantined","label_correct":true,"stage_as_expected":true}' as payload
